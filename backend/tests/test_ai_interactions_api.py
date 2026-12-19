from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.ai.scheduler import run_due_jobs_once
from backend.app.ai_residents import seed_ai_residents
from backend.app.database import Base, get_db
from backend.app.models import (
    AiEngagementJob,
    AiPersonaProfile,
    Comment,
    Notification,
    Post,
    PostLike,
    Session as AuthSession,
    User,
    now_ms,
)
from backend.app.routers.auth import users_router
from backend.app.routers.interactions import router as interactions_router
from backend.app.routers.posts import router as posts_router
from backend.app.security import token_digest


class StaticProvider:
    supports_vision = False

    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, *_args: object, **_kwargs: object) -> str:
        self.calls += 1
        return "听见了，慢慢来就好。"


class AiInteractionApiTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def _enable_foreign_keys(dbapi_connection, _record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(
            bind=self.engine,
            autoflush=False,
            expire_on_commit=False,
        )
        with self.Session() as db:
            seed_ai_residents(db)
            self.owner = User(
                phone="owner-flow",
                nickname="小林",
                nickname_normalized="小林",
                account_type="human",
                ai_enabled=True,
            )
            self.other_user = User(
                phone="other-flow",
                nickname="另一位用户",
                nickname_normalized="另一位用户",
                account_type="human",
                ai_enabled=True,
            )
            db.add_all([self.owner, self.other_user])
            db.flush()
            db.add_all(
                [
                    AuthSession(
                        user_id=self.owner.id,
                        token_hash=token_digest("owner-token"),
                    ),
                    AuthSession(
                        user_id=self.other_user.id,
                        token_hash=token_digest("other-token"),
                    ),
                ]
            )
            db.commit()
            self.owner_id = self.owner.id
            self.other_user_id = self.other_user.id
            self.azhi_id = db.scalar(
                select(AiPersonaProfile.user_id).where(
                    AiPersonaProfile.persona_key == "azhi"
                )
            )
            self.xiaoman_id = db.scalar(
                select(AiPersonaProfile.user_id).where(
                    AiPersonaProfile.persona_key == "xiaoman"
                )
            )

        self.app = FastAPI()
        self.app.include_router(users_router)
        self.app.include_router(posts_router)
        self.app.include_router(interactions_router)

        def override_get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(self.app)
        self.owner_headers = {"Authorization": "Bearer owner-token"}
        self.other_headers = {"Authorization": "Bearer other-token"}

    def tearDown(self) -> None:
        self.client.close()
        self.engine.dispose()

    def _create_history_post(self) -> tuple[int, int]:
        with self.Session() as db:
            post = Post(
                author_id=self.owner_id,
                content="傍晚的风很轻，想把这一刻记下来。",
            )
            db.add(post)
            db.flush()
            root = Comment(
                post_id=post.id,
                author_id=self.azhi_id,
                content="这份安静听起来很珍贵。",
                source="ai",
                is_read=False,
            )
            like = PostLike(
                post_id=post.id,
                user_id=self.xiaoman_id,
                is_read=False,
            )
            db.add_all([root, like])
            db.flush()
            db.add_all(
                [
                    Notification(
                        user_id=self.owner_id,
                        actor_user_id=self.xiaoman_id,
                        type="like",
                        post_id=post.id,
                    ),
                    Notification(
                        user_id=self.owner_id,
                        actor_user_id=self.azhi_id,
                        type="comment",
                        post_id=post.id,
                        comment_id=root.id,
                    ),
                ]
            )
            db.commit()
            return post.id, root.id

    async def test_reply_to_ai_receives_delayed_follow_up_and_counts(self) -> None:
        post_id, root_comment_id = self._create_history_post()

        reply_response = self.client.post(
            f"/api/me/posts/{post_id}/comments",
            headers=self.owner_headers,
            json={
                "content": "谢谢你，我确实放松了一点。",
                "parentCommentId": root_comment_id,
            },
        )
        self.assertEqual(reply_response.status_code, 201)
        human_reply = reply_response.json()
        self.assertEqual(human_reply["source"], "human")
        self.assertFalse(human_reply["author"]["isAi"])
        self.assertEqual(human_reply["parentCommentId"], root_comment_id)
        self.assertEqual(human_reply["replyToUser"]["id"], self.azhi_id)
        self.assertTrue(human_reply["replyToUser"]["isAi"])

        with self.Session() as db:
            jobs = db.scalars(select(AiEngagementJob)).all()
            self.assertEqual(len(jobs), 1)
            reply_job = jobs[0]
            self.assertEqual(reply_job.job_type, "reply")
            self.assertEqual(reply_job.status, "pending")
            self.assertEqual(reply_job.persona_user_id, self.azhi_id)
            self.assertEqual(reply_job.target_comment_id, human_reply["id"])
            reply_job.run_after = now_ms()
            db.commit()

        provider = StaticProvider()
        with patch.dict(
            os.environ,
            {
                "AI_DAILY_MODEL_CALL_LIMIT": "30",
                "AI_POST_MODEL_CALL_LIMIT": "6",
            },
            clear=False,
        ):
            result = await run_due_jobs_once(
                session_factory=self.Session,
                provider=provider,
                now=now_ms() + 1000,
                limit=5,
            )
        self.assertEqual(result.done, 1)
        self.assertEqual(provider.calls, 1)

        comments = self.client.get(
            f"/api/me/posts/{post_id}/comments",
            headers=self.owner_headers,
        ).json()
        self.assertEqual(len(comments), 3)
        follow_up = comments[-1]
        self.assertEqual(follow_up["source"], "ai")
        self.assertTrue(follow_up["author"]["isAi"])
        self.assertEqual(follow_up["author"]["id"], self.azhi_id)
        self.assertEqual(follow_up["parentCommentId"], human_reply["id"])
        self.assertEqual(follow_up["replyToUser"]["id"], self.owner_id)

        timeline_item = self.client.get(
            "/api/me/timeline",
            headers=self.owner_headers,
        ).json()[0]
        self.assertEqual(timeline_item["likeCount"], 1)
        self.assertEqual(timeline_item["aiLikeCount"], 1)
        self.assertEqual(timeline_item["commentCount"], 3)
        self.assertEqual(timeline_item["aiCommentCount"], 2)
        self.assertEqual(timeline_item["unreadCount"], 3)

        detail = self.client.get(
            f"/api/me/posts/{post_id}",
            headers=self.owner_headers,
        ).json()
        self.assertEqual(detail["aiLikeCount"], 1)
        self.assertEqual(detail["aiCommentCount"], 2)
        self.assertTrue(detail["likes"][0]["isAi"])
        self.assertEqual(detail["likes"][0]["nickname"], "小满")

        read_response = self.client.post(
            "/api/me/interactions/read",
            headers=self.owner_headers,
            json={"postId": post_id},
        )
        self.assertEqual(read_response.status_code, 200)
        self.assertEqual(read_response.json()["unreadCount"], 0)

    async def test_ai_switch_cancels_future_work_and_preserves_history(self) -> None:
        post_id, root_comment_id = self._create_history_post()
        with self.Session() as db:
            db.add_all(
                [
                    AiEngagementJob(
                        job_type="like",
                        persona_user_id=self.azhi_id,
                        owner_user_id=self.owner_id,
                        post_id=post_id,
                        dedupe_key="like:privacy:azhi",
                        run_after=now_ms() + 60_000,
                        status="pending",
                    ),
                    AiEngagementJob(
                        job_type="comment",
                        persona_user_id=self.xiaoman_id,
                        owner_user_id=self.owner_id,
                        post_id=post_id,
                        dedupe_key="comment:privacy:xiaoman",
                        run_after=now_ms() + 60_000,
                        status="pending",
                    ),
                ]
            )
            db.commit()

        settings_response = self.client.patch(
            "/api/users/me/ai-settings",
            headers=self.owner_headers,
            json={"enabled": False},
        )
        self.assertEqual(settings_response.status_code, 200)
        self.assertFalse(settings_response.json()["aiEnabled"])

        with self.Session() as db:
            jobs = db.scalars(select(AiEngagementJob)).all()
            self.assertEqual(len(jobs), 2)
            self.assertTrue(all(job.status == "cancelled" for job in jobs))
            self.assertEqual(
                db.scalar(
                    select(func.count(Comment.id)).where(
                        Comment.post_id == post_id
                    )
                ),
                1,
            )
            self.assertEqual(
                db.scalar(
                    select(func.count(PostLike.id)).where(
                        PostLike.post_id == post_id
                    )
                ),
                1,
            )
            self.assertEqual(
                db.scalar(select(func.count(Notification.id))),
                2,
            )

        reply_response = self.client.post(
            f"/api/me/posts/{post_id}/comments",
            headers=self.owner_headers,
            json={
                "content": "关闭后仍然可以补充一条自己的评论。",
                "parentCommentId": root_comment_id,
            },
        )
        self.assertEqual(reply_response.status_code, 201)

        new_post_response = self.client.post(
            "/api/me/posts",
            headers=self.owner_headers,
            json={"content": "关闭 AI 互动后的新帖子", "images": []},
        )
        self.assertEqual(new_post_response.status_code, 201)
        new_post_id = new_post_response.json()["id"]

        with self.Session() as db:
            self.assertEqual(
                db.scalar(select(func.count(AiEngagementJob.id))),
                2,
            )
            self.assertEqual(
                db.scalar(
                    select(func.count(AiEngagementJob.id)).where(
                        AiEngagementJob.post_id == new_post_id
                    )
                ),
                0,
            )
            self.assertEqual(
                db.scalar(
                    select(func.count(AiEngagementJob.id)).where(
                        AiEngagementJob.job_type == "reply"
                    )
                ),
                0,
            )

        comments = self.client.get(
            f"/api/me/posts/{post_id}/comments",
            headers=self.owner_headers,
        ).json()
        self.assertEqual(len(comments), 2)
        self.assertEqual(comments[0]["content"], "这份安静听起来很珍贵。")
        self.assertTrue(comments[0]["author"]["isAi"])

        self.assertEqual(
            self.client.get(
                "/api/me/timeline",
                headers=self.other_headers,
            ).json(),
            [],
        )
        self.assertEqual(
            self.client.get(
                f"/api/me/posts/{post_id}",
                headers=self.other_headers,
            ).status_code,
            404,
        )


if __name__ == "__main__":
    unittest.main()
