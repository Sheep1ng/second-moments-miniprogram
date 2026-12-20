from __future__ import annotations

import json
import os
import re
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
    AiPostEngagementPlan,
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

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        **_kwargs: object,
    ) -> str:
        self.calls += 1
        if "互动策划" in system_prompt:
            limits_match = re.search(r'"limits":(\{[^}]+\})', user_prompt)
            limits = json.loads(limits_match.group(1)) if limits_match else {}
            max_likes = int(limits.get("max_likes", 1))
            max_comments = int(limits.get("max_comments", 0))
            allow_comments = bool(limits.get("allow_comments", False))
            comments: list[dict[str, str]] = []
            if allow_comments and max_comments > 0:
                comments.append(
                    {
                        "audience_role": "insider",
                        "length": "short",
                        "topic": "摄影",
                        "direction": "喜欢摄影的圈内人，注意到晚霞的色调，简短说一句观察。",
                    }
                )
            if allow_comments and max_comments > 1:
                comments.append(
                    {
                        "audience_role": "passerby",
                        "length": "tiny",
                        "topic": "日常",
                        "direction": "极简路人，只回一句“不知道啊”，不硬找话题。",
                    }
                )
            return json.dumps(
                {
                    "summary": "有一条具体的日常记录，适度互动",
                    "topic_tags": ["摄影", "晚霞"],
                    "like_count": min(max_likes, 6),
                    "comments": comments[:max_comments],
                },
                ensure_ascii=False,
            )
        match = re.search(r"虚拟伙伴「([^」]+)」", system_prompt)
        nickname = match.group(1) if match is not None else "伙伴"
        return f"听见了，{nickname}觉得慢慢来就好。"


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
            jobs = db.scalars(
                select(AiEngagementJob).order_by(AiEngagementJob.part_index.asc())
            ).all()
            self.assertGreaterEqual(len(jobs), 1)
            self.assertLessEqual(len(jobs), 3)
            self.assertEqual(len({job.comment_group_key for job in jobs}), 1)
            self.assertEqual(
                [job.part_index for job in jobs],
                list(range(len(jobs))),
            )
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
        self.assertEqual(len(timeline_item["comments"]), 3)
        self.assertEqual(
            [comment["content"] for comment in timeline_item["comments"]],
            [
                "这份安静听起来很珍贵。",
                "谢谢你，我确实放松了一点。",
                follow_up["content"],
            ],
        )
        self.assertIsNone(timeline_item["comments"][0]["parentCommentId"])
        self.assertEqual(
            timeline_item["comments"][1]["parentCommentId"],
            root_comment_id,
        )
        self.assertEqual(
            timeline_item["comments"][2]["parentCommentId"],
            human_reply["id"],
        )
        self.assertEqual(
            timeline_item["comments"][2]["replyToUser"]["id"],
            self.owner_id,
        )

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

    async def test_new_post_generates_random_residents_and_planned_counts(self) -> None:
        response = self.client.post(
            "/api/me/posts",
            headers=self.owner_headers,
            json={
                "content": (
                    "今天下班路上看见了一场很慢的晚霞，云是橘粉色的，风也刚好，"
                    "站在天桥上看了十分钟，突然觉得这一周也没那么难熬。"
                    "拍了几张照片，虽然手机没拍出肉眼的一半好看，还是想记一下这个瞬间。"
                ),
                "images": [],
            },
        )
        self.assertEqual(response.status_code, 201)
        post_id = response.json()["id"]

        with self.Session() as db:
            plan = db.scalar(
                select(AiPostEngagementPlan).where(
                    AiPostEngagementPlan.post_id == post_id
                )
            )
            self.assertIsNotNone(plan)
            self.assertEqual(plan.status, "pending")
            self.assertEqual(
                db.scalar(
                    select(func.count(AiEngagementJob.id)).where(
                        AiEngagementJob.post_id == post_id
                    )
                ),
                0,
            )
            plan.run_after = now_ms()
            db.commit()
            plan_id = plan.id

        provider = StaticProvider()
        plan_result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=now_ms() + 1000,
            limit=5,
        )
        self.assertEqual(plan_result.plans, 1)
        self.assertEqual(plan_result.plan_failures, 0)

        with self.Session() as db:
            plan = db.get(AiPostEngagementPlan, plan_id)
            self.assertEqual(plan.status, "done")
            jobs = db.scalars(
                select(AiEngagementJob).where(AiEngagementJob.post_id == post_id)
            ).all()
            like_jobs = [job for job in jobs if job.job_type == "like"]
            comment_jobs = [job for job in jobs if job.job_type == "comment"]
            self.assertEqual(len(like_jobs), 6)
            self.assertEqual(len(comment_jobs), 2)
            self.assertEqual(plan.like_count, 6)
            self.assertEqual(plan.comment_count, 2)
            self.assertEqual(
                {item["audience_role"] for item in plan.comment_directions_json},
                {"insider", "passerby"},
            )
            self.assertFalse(
                {job.persona_user_id for job in like_jobs}
                & {job.persona_user_id for job in comment_jobs}
            )
            generated = db.scalars(
                select(AiPersonaProfile).where(
                    AiPersonaProfile.persona_key.like("gen-%")
                )
            ).all()
            self.assertEqual(len(generated), len(jobs))
            self.assertEqual(
                len({profile.user.nickname for profile in generated}),
                len(generated),
            )
            self.assertTrue(
                all(
                    re.search(r"\d", profile.user.nickname) is None
                    for profile in generated
                )
            )
            expected_likes = len(like_jobs)
            expected_comments = len(comment_jobs)
            for job in jobs:
                job.run_after = now_ms()
            db.commit()

        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=now_ms() + 1000,
            limit=60,
        )
        self.assertEqual(result.failed, 0)
        self.assertEqual(result.done, expected_likes + expected_comments)

        detail = self.client.get(
            f"/api/me/posts/{post_id}",
            headers=self.owner_headers,
        ).json()
        self.assertEqual(detail["likeCount"], expected_likes)
        self.assertEqual(detail["aiLikeCount"], expected_likes)
        self.assertEqual(detail["commentCount"], expected_comments)
        self.assertEqual(detail["aiCommentCount"], expected_comments)
        self.assertEqual(len({like["id"] for like in detail["likes"]}), expected_likes)

    async def test_timeline_returns_all_comments_and_replies_in_batch(self) -> None:
        with self.Session() as db:
            first_post = Post(author_id=self.owner_id, content="第一条朋友圈")
            second_post = Post(author_id=self.owner_id, content="第二条朋友圈")
            db.add_all([first_post, second_post])
            db.flush()

            first_root = Comment(
                post_id=first_post.id,
                author_id=self.azhi_id,
                content="第一条顶层评论",
                source="ai",
                is_read=False,
            )
            shared_root = Comment(
                post_id=first_post.id,
                author_id=self.xiaoman_id,
                content="第二条顶层评论",
                source="ai",
                is_read=False,
            )
            db.add_all([first_root, shared_root])
            db.flush()

            user_reply = Comment(
                post_id=first_post.id,
                author_id=self.owner_id,
                parent_comment_id=first_root.id,
                reply_to_user_id=self.azhi_id,
                content="回复第一条顶层评论",
                source="human",
                is_read=True,
            )
            db.add(user_reply)
            db.flush()
            db.add_all(
                [
                    Comment(
                        post_id=first_post.id,
                        author_id=self.azhi_id,
                        parent_comment_id=user_reply.id,
                        reply_to_user_id=self.owner_id,
                        content="继续回复用户",
                        source="ai",
                        is_read=False,
                    ),
                    Comment(
                        post_id=first_post.id,
                        author_id=self.owner_id,
                        parent_comment_id=shared_root.id,
                        reply_to_user_id=self.xiaoman_id,
                        content="回复第二条顶层评论",
                        source="human",
                        is_read=True,
                    ),
                    Comment(
                        post_id=first_post.id,
                        author_id=self.xiaoman_id,
                        content="第三条顶层评论",
                        source="ai",
                        is_read=False,
                    ),
                    Comment(
                        post_id=second_post.id,
                        author_id=self.azhi_id,
                        content="另一条朋友圈的评论",
                        source="ai",
                        is_read=False,
                    ),
                ]
            )
            db.commit()
            first_post_id = first_post.id
            second_post_id = second_post.id

        timeline = self.client.get(
            "/api/me/timeline",
            headers=self.owner_headers,
        )
        self.assertEqual(timeline.status_code, 200)
        items_by_id = {item["id"]: item for item in timeline.json()}

        first_item = items_by_id[first_post_id]
        self.assertEqual(first_item["commentCount"], 6)
        self.assertEqual(len(first_item["comments"]), 6)
        self.assertEqual(
            [comment["content"] for comment in first_item["comments"]],
            [
                "第一条顶层评论",
                "第二条顶层评论",
                "回复第一条顶层评论",
                "继续回复用户",
                "回复第二条顶层评论",
                "第三条顶层评论",
            ],
        )
        nested_reply = next(
            comment
            for comment in first_item["comments"]
            if comment["content"] == "继续回复用户"
        )
        self.assertEqual(nested_reply["parentCommentId"], user_reply.id)
        self.assertEqual(nested_reply["replyToUser"]["id"], self.owner_id)

        second_item = items_by_id[second_post_id]
        self.assertEqual(len(second_item["comments"]), 1)
        self.assertEqual(
            second_item["comments"][0]["content"],
            "另一条朋友圈的评论",
        )

    def test_multipart_messages_count_as_one_comment_per_logical_group(self) -> None:
        with self.Session() as db:
            post = Post(author_id=self.owner_id, content="多段评论计数测试")
            db.add(post)
            db.flush()
            root_first = Comment(
                post_id=post.id,
                author_id=self.azhi_id,
                group_key="comment:post:multi:azhi",
                part_index=0,
                content="第一段先发晚霞颜色。",
                source="ai",
                is_read=False,
            )
            root_second = Comment(
                post_id=post.id,
                author_id=self.azhi_id,
                group_key="comment:post:multi:azhi",
                part_index=1,
                content="第二段再补一句风也很轻。",
                source="ai",
                is_read=False,
            )
            db.add_all([root_first, root_second])
            db.flush()
            human = Comment(
                post_id=post.id,
                author_id=self.owner_id,
                parent_comment_id=root_second.id,
                reply_to_user_id=self.azhi_id,
                content="你也看到了吗？",
                source="human",
                is_read=True,
            )
            db.add(human)
            db.flush()
            db.add_all(
                [
                    Comment(
                        post_id=post.id,
                        author_id=self.azhi_id,
                        parent_comment_id=human.id,
                        group_key="reply:human-comment:multi",
                        part_index=0,
                        reply_to_user_id=self.owner_id,
                        content="看到了，第一眼就觉得很亮。",
                        source="ai",
                        is_read=False,
                    ),
                    Comment(
                        post_id=post.id,
                        author_id=self.azhi_id,
                        parent_comment_id=human.id,
                        group_key="reply:human-comment:multi",
                        part_index=1,
                        reply_to_user_id=self.owner_id,
                        content="而且云边还有一点粉。",
                        source="ai",
                        is_read=False,
                    ),
                ]
            )
            db.commit()
            post_id = post.id

        comments_response = self.client.get(
            f"/api/me/posts/{post_id}/comments",
            headers=self.owner_headers,
        )
        self.assertEqual(comments_response.status_code, 200)
        comments = comments_response.json()
        self.assertEqual(len(comments), 5)
        self.assertEqual(comments[0]["groupId"], "comment:post:multi:azhi")
        self.assertEqual(comments[0]["partIndex"], 0)
        self.assertEqual(comments[1]["groupId"], "comment:post:multi:azhi")
        self.assertEqual(comments[1]["partIndex"], 1)
        self.assertEqual(comments[3]["groupId"], "reply:human-comment:multi")
        self.assertEqual(comments[3]["partIndex"], 0)
        self.assertEqual(comments[4]["partIndex"], 1)

        detail = self.client.get(
            f"/api/me/posts/{post_id}",
            headers=self.owner_headers,
        ).json()
        self.assertEqual(detail["commentCount"], 3)
        self.assertEqual(detail["aiCommentCount"], 2)

        timeline_item = self.client.get(
            "/api/me/timeline",
            headers=self.owner_headers,
        ).json()[0]
        self.assertEqual(timeline_item["commentCount"], 3)
        self.assertEqual(timeline_item["aiCommentCount"], 2)
        self.assertEqual(len(timeline_item["comments"]), 5)

        unread = self.client.get(
            "/api/me/interactions/unread-count",
            headers=self.owner_headers,
        ).json()
        self.assertEqual(unread["unreadCount"], 2)
        interactions = self.client.get(
            "/api/me/interactions",
            headers=self.owner_headers,
        ).json()
        self.assertEqual(len(interactions), 2)


if __name__ == "__main__":
    unittest.main()
