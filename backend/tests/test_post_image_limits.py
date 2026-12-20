from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.database import Base, get_db
from backend.app.models import Session as AuthSession
from backend.app.models import User
from backend.app.routers import uploads as uploads_module
from backend.app.routers.posts import MAX_POST_IMAGES
from backend.app.routers.posts import router as posts_router
from backend.app.routers.uploads import MAX_IMAGE_SIZE_BYTES, MAX_IMAGE_SIZE_MB
from backend.app.routers.uploads import router as uploads_router
from backend.app.security import token_digest


def build_png_payload(size: int, width: int = 32, height: int = 24) -> bytes:
    header = (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\x00"
        b"IHDR"
        + width.to_bytes(4, "big")
        + height.to_bytes(4, "big")
    )
    return header + b"\x00" * (size - len(header))


class PostImageLimitTests(unittest.TestCase):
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
            owner = User(
                phone="image-limit-owner",
                nickname="图片测试",
                nickname_normalized="图片测试",
                account_type="human",
                ai_enabled=False,
            )
            db.add(owner)
            db.flush()
            db.add(
                AuthSession(
                    user_id=owner.id,
                    token_hash=token_digest("image-limit-token"),
                )
            )
            db.commit()

        self.temp_dir = tempfile.TemporaryDirectory()
        self.upload_dir_patch = patch.object(
            uploads_module,
            "UPLOAD_DIR",
            Path(self.temp_dir.name),
        )
        self.upload_dir_patch.start()

        self.app = FastAPI()
        self.app.include_router(posts_router)
        self.app.include_router(uploads_router)

        def override_get_db():
            db = self.Session()
            try:
                yield db
            finally:
                db.close()

        self.app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(self.app)
        self.headers = {"Authorization": "Bearer image-limit-token"}

    def tearDown(self) -> None:
        self.client.close()
        self.upload_dir_patch.stop()
        self.temp_dir.cleanup()
        self.engine.dispose()

    def _upload(self, size: int, name: str):
        return self.client.post(
            "/api/uploads",
            headers=self.headers,
            files={
                "file": (
                    name,
                    build_png_payload(size),
                    "image/png",
                )
            },
        )

    def test_limits_match_product_requirements(self) -> None:
        self.assertEqual(MAX_POST_IMAGES, 9)
        self.assertEqual(MAX_IMAGE_SIZE_MB, 10)
        self.assertEqual(MAX_IMAGE_SIZE_BYTES, 10 * 1024 * 1024)

    def test_upload_accepts_ten_megabytes_and_rejects_larger_file(self) -> None:
        accepted = self._upload(MAX_IMAGE_SIZE_BYTES, "accepted.png")
        self.assertEqual(accepted.status_code, 201)
        saved_path = Path(self.temp_dir.name) / Path(
            accepted.json()["url"]
        ).name
        self.assertEqual(saved_path.stat().st_size, MAX_IMAGE_SIZE_BYTES)

        rejected = self._upload(MAX_IMAGE_SIZE_BYTES + 1, "rejected.png")
        self.assertEqual(rejected.status_code, 413)
        self.assertEqual(rejected.json()["detail"]["code"], "IMAGE_TOO_LARGE")
        self.assertIn("10 MB", rejected.json()["detail"]["message"])

    def test_create_post_accepts_nine_images_and_rejects_ten(self) -> None:
        uploaded_images = []
        for index in range(MAX_POST_IMAGES + 1):
            response = self._upload(24, f"image-{index}.png")
            self.assertEqual(response.status_code, 201)
            uploaded_images.append(response.json())

        accepted = self.client.post(
            "/api/me/posts",
            headers=self.headers,
            json={
                "content": "九宫格",
                "images": uploaded_images[:MAX_POST_IMAGES],
            },
        )
        self.assertEqual(accepted.status_code, 201)
        self.assertEqual(len(accepted.json()["images"]), MAX_POST_IMAGES)

        rejected = self.client.post(
            "/api/me/posts",
            headers=self.headers,
            json={
                "content": "超过上限",
                "images": uploaded_images,
            },
        )
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(
            rejected.json()["detail"]["code"],
            "POST_IMAGES_TOO_MANY",
        )
        self.assertIn("9 张", rejected.json()["detail"]["message"])


if __name__ == "__main__":
    unittest.main()
