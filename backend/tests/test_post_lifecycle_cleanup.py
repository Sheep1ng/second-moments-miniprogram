from __future__ import annotations

import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app import storage_cleanup
from backend.app.ai.jobs import materialize_engagement_plan
from backend.app.ai.planner import CommentDirection, EngagementPlanDraft
from backend.app.ai_residents import seed_ai_residents
from backend.app.database import Base, get_db
from backend.app.models import (
    DEFAULT_AVATAR_URL,
    AiEngagementJob,
    AiPersonaProfile,
    AiPostEngagementPlan,
    Comment,
    Notification,
    Post,
    PostGeneratedPersona,
    PostImage,
    PostLike,
    Session as AuthSession,
    StorageCleanupTask,
    User,
    now_ms,
)
from backend.app.routers import uploads as uploads_module
from backend.app.routers.posts import router as posts_router
from backend.app.security import token_digest


def make_generated_persona(db, *, nickname: str, persona_key: str) -> User:
    user = User(
        phone=f"ai:{persona_key}",
        nickname=nickname,
        nickname_normalized=nickname,
        avatar_url=DEFAULT_AVATAR_URL,
        account_type="ai",
        ai_enabled=True,
    )
    db.add(user)
    db.flush()
    db.add(
        AiPersonaProfile(
            user_id=user.id,
            persona_key=persona_key,
            bio="测试生成角色",
            personality="自然口语",
            interests_json=["日常"],
            tone="短句",
            system_prompt="测试角色约束",
            active_hours_json=[{"start": "00:00", "end": "23:59"}],
            like_probability=0.7,
            comment_probability=0.7,
            min_delay_seconds=0,
            max_delay_seconds=86_400,
            enabled=True,
        )
    )
    db.flush()
    return user


class PostLifecycleCleanupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.upload_dir = Path(self.temp_dir.name)
        self.upload_patch = patch.object(
            uploads_module,
            "UPLOAD_DIR",
            self.upload_dir,
        )
        self.upload_patch.start()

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
            owner = User(
                phone="owner-delete",
                nickname="测试用户A",
                nickname_normalized="测试用户a",
                account_type="human",
                ai_enabled=True,
            )
            db.add(owner)
            db.flush()
            db.add(
                AuthSession(
                    user_id=owner.id,
                    token_hash=token_digest("delete-owner-token"),
                )
            )
            db.commit()
            self.owner_id = owner.id

        self.app = FastAPI()
        self.app.include_router(posts_router)

        def override_get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(self.app)
        self.headers = {"Authorization": "Bearer delete-owner-token"}

    def tearDown(self) -> None:
        self.client.close()
        self.upload_patch.stop()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def _add_interaction(
        self,
        db,
        *,
        post: Post,
        persona: User,
        suffix: str,
    ) -> None:
        db.add(
            PostGeneratedPersona(
                post_id=post.id,
                persona_user_id=persona.id,
                created_at=now_ms(),
            )
        )
        root = Comment(
            post_id=post.id,
            author_id=persona.id,
            content=f"测试评论-{suffix}",
            source="ai",
            is_read=False,
        )
        db.add(root)
        db.flush()
        db.add_all(
            [
                PostLike(post_id=post.id, user_id=persona.id, is_read=False),
                Notification(
                    user_id=self.owner_id,
                    actor_user_id=persona.id,
                    type="comment",
                    post_id=post.id,
                    comment_id=root.id,
                ),
                Notification(
                    user_id=self.owner_id,
                    actor_user_id=persona.id,
                    type="like",
                    post_id=post.id,
                ),
                AiEngagementJob(
                    job_type="like",
                    persona_user_id=persona.id,
                    owner_user_id=self.owner_id,
                    post_id=post.id,
                    dedupe_key=f"like:post:{post.id}:persona:{suffix}",
                    run_after=now_ms(),
                    status="done",
                    attempts=1,
                ),
            ]
        )

    def test_delete_removes_generated_persona_and_file_but_preserves_other_post(self) -> None:
        with self.Session() as db:
            post_a = Post(author_id=self.owner_id, content="待删除")
            post_b = Post(author_id=self.owner_id, content="应保留")
            db.add_all([post_a, post_b])
            db.flush()
            persona_a = make_generated_persona(
                db,
                nickname="桥下一条魚",
                persona_key="gen-delete-a",
            )
            persona_b = make_generated_persona(
                db,
                nickname="桥下一条魚",
                persona_key="gen-keep-b",
            )
            self._add_interaction(db, post=post_a, persona=persona_a, suffix="a")
            self._add_interaction(db, post=post_b, persona=persona_b, suffix="b")
            (self.upload_dir / "delete-a.png").write_bytes(b"a")
            (self.upload_dir / "keep-b.png").write_bytes(b"b")
            db.add_all(
                [
                    PostImage(
                        post_id=post_a.id,
                        url="/uploads/delete-a.png",
                        width=10,
                        height=10,
                        sort_order=0,
                    ),
                    PostImage(
                        post_id=post_b.id,
                        url="/uploads/keep-b.png",
                        width=10,
                        height=10,
                        sort_order=0,
                    ),
                ]
            )
            builtin_before = db.scalar(
                select(func.count())
                .select_from(AiPersonaProfile)
                .where(~AiPersonaProfile.persona_key.like("gen-%"))
            )
            db.commit()
            post_a_id, post_b_id = post_a.id, post_b.id
            persona_a_id, persona_b_id = persona_a.id, persona_b.id

        response = self.client.delete(
            f"/api/me/posts/{post_a_id}",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 204)

        with self.Session() as db:
            self.assertIsNone(db.get(Post, post_a_id))
            self.assertIsNotNone(db.get(Post, post_b_id))
            self.assertIsNone(db.get(User, persona_a_id))
            self.assertIsNone(db.get(AiPersonaProfile, persona_a_id))
            self.assertIsNotNone(db.get(User, persona_b_id))
            self.assertIsNotNone(db.get(AiPersonaProfile, persona_b_id))
            self.assertEqual(
                db.scalar(
                    select(func.count())
                    .select_from(Comment)
                    .where(Comment.author_id == persona_b_id)
                ),
                1,
            )
            self.assertEqual(
                db.scalar(
                    select(func.count())
                    .select_from(PostLike)
                    .where(PostLike.post_id == post_b_id)
                ),
                1,
            )
            task = db.scalar(
                select(StorageCleanupTask).where(
                    StorageCleanupTask.post_id == post_a_id
                )
            )
            self.assertIsNotNone(task)
            self.assertEqual(task.status, "done")
            self.assertIsNotNone(task.finished_at)
            builtin_after = db.scalar(
                select(func.count())
                .select_from(AiPersonaProfile)
                .where(~AiPersonaProfile.persona_key.like("gen-%"))
            )
            self.assertEqual(builtin_after, builtin_before)

        self.assertFalse((self.upload_dir / "delete-a.png").exists())
        self.assertTrue((self.upload_dir / "keep-b.png").exists())

    def test_delete_keeps_persona_referenced_by_another_post(self) -> None:
        with self.Session() as db:
            post_a = Post(author_id=self.owner_id, content="待删除")
            post_b = Post(author_id=self.owner_id, content="引用仍存在")
            db.add_all([post_a, post_b])
            db.flush()
            persona = make_generated_persona(
                db,
                nickname="跨帖保护",
                persona_key="gen-cross-ref",
            )
            db.add(
                PostGeneratedPersona(
                    post_id=post_a.id,
                    persona_user_id=persona.id,
                    created_at=now_ms(),
                )
            )
            db.add(
                Comment(
                    post_id=post_b.id,
                    author_id=persona.id,
                    content="另一条帖子仍有引用",
                    source="ai",
                    is_read=False,
                )
            )
            db.commit()
            post_a_id, persona_id = post_a.id, persona.id

        response = self.client.delete(
            f"/api/me/posts/{post_a_id}",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 204)
        with self.Session() as db:
            self.assertIsNone(db.get(Post, post_a_id))
            self.assertIsNotNone(db.get(User, persona_id))
            self.assertIsNotNone(db.get(AiPersonaProfile, persona_id))
            self.assertEqual(
                db.scalar(
                    select(func.count())
                    .select_from(Comment)
                    .where(Comment.author_id == persona_id)
                ),
                1,
            )

    def test_cleanup_failure_is_durable_and_retry_succeeds(self) -> None:
        with self.Session() as db:
            post = Post(author_id=self.owner_id, content="文件清理重试")
            db.add(post)
            db.flush()
            image_path = self.upload_dir / "retry.png"
            image_path.write_bytes(b"retry")
            db.add(
                PostImage(
                    post_id=post.id,
                    url="/uploads/retry.png",
                    width=10,
                    height=10,
                    sort_order=0,
                )
            )
            db.commit()
            post_id = post.id

        calls = 0

        def flaky_delete(path: Path) -> None:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise OSError("disk busy")
            path.unlink(missing_ok=True)

        with patch.object(storage_cleanup, "_delete_image_file", side_effect=flaky_delete):
            response = self.client.delete(
                f"/api/me/posts/{post_id}",
                headers=self.headers,
            )
            self.assertEqual(response.status_code, 204)
            with self.Session() as db:
                task = db.scalar(
                    select(StorageCleanupTask).where(
                        StorageCleanupTask.post_id == post_id
                    )
                )
                self.assertEqual(task.status, "pending")
                self.assertEqual(task.attempts, 1)
                self.assertEqual(task.last_error, "OSError")
                retry_at = task.next_retry_at
            self.assertTrue(image_path.exists())

            result = storage_cleanup.process_pending_storage_cleanup_tasks(
                session_factory=self.Session,
                now=retry_at,
            )
            self.assertEqual(result.done, 1)

        with self.Session() as db:
            task = db.scalar(
                select(StorageCleanupTask).where(
                    StorageCleanupTask.post_id == post_id
                )
            )
            self.assertEqual(task.status, "done")
            self.assertEqual(task.attempts, 2)
            self.assertIsNone(task.last_error)
        self.assertFalse(image_path.exists())

    def test_shared_image_url_is_not_deleted_until_last_reference_removed(self) -> None:
        with self.Session() as db:
            post_a = Post(author_id=self.owner_id, content="共享图片 A")
            post_b = Post(author_id=self.owner_id, content="共享图片 B")
            db.add_all([post_a, post_b])
            db.flush()
            image_path = self.upload_dir / "shared.png"
            image_path.write_bytes(b"shared")
            for post in (post_a, post_b):
                db.add(
                    PostImage(
                        post_id=post.id,
                        url="/uploads/shared.png",
                        width=10,
                        height=10,
                        sort_order=0,
                    )
                )
            db.commit()
            post_a_id = post_a.id

        response = self.client.delete(
            f"/api/me/posts/{post_a_id}",
            headers=self.headers,
        )
        self.assertEqual(response.status_code, 204)
        self.assertTrue(image_path.exists())
        with self.Session() as db:
            task = db.scalar(
                select(StorageCleanupTask).where(
                    StorageCleanupTask.post_id == post_a_id
                )
            )
            self.assertEqual(task.status, "done")
            self.assertEqual(task.last_error, "still_referenced")
            self.assertEqual(
                db.scalar(
                    select(func.count())
                    .select_from(PostImage)
                    .where(PostImage.url == "/uploads/shared.png")
                ),
                1,
            )

    def test_materialize_plan_records_generated_persona_sources(self) -> None:
        with self.Session() as db:
            owner = db.get(User, self.owner_id)
            post = Post(author_id=self.owner_id, content="生成角色来源")
            db.add(post)
            db.flush()
            plan = AiPostEngagementPlan(
                post_id=post.id,
                owner_user_id=self.owner_id,
                status="pending",
                run_after=now_ms(),
            )
            db.add(plan)
            db.flush()
            draft = EngagementPlanDraft(
                like_count=2,
                comments=(
                    CommentDirection(
                        audience_role="insider",
                        length="short",
                        topic="日常",
                        direction="顺着内容聊一句",
                    ),
                ),
                topic_tags=("日常",),
                summary="测试计划",
            )
            jobs = materialize_engagement_plan(
                db,
                plan=plan,
                draft=draft,
                post=post,
                owner=owner,
                now=123456,
                rng=random.Random(7),
            )
            db.commit()
            job_persona_ids = {job.persona_user_id for job in jobs}
            link_persona_ids = set(
                db.scalars(
                    select(PostGeneratedPersona.persona_user_id).where(
                        PostGeneratedPersona.post_id == post.id
                    )
                ).all()
            )
            self.assertEqual(len(job_persona_ids), 3)
            self.assertEqual(link_persona_ids, job_persona_ids)

    def test_backfill_generated_persona_sources_is_idempotent(self) -> None:
        with self.Session() as db:
            post = Post(author_id=self.owner_id, content="历史来源回填")
            db.add(post)
            db.flush()
            persona = make_generated_persona(
                db,
                nickname="历史角色",
                persona_key="gen-legacy-backfill",
            )
            db.add(
                AiEngagementJob(
                    job_type="like",
                    persona_user_id=persona.id,
                    owner_user_id=self.owner_id,
                    post_id=post.id,
                    dedupe_key="like:legacy-backfill",
                    run_after=now_ms(),
                    status="done",
                    attempts=1,
                )
            )
            db.commit()
            post_id, persona_id = post.id, persona.id

            self.assertEqual(
                storage_cleanup.backfill_generated_persona_sources(db),
                1,
            )
            db.commit()
            self.assertEqual(
                storage_cleanup.backfill_generated_persona_sources(db),
                0,
            )
            link = db.get(PostGeneratedPersona, (post_id, persona_id))
            self.assertIsNotNone(link)


if __name__ == "__main__":
    unittest.main()
