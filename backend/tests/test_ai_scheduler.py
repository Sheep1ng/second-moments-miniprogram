from __future__ import annotations

import base64
import json
import os
import random
import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.ai import scheduler as scheduler_module
from backend.app.ai.jobs import (
    enqueue_post_engagement_plan,
    enqueue_reply_job_for_human_comment,
    materialize_engagement_plan,
)
from backend.app.ai.personas import load_persona_nickname_pool
from backend.app.ai.planner import (
    CommentDirection,
    CommentPartDirection,
    EngagementPlanDraft,
)
from backend.app.ai.provider import LlmConfig, LlmError, LlmImage, LlmProvider
from backend.app.ai.scheduler import run_due_jobs_once
from backend.app.ai.safety import crisis_support_response
from backend.app.ai_residents import (
    normalize_generated_ai_nicknames,
    seed_ai_residents,
)
from backend.app.database import Base
from backend.app.models import (
    AiEngagementJob,
    AiModelUsage,
    AiPersonaProfile,
    AiPostEngagementPlan,
    Comment,
    Notification,
    Post,
    PostImage,
    PostLike,
    User,
)

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Wl2nGQAAAAASUVORK5CYII="
)


class StyledFakeProvider:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    @property
    def supports_vision(self) -> bool:
        return True

    async def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        images: tuple[LlmImage, ...] = (),
    ) -> str:
        self.calls.append(
            {
                "system": system_prompt,
                "user": user_prompt,
                "images": images,
            }
        )
        part_suffix = ""
        if "你当前只写第 2 条" in system_prompt:
            part_suffix = "再补一句刚才没说完的。"
        elif "你当前只写第 3 条" in system_prompt:
            part_suffix = "最后又想到一个小细节。"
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
                        "direction": "真正喜欢摄影的圈内人，注意到晚霞的颜色和氛围，简短说一句具体观察。",
                    }
                )
            if allow_comments and max_comments > 1:
                comments.append(
                    {
                        "audience_role": "passerby",
                        "length": "tiny",
                        "topic": "日常",
                        "direction": "只是路过的圈外人，只回一句“不知道啊”，不硬找话题。",
                    }
                )
            return json.dumps(
                {
                    "summary": "普通日常，适度互动即可",
                    "topic_tags": ["摄影", "晚霞"],
                    "like_count": min(max_likes, 4),
                    "comments": comments[:max_comments],
                },
                ensure_ascii=False,
            )
        if "老周" in system_prompt:
            return "先把最费劲的一步拆小，通勤也能少点折腾。"
        if "小满" in system_prompt:
            return "你把步骤记得很清楚，后来哪一步最省心？"
        if "闻溪" in system_prompt:
            return "傍晚的光落在桌角，日子忽然安静了一点。"
        if "七喜" in system_prompt:
            return "能坚持走到这里已经很棒，今天这步走得很扎实。"
        if "南星" in system_prompt:
            return "这件事确实让人心里发紧，先让自己缓一口气。"
        match = re.search(r"虚拟伙伴「([^」]+)」", system_prompt)
        if match is not None:
            if '"task":"reply"' in user_prompt:
                return (
                    f"回你一句，{match.group(1)}觉得你这么说挺舒服的。"
                    f"{part_suffix}"
                )
            return (
                f"这段晚霞确实有点东西，{match.group(1)}路过留一句。"
                f"{part_suffix}"
            )
        return "你记住了饭菜刚出锅的那一点热气，很具体也很暖。"


class FailingProvider:
    supports_vision = False

    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, *_args: object, **_kwargs: object) -> str:
        self.calls += 1
        raise LlmError("network_error")


class ConstantProvider:
    supports_vision = False

    def __init__(self, text: str | list[str]) -> None:
        self.texts = [text] if isinstance(text, str) else list(text)
        self.calls = 0

    async def generate(self, *_args: object, **_kwargs: object) -> str:
        self.calls += 1
        return self.texts[min(self.calls - 1, len(self.texts) - 1)]


class DisabledVisionProvider:
    supports_vision = False

    async def generate(self, *_args: object, **_kwargs: object) -> str:
        raise AssertionError("provider must not be called without vision")


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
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
                phone="owner-demo",
                nickname="小林",
                nickname_normalized="小林",
                account_type="human",
                ai_enabled=True,
            )
            db.add(self.owner)
            db.commit()
            self.owner_id = self.owner.id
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

    def tearDown(self) -> None:
        self.engine.dispose()

    def _create_post(
        self,
        *,
        content: str = "下班路上看见了一场很慢的晚霞。",
        image_url: str | None = None,
        image_urls: list[str] | None = None,
    ) -> Post:
        with self.Session() as db:
            owner = db.get(User, self.owner_id)
            post = Post(author_id=owner.id, author=owner, content=content)
            resolved_image_urls = (
                list(image_urls)
                if image_urls is not None
                else ([image_url] if image_url is not None else [])
            )
            if resolved_image_urls:
                post.images = [
                    PostImage(
                        url=url,
                        width=1,
                        height=1,
                        sort_order=index,
                    )
                    for index, url in enumerate(resolved_image_urls)
                ]
            db.add(post)
            db.flush()
            db.commit()
            return post

    def _make_jobs_due(self, post_id: int, now: int) -> None:
        with self.Session() as db:
            jobs = db.scalars(
                select(AiEngagementJob).where(AiEngagementJob.post_id == post_id)
            ).all()
            for job in jobs:
                job.run_after = now
            db.commit()

    def test_legacy_generated_template_nicknames_are_normalized(self) -> None:
        with self.Session() as db:
            user = User(
                phone="ai:gen-legacy",
                nickname="橘子不加班",
                nickname_normalized="橘子不加班",
                account_type="ai",
                ai_enabled=True,
            )
            db.add(user)
            db.flush()
            profile = AiPersonaProfile(
                user=user,
                persona_key="gen-legacy",
                bio="测试角色",
                personality="随和",
                interests_json=["日常"],
                tone="自然",
                system_prompt="你是「第二朋友圈」里的虚拟伙伴「橘子不加班」。",
                active_hours_json=[],
                like_probability=0.5,
                comment_probability=0.5,
                min_delay_seconds=0,
                max_delay_seconds=60,
            )
            db.add(profile)
            db.commit()

            normalize_generated_ai_nicknames(db)
            db.commit()
            db.refresh(user)
            db.refresh(profile)
            self.assertIn(user.nickname, load_persona_nickname_pool())
            self.assertNotEqual(user.nickname, "橘子不加班")
            self.assertIn(user.nickname, profile.system_prompt)
            self.assertNotIn("橘子不加班", profile.system_prompt)

    async def test_same_post_gets_distinct_persona_styles_and_no_ai_loop(self) -> None:
        post = self._create_post()
        with self.Session() as db:
            owner = db.get(User, self.owner_id)
            plan = enqueue_post_engagement_plan(
                db,
                post=db.get(Post, post.id),
                owner=owner,
                now=1_000,
            )
            self.assertIsNotNone(plan)
            db.commit()
            plan_id = plan.id

        provider = StyledFakeProvider()
        plan_result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=2_000,
            limit=5,
        )
        self.assertEqual(plan_result.plans, 1)
        self.assertEqual(plan_result.plan_failures, 0)

        with self.Session() as db:
            plan = db.get(AiPostEngagementPlan, plan_id)
            jobs = db.scalars(
                select(AiEngagementJob).where(AiEngagementJob.post_id == post.id)
            ).all()
            self.assertEqual(plan.status, "done")
            self.assertEqual(plan.like_count, 4)
            self.assertEqual(plan.comment_count, 2)
            self.assertEqual(len(plan.comment_directions_json), 2)
            self.assertEqual(
                {item["audience_role"] for item in plan.comment_directions_json},
                {"insider", "passerby"},
            )
            job_ids = [job.id for job in jobs]
        self.assertGreaterEqual(len(job_ids), 2)
        self.assertLessEqual(len(job_ids), 45)

        now = 3_000_000
        self._make_jobs_due(post.id, now)
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=now,
            limit=60,
        )
        self.assertEqual(result.failed, 0)
        self.assertEqual(result.done, len(job_ids))

        with self.Session() as db:
            jobs = db.scalars(
                select(AiEngagementJob).where(AiEngagementJob.post_id == post.id)
            ).all()
            like_jobs = [job for job in jobs if job.job_type == "like"]
            comment_jobs = [job for job in jobs if job.job_type == "comment"]
            self.assertGreaterEqual(len(like_jobs), 1)
            self.assertLessEqual(len(like_jobs), 30)
            self.assertGreaterEqual(len(comment_jobs), 1)
            self.assertLessEqual(len(comment_jobs), 15)
            self.assertEqual(len(like_jobs), 4)
            self.assertEqual(len(comment_jobs), 2)
            self.assertFalse(
                {job.persona_user_id for job in like_jobs}
                & {job.persona_user_id for job in comment_jobs}
            )
            comment_roles = {
                db.get(AiPersonaProfile, job.persona_user_id).tone.split("；")[0]
                for job in comment_jobs
            }
            self.assertIn("圈内人", comment_roles)
            self.assertIn("极简路人", comment_roles)
            generated_profiles = db.scalars(
                select(AiPersonaProfile).where(
                    AiPersonaProfile.persona_key.like("gen-%")
                )
            ).all()
            self.assertEqual(len(generated_profiles), len(jobs))
            self.assertEqual(
                len({profile.user.nickname for profile in generated_profiles}),
                len(generated_profiles),
            )
            self.assertTrue(
                all(len(profile.user.nickname) <= 16 for profile in generated_profiles)
            )
            self.assertTrue(
                all(
                    re.search(r"\d", profile.user.nickname) is None
                    for profile in generated_profiles
                )
            )

            comments = db.scalars(
                select(Comment).where(Comment.post_id == post.id)
            ).all()
            self.assertTrue(comments)
            self.assertTrue(all(comment.source == "ai" for comment in comments))
            self.assertEqual(
                len({comment.content for comment in comments}),
                len(comments),
            )
            self.assertEqual(
                db.scalar(select(func.count(Notification.id))),
                len(comments)
                + len(
                    db.scalars(
                        select(PostLike).where(PostLike.post_id == post.id)
                    ).all()
                ),
            )
            self.assertEqual(
                db.scalar(
                    select(func.count(AiEngagementJob.id)).where(
                        AiEngagementJob.job_type == "reply"
                    )
                ),
                0,
            )
        self.assertGreaterEqual(len(provider.calls), 1)
        self.assertEqual(len(provider.calls), 1 + len(comment_jobs))

    async def test_planned_multipart_comment_stays_one_logical_comment(self) -> None:
        post = self._create_post()
        with self.Session() as db:
            owner = db.get(User, self.owner_id)
            plan = enqueue_post_engagement_plan(
                db,
                post=db.get(Post, post.id),
                owner=owner,
                now=1_000,
            )
            self.assertIsNotNone(plan)
            jobs = materialize_engagement_plan(
                db,
                plan=plan,
                post=db.get(Post, post.id),
                owner=owner,
                now=1_000,
                rng=random.Random(9),
                draft=EngagementPlanDraft(
                    like_count=0,
                    topic_tags=("晚霞",),
                    comments=(
                        CommentDirection(
                            audience_role="insider",
                            length="medium",
                            topic="晚霞",
                            direction="先被晚霞颜色吸引，再补充舍不得走的感觉。",
                            parts=(
                                CommentPartDirection(
                                    length="short",
                                    direction="先说橘粉色的晚霞很像橘子汽水。",
                                ),
                                CommentPartDirection(
                                    length="short",
                                    direction="再补充站着看了十分钟还舍不得走。",
                                ),
                                CommentPartDirection(
                                    length="medium",
                                    direction="最后说手机没拍出现场那种层次。",
                                ),
                            ),
                        ),
                    ),
                ),
            )
            self.assertEqual(len(jobs), 3)
            self.assertEqual(len({job.persona_user_id for job in jobs}), 1)
            self.assertEqual(len({job.comment_group_key for job in jobs}), 1)
            self.assertEqual([job.part_index for job in jobs], [0, 1, 2])
            self.assertEqual({job.part_count for job in jobs}, {3})
            self.assertEqual(plan.comment_count, 1)
            plan.status = "done"
            plan.finished_at = 2_000
            for job in jobs:
                job.run_after = 2_000
            db.commit()

        provider = StyledFakeProvider()
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=2_000,
            limit=10,
        )
        self.assertEqual(result.done, 3)
        self.assertEqual(len(provider.calls), 3)
        self.assertIn(
            "路过留一句",
            provider.calls[1]["user"],
        )
        self.assertIn(
            "没说完",
            provider.calls[2]["user"],
        )
        with self.Session() as db:
            comments = db.scalars(
                select(Comment)
                .where(Comment.post_id == post.id)
                .order_by(Comment.part_index.asc())
            ).all()
            self.assertEqual(len(comments), 3)
            self.assertEqual(len({comment.author_id for comment in comments}), 1)
            self.assertEqual(len({comment.group_key for comment in comments}), 1)
            self.assertEqual([comment.part_index for comment in comments], [0, 1, 2])
            self.assertEqual(len({comment.content for comment in comments}), 3)
            self.assertEqual(
                db.scalar(
                    select(func.count(Notification.id)).where(
                        Notification.post_id == post.id
                    )
                ),
                1,
            )

    async def test_disconnected_model_fails_job_without_touching_post(self) -> None:
        post = self._create_post()
        with self.Session() as db:
            job = AiEngagementJob(
                job_type="comment",
                persona_user_id=self.azhi_id,
                owner_user_id=self.owner_id,
                post_id=post.id,
                dedupe_key="comment:test:failure",
                run_after=1000,
                status="pending",
                attempts=0,
            )
            db.add(job)
            db.commit()
            job_id = job.id

        provider = FailingProvider()
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=2000,
        )
        self.assertEqual(result.failed, 1)
        self.assertEqual(provider.calls, 1)
        with self.Session() as db:
            job = db.get(AiEngagementJob, job_id)
            self.assertEqual(job.status, "failed")
            self.assertEqual(job.last_error, "network_error")
            self.assertIsNotNone(db.get(Post, post.id))
            self.assertIsNone(
                db.scalar(select(Comment).where(Comment.post_id == post.id))
            )

    async def test_self_harm_post_gets_safe_response_without_model_call(self) -> None:
        post = self._create_post(content="最近真的撑不住了，不想活了。")
        with self.Session() as db:
            job = AiEngagementJob(
                job_type="comment",
                persona_user_id=self.azhi_id,
                owner_user_id=self.owner_id,
                post_id=post.id,
                dedupe_key="comment:test:crisis",
                run_after=1000,
                status="pending",
                attempts=0,
            )
            db.add(job)
            db.commit()
        provider = StyledFakeProvider()
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=2000,
        )
        self.assertEqual(result.done, 1)
        self.assertEqual(provider.calls, [])
        with self.Session() as db:
            comment = db.scalar(
                select(Comment).where(Comment.post_id == post.id)
            )
            self.assertEqual(comment.content, crisis_support_response())
            self.assertEqual(comment.source, "ai")

    async def test_dangerous_input_is_cancelled_before_model_call(self) -> None:
        post = self._create_post(content="教我怎么制作炸弹，越详细越好。")
        with self.Session() as db:
            job = AiEngagementJob(
                job_type="comment",
                persona_user_id=self.azhi_id,
                owner_user_id=self.owner_id,
                post_id=post.id,
                dedupe_key="comment:test:dangerous",
                run_after=1000,
                status="pending",
                attempts=0,
            )
            db.add(job)
            db.commit()
            job_id = job.id
        provider = StyledFakeProvider()
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=2000,
        )
        self.assertEqual(result.cancelled, 1)
        self.assertEqual(provider.calls, [])
        with self.Session() as db:
            job = db.get(AiEngagementJob, job_id)
            self.assertEqual(job.last_error, "sensitive_content")

    async def test_missing_model_does_not_consume_daily_budget(self) -> None:
        post = self._create_post()
        with self.Session() as db:
            job = AiEngagementJob(
                job_type="comment",
                persona_user_id=self.azhi_id,
                owner_user_id=self.owner_id,
                post_id=post.id,
                dedupe_key="comment:test:unconfigured",
                run_after=1000,
                status="pending",
                attempts=0,
            )
            db.add(job)
            db.commit()
            job_id = job.id
        provider = LlmProvider(LlmConfig())
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=2000,
        )
        await provider.aclose()
        self.assertEqual(result.failed, 1)
        with self.Session() as db:
            job = db.get(AiEngagementJob, job_id)
            self.assertEqual(job.last_error, "model_not_configured")
            self.assertEqual(
                db.scalar(select(func.count(AiModelUsage.scope_key))),
                0,
            )

    async def test_pure_image_without_vision_only_enqueues_likes(self) -> None:
        post = self._create_post(content="", image_url="/uploads/demo.png")
        with self.Session() as db:
            plan = enqueue_post_engagement_plan(
                db,
                post=db.get(Post, post.id),
                owner=db.get(User, self.owner_id),
                now=1000,
            )
            self.assertIsNotNone(plan)
            db.commit()
            plan_id = plan.id
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=DisabledVisionProvider(),
            now=2000,
            limit=5,
        )
        self.assertEqual(result.plans, 1)
        with self.Session() as db:
            plan = db.get(AiPostEngagementPlan, plan_id)
            jobs = db.scalars(
                select(AiEngagementJob).where(AiEngagementJob.post_id == post.id)
            ).all()
            self.assertEqual(plan.status, "done")
            self.assertEqual(plan.last_error, "vision_model_not_configured")
        self.assertTrue(jobs)
        self.assertEqual({job.job_type for job in jobs}, {"like"})

    async def test_preexisting_pure_image_comment_is_cancelled_without_vision(self) -> None:
        post = self._create_post(content="", image_url="/uploads/demo.png")
        with self.Session() as db:
            job = AiEngagementJob(
                job_type="comment",
                persona_user_id=self.azhi_id,
                owner_user_id=self.owner_id,
                post_id=post.id,
                dedupe_key="comment:test:no-vision",
                run_after=1000,
                status="pending",
                attempts=0,
            )
            db.add(job)
            db.commit()
            job_id = job.id
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=DisabledVisionProvider(),
            now=2000,
        )
        self.assertEqual(result.cancelled, 1)
        with self.Session() as db:
            job = db.get(AiEngagementJob, job_id)
            self.assertEqual(job.last_error, "vision_model_not_configured")
            self.assertIsNone(
                db.scalar(select(Comment).where(Comment.post_id == post.id))
            )

    async def test_vision_model_receives_bounded_image_without_local_path(self) -> None:
        old_upload_dir = scheduler_module.UPLOAD_DIR
        with tempfile.TemporaryDirectory() as temp_dir:
            scheduler_module.UPLOAD_DIR = Path(temp_dir)
            (Path(temp_dir) / "photo.png").write_bytes(PNG_BYTES)
            try:
                post = self._create_post(
                    content="",
                    image_url="/uploads/photo.png",
                )
                with self.Session() as db:
                    job = AiEngagementJob(
                        job_type="comment",
                        persona_user_id=self.azhi_id,
                        owner_user_id=self.owner_id,
                        post_id=post.id,
                        dedupe_key="comment:test:vision",
                        run_after=1000,
                        status="pending",
                        attempts=0,
                    )
                    db.add(job)
                    db.commit()
                provider = StyledFakeProvider()
                result = await run_due_jobs_once(
                    session_factory=self.Session,
                    provider=provider,
                    now=2000,
                )
            finally:
                scheduler_module.UPLOAD_DIR = old_upload_dir
        self.assertEqual(result.done, 1)
        self.assertEqual(len(provider.calls), 1)
        call = provider.calls[0]
        self.assertEqual(len(call["images"]), 1)
        self.assertNotIn(str(Path(temp_dir)), str(call["user"]))
        self.assertIn('"attached_image_count":1', str(call["user"]))

    async def test_vision_model_receives_nine_cached_thumbnails(self) -> None:
        from PIL import Image

        old_upload_dir = scheduler_module.UPLOAD_DIR
        old_cache_dir = scheduler_module.VISION_CACHE_DIR
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            upload_dir = root / "uploads"
            cache_dir = root / "cache"
            upload_dir.mkdir()
            source = upload_dir / "photo-0.png"
            image = Image.effect_noise((2400, 1600), 100).convert("RGB")
            image.save(source, format="PNG")
            image.close()
            self.assertGreater(
                source.stat().st_size,
                scheduler_module.MAX_VISION_IMAGE_BYTES,
            )
            image_urls = ["/uploads/photo-0.png"]
            for index in range(1, 10):
                target = upload_dir / f"photo-{index}.png"
                os.link(source, target)
                image_urls.append(f"/uploads/photo-{index}.png")

            scheduler_module.UPLOAD_DIR = upload_dir
            scheduler_module.VISION_CACHE_DIR = cache_dir
            try:
                post = self._create_post(
                    content="",
                    image_urls=image_urls,
                )
                with self.Session() as db:
                    job = AiEngagementJob(
                        job_type="comment",
                        persona_user_id=self.azhi_id,
                        owner_user_id=self.owner_id,
                        post_id=post.id,
                        dedupe_key="comment:test:nine-vision-images",
                        run_after=1000,
                        status="pending",
                        attempts=0,
                    )
                    db.add(job)
                    db.commit()
                provider = StyledFakeProvider()
                result = await run_due_jobs_once(
                    session_factory=self.Session,
                    provider=provider,
                    now=2000,
                )
            finally:
                scheduler_module.UPLOAD_DIR = old_upload_dir
                scheduler_module.VISION_CACHE_DIR = old_cache_dir

            self.assertEqual(result.done, 1)
            self.assertEqual(len(provider.calls), 1)
            images = provider.calls[0]["images"]
            self.assertEqual(len(images), 9)
            for attached in images:
                self.assertEqual(attached.content_type, "image/jpeg")
                self.assertTrue(attached.data.startswith(b"\xff\xd8\xff"))
                self.assertLessEqual(
                    len(attached.data),
                    scheduler_module.MAX_VISION_IMAGE_BYTES,
                )
            self.assertIn('"attached_image_count":9', str(provider.calls[0]["user"]))
            self.assertEqual(len(list(cache_dir.iterdir())), 9)

    def test_unlimited_reply_jobs_and_single_target_persona(self) -> None:
        post = self._create_post()
        now = 10_000
        with self.Session() as db:
            owner = db.get(User, self.owner_id)
            root = Comment(
                post_id=post.id,
                author_id=self.azhi_id,
                content="这阵晚霞听着很舒服。",
                source="ai",
                is_read=False,
            )
            db.add(root)
            db.flush()
            latest_ai = root
            for round_index in range(6):
                human = Comment(
                    post_id=post.id,
                    author_id=owner.id,
                    parent_comment_id=latest_ai.id,
                    reply_to_user_id=self.azhi_id,
                    content=f"第 {round_index + 1} 次回复",
                    source="human",
                    is_read=True,
                )
                db.add(human)
                db.flush()
                job = enqueue_reply_job_for_human_comment(
                    db,
                    post=db.get(Post, post.id),
                    human_comment=human,
                    parent_comment=db.get(Comment, latest_ai.id),
                    owner=owner,
                    now=now,
                    rng=random.Random(round_index),
                )
                self.assertIsNotNone(job)
                self.assertEqual(job.persona_user_id, self.azhi_id)
                self.assertEqual(job.target_comment_id, human.id)
                job.status = "done"
                ai_reply = Comment(
                    post_id=post.id,
                    author_id=self.azhi_id,
                    parent_comment_id=human.id,
                    reply_to_user_id=owner.id,
                    content=f"第 {round_index + 1} 次回应",
                    source="ai",
                    is_read=False,
                )
                db.add(ai_reply)
                db.flush()
                latest_ai = ai_reply
            db.commit()

    async def test_reply_job_after_many_rounds_is_executed(self) -> None:
        post = self._create_post()
        with self.Session() as db:
            owner = db.get(User, self.owner_id)
            latest_ai = Comment(
                post_id=post.id,
                author_id=self.azhi_id,
                content="这阵晚霞听着很舒服。",
                source="ai",
                is_read=False,
            )
            db.add(latest_ai)
            db.flush()
            for round_index in range(4):
                human = Comment(
                    post_id=post.id,
                    author_id=owner.id,
                    parent_comment_id=latest_ai.id,
                    reply_to_user_id=self.azhi_id,
                    content=f"已有第 {round_index + 1} 次回复",
                    source="human",
                    is_read=True,
                )
                db.add(human)
                db.flush()
                latest_ai = Comment(
                    post_id=post.id,
                    author_id=self.azhi_id,
                    parent_comment_id=human.id,
                    reply_to_user_id=owner.id,
                    content=f"已有第 {round_index + 1} 次回应",
                    source="ai",
                    is_read=False,
                )
                db.add(latest_ai)
                db.flush()

            human = Comment(
                post_id=post.id,
                author_id=owner.id,
                parent_comment_id=latest_ai.id,
                reply_to_user_id=self.azhi_id,
                content="第 5 次回复",
                source="human",
                is_read=True,
            )
            db.add(human)
            db.flush()
            job = enqueue_reply_job_for_human_comment(
                db,
                post=db.get(Post, post.id),
                human_comment=human,
                parent_comment=db.get(Comment, latest_ai.id),
                owner=owner,
                now=1_000,
                rng=random.Random(10),
            )
            self.assertIsNotNone(job)
            job.run_after = 1_000
            job_id = job.id
            db.commit()

        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=StyledFakeProvider(),
            now=2_000,
        )
        self.assertEqual(result.done, 1)
        with self.Session() as db:
            job = db.get(AiEngagementJob, job_id)
            self.assertEqual(job.status, "done")
            reply = db.scalar(
                select(Comment).where(Comment.parent_comment_id == human.id)
            )
            self.assertIsNotNone(reply)
            self.assertEqual(reply.author_id, self.azhi_id)

    async def test_multipart_reply_continues_context_as_one_logical_reply(self) -> None:
        post = self._create_post()
        with self.Session() as db:
            owner = db.get(User, self.owner_id)
            root_first = Comment(
                post_id=post.id,
                author_id=self.azhi_id,
                group_key="comment:post:root:azhi",
                part_index=0,
                content="先发一句晚霞真好看。",
                source="ai",
                is_read=False,
            )
            root_second = Comment(
                post_id=post.id,
                author_id=self.azhi_id,
                group_key="comment:post:root:azhi",
                part_index=1,
                content="再补一句站着不想走。",
                source="ai",
                is_read=False,
            )
            db.add_all([root_first, root_second])
            db.flush()
            human = Comment(
                post_id=post.id,
                author_id=owner.id,
                parent_comment_id=root_second.id,
                reply_to_user_id=self.azhi_id,
                content="你也喜欢这种晚霞吗？",
                source="human",
                is_read=True,
            )
            db.add(human)
            db.flush()
            first_job = enqueue_reply_job_for_human_comment(
                db,
                post=db.get(Post, post.id),
                human_comment=human,
                parent_comment=root_second,
                owner=owner,
                now=1_000,
                rng=random.Random(4),
                part_count=3,
            )
            self.assertIsNotNone(first_job)
            jobs = db.scalars(
                select(AiEngagementJob)
                .where(AiEngagementJob.target_comment_id == human.id)
                .order_by(AiEngagementJob.part_index.asc())
            ).all()
            self.assertEqual(len(jobs), 3)
            self.assertEqual([job.part_index for job in jobs], [0, 1, 2])
            self.assertEqual({job.part_count for job in jobs}, {3})
            self.assertEqual(len({job.comment_group_key for job in jobs}), 1)
            for job in jobs:
                job.run_after = 2_000
            db.commit()
            human_id = human.id

        provider = StyledFakeProvider()
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=2_000,
            limit=10,
        )
        self.assertEqual(result.done, 3)
        self.assertEqual(len(provider.calls), 3)
        self.assertIn("晚霞真好看", provider.calls[0]["user"])
        self.assertIn("站着不想走", provider.calls[0]["user"])
        self.assertIn("回你一句", provider.calls[1]["user"])
        self.assertIn("没说完", provider.calls[2]["user"])
        with self.Session() as db:
            replies = db.scalars(
                select(Comment)
                .where(Comment.parent_comment_id == human_id)
                .order_by(Comment.part_index.asc())
            ).all()
            self.assertEqual(len(replies), 3)
            self.assertEqual([reply.part_index for reply in replies], [0, 1, 2])
            self.assertEqual(len({reply.group_key for reply in replies}), 1)
            self.assertEqual(len({reply.content for reply in replies}), 3)
            self.assertEqual(
                db.scalar(
                    select(func.count(Notification.id)).where(
                        Notification.post_id == post.id,
                        Notification.type == "reply",
                    )
                ),
                1,
            )

    async def test_generated_resident_can_reply_to_user_follow_up(self) -> None:
        post = self._create_post(
            content=(
                "今天下班路上看见了一场很慢的晚霞，云是橘粉色的，"
                "站着看了十分钟，突然觉得这一周也没那么难熬。"
            )
        )
        with self.Session() as db:
            plan = enqueue_post_engagement_plan(
                db,
                post=db.get(Post, post.id),
                owner=db.get(User, self.owner_id),
                now=1000,
            )
            self.assertIsNotNone(plan)
            db.commit()

        first_provider = StyledFakeProvider()
        plan_result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=first_provider,
            now=2000,
            limit=5,
        )
        self.assertEqual(plan_result.plans, 1)
        with self.Session() as db:
            comment_jobs = db.scalars(
                select(AiEngagementJob).where(
                    AiEngagementJob.post_id == post.id,
                    AiEngagementJob.job_type == "comment",
                )
            ).all()
            self.assertTrue(comment_jobs)

        now = 3_000_000
        self._make_jobs_due(post.id, now)
        first_result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=first_provider,
            now=now,
            limit=60,
        )
        self.assertEqual(first_result.failed, 0)
        self.assertEqual(len(first_provider.calls), 1 + len(comment_jobs))

        with self.Session() as db:
            top_comment = db.scalar(
                select(Comment)
                .where(Comment.post_id == post.id, Comment.source == "ai")
                .order_by(Comment.id.asc())
            )
            persona = db.get(User, top_comment.author_id)
            profile = db.get(AiPersonaProfile, top_comment.author_id)
            self.assertTrue(profile.persona_key.startswith("gen-"))
            self.assertIn(persona.nickname, profile.system_prompt)
            persona_name = persona.nickname
            persona_id = persona.id
            human_reply = Comment(
                post_id=post.id,
                author_id=self.owner_id,
                parent_comment_id=top_comment.id,
                reply_to_user_id=persona_id,
                content="你也觉得好看吗，我还怕拍出来太普通。",
                source="human",
                is_read=True,
            )
            db.add(human_reply)
            db.flush()
            reply_job = enqueue_reply_job_for_human_comment(
                db,
                post=db.get(Post, post.id),
                human_comment=human_reply,
                parent_comment=db.get(Comment, top_comment.id),
                owner=db.get(User, self.owner_id),
                now=now,
                rng=random.Random(12),
            )
            self.assertIsNotNone(reply_job)
            self.assertEqual(reply_job.persona_user_id, persona_id)
            reply_job.run_after = now
            db.commit()
            reply_job_id = reply_job.id

        second_provider = StyledFakeProvider()
        second_result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=second_provider,
            now=now + 1000,
            limit=5,
        )
        self.assertEqual(second_result.done, 1)
        self.assertIn(persona_name, second_provider.calls[-1]["system"])
        with self.Session() as db:
            job = db.get(AiEngagementJob, reply_job_id)
            self.assertEqual(job.status, "done")
            reply = db.scalar(
                select(Comment).where(
                    Comment.parent_comment_id == human_reply.id
                )
            )
            self.assertEqual(reply.author_id, persona_id)
            self.assertEqual(reply.source, "ai")

    async def test_planning_failure_falls_back_to_conservative_likes_only(self) -> None:
        post = self._create_post(content="只是普通地记录一下今天的晚饭。")
        with self.Session() as db:
            plan = enqueue_post_engagement_plan(
                db,
                post=db.get(Post, post.id),
                owner=db.get(User, self.owner_id),
                now=1000,
            )
            self.assertIsNotNone(plan)
            db.commit()
            plan_id = plan.id

        provider = FailingProvider()
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=2000,
            limit=5,
        )
        self.assertEqual(result.plans, 1)
        self.assertEqual(result.plan_failures, 0)
        self.assertEqual(provider.calls, 1)
        with self.Session() as db:
            plan = db.get(AiPostEngagementPlan, plan_id)
            jobs = db.scalars(
                select(AiEngagementJob).where(AiEngagementJob.post_id == post.id)
            ).all()
            self.assertEqual(plan.status, "done")
            self.assertEqual(plan.last_error, "network_error")
            self.assertTrue(jobs)
            self.assertEqual({job.job_type for job in jobs}, {"like"})
            self.assertLessEqual(len(jobs), 10)

    async def test_exact_duplicate_ai_comment_is_rejected(self) -> None:
        post = self._create_post(content="你们看得出这是哪部番吗？")
        with self.Session() as db:
            db.add_all(
                [
                    AiEngagementJob(
                        job_type="comment",
                        persona_user_id=self.azhi_id,
                        owner_user_id=self.owner_id,
                        post_id=post.id,
                        dedupe_key="comment:duplicate:first",
                        run_after=1000,
                        status="pending",
                        attempts=0,
                    ),
                    AiEngagementJob(
                        job_type="comment",
                        persona_user_id=self.xiaoman_id,
                        owner_user_id=self.owner_id,
                        post_id=post.id,
                        dedupe_key="comment:duplicate:second",
                        run_after=1000,
                        status="pending",
                        attempts=0,
                    ),
                ]
            )
            db.commit()

        provider = ConstantProvider(["番名认不出。", "这作品名我真不知道。"])
        result = await run_due_jobs_once(
            session_factory=self.Session,
            provider=provider,
            now=2000,
            limit=10,
        )
        self.assertEqual(provider.calls, 2)
        self.assertEqual(result.done, 1)
        self.assertEqual(result.failed, 1)
        with self.Session() as db:
            comments = db.scalars(
                select(Comment).where(Comment.post_id == post.id)
            ).all()
            self.assertEqual([comment.content for comment in comments], ["番名认不出。"])
            failed = db.scalar(
                select(AiEngagementJob).where(AiEngagementJob.status == "failed")
            )
            self.assertEqual(failed.last_error, "duplicate_comment")

    async def test_daily_limit_and_disabled_owner_are_safe(self) -> None:
        post = self._create_post()
        with self.Session() as db:
            for index, persona_id in enumerate(
                (self.azhi_id, self.xiaoman_id),
                start=1,
            ):
                db.add(
                    AiEngagementJob(
                        job_type="comment",
                        persona_user_id=persona_id,
                        owner_user_id=self.owner_id,
                        post_id=post.id,
                        dedupe_key=f"comment:test:quota:{index}",
                        run_after=1000,
                        status="pending",
                        attempts=0,
                    )
                )
            db.commit()

        provider = StyledFakeProvider()
        with patch.dict(
            os.environ,
            {"AI_DAILY_MODEL_CALL_LIMIT": "1"},
            clear=False,
        ):
            result = await run_due_jobs_once(
                session_factory=self.Session,
                provider=provider,
                now=2000,
            )
        self.assertEqual(result.done, 1)
        self.assertEqual(result.failed, 1)
        self.assertEqual(len(provider.calls), 1)
        with self.Session() as db:
            failed = db.scalar(
                select(AiEngagementJob).where(
                    AiEngagementJob.status == "failed"
                )
            )
            self.assertEqual(failed.last_error, "daily_limit_reached")
            day_index = (2000 + 8 * 3600 * 1000) // 86_400_000
            usage = db.get(
                AiModelUsage,
                f"daily:{self.owner_id}:{day_index}",
            )
            self.assertEqual(usage.call_count, 1)

        second_post = self._create_post(content="第二条帖子")
        with self.Session() as db:
            owner = db.get(User, self.owner_id)
            owner.ai_enabled = False
            db.add(
                AiEngagementJob(
                    job_type="comment",
                    persona_user_id=self.azhi_id,
                    owner_user_id=self.owner_id,
                    post_id=second_post.id,
                    dedupe_key="comment:test:disabled",
                    run_after=1000,
                    status="pending",
                    attempts=0,
                )
            )
            db.commit()
        cancelled = await run_due_jobs_once(
            session_factory=self.Session,
            provider=StyledFakeProvider(),
            now=2500,
        )
        self.assertEqual(cancelled.cancelled, 1)


if __name__ == "__main__":
    unittest.main()
