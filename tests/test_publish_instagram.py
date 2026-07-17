#!/usr/bin/env python3
"""Focused offline tests for Instagram asset preparation and idempotency state."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

try:
    from PIL import Image
except ImportError:  # pragma: no cover - runtime supports macOS sips without Pillow
    Image = None  # type: ignore


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pipeline import publish_instagram as publisher  # noqa: E402


@unittest.skipIf(Image is None, "Pillow is required for image fixture tests")
class InstagramPublishTests(unittest.TestCase):
    def make_article(self, root: Path) -> Path:
        article = root / "article"
        (article / "source").mkdir(parents=True)
        (article / "rendered").mkdir(parents=True)
        (article / "production").mkdir(parents=True)
        (article / "source" / "article.json").write_text(
            json.dumps(
                {
                    "canonical_url": "https://skift.com/example-article",
                    "original_title": "Example article",
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        (article / "production" / "content.json").write_text(
            json.dumps(
                {
                    "status": "content_ready",
                    "source": {"canonical_url": "https://skift.com/example-article"},
                    "social": {
                        "instagram": {
                            "caption": "자연스러운 한국어 게시글입니다.",
                            "hashtags": ["#여행뉴스", "#여행업계"],
                        }
                    }
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        for index in range(1, 6):
            Image.new("RGB", (1080, 1350), (index * 20, 100, 160)).save(
                article / "rendered" / ("{:02d}-neobrutalism-card.png".format(index))
            )
        return article

    def approve_current_carousel_locally(self, article: Path) -> None:
        assets = publisher.load_assets(article)
        caption = publisher.instagram_caption(article)
        settings = {"is_ai_generated": True}
        approval = {
            "version": 1,
            "article": {"canonical_url": "https://skift.com/example-article"},
            "approvals": {
                "carousel": {
                    "status": "approved",
                    "fingerprint": publisher.approval_fingerprint("carousel", caption, assets, settings),
                }
            },
        }
        publisher.atomic_write(publisher.approval_path(article), json.dumps(approval, ensure_ascii=False))

    def test_prepare_converts_five_cards_to_jpeg_with_public_urls(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            article = self.make_article(Path(temporary))
            manifest = publisher.prepare_assets(
                article,
                "https://cdn.example.com/instagram/example",
                None,
                None,
                92,
                False,
            )
            self.assertEqual(manifest["status"], "prepared")
            self.assertEqual(len(manifest["cards"]), 5)
            self.assertEqual(
                manifest["cards"][0]["public_url"],
                "https://cdn.example.com/instagram/example/carousel/01.jpg",
            )
            for index in range(1, 6):
                prepared = article / "publish" / "instagram" / "carousel" / ("{:02d}.jpg".format(index))
                self.assertTrue(prepared.is_file())
                self.assertEqual(publisher.jpeg_dimensions(prepared), (1080, 1350))
            self.assertEqual(
                publisher.instagram_caption(article),
                "자연스러운 한국어 게시글입니다.\n\n#여행뉴스 #여행업계",
            )
            self.approve_current_carousel_locally(article)
            dry_run = publisher.publish_carousel(
                Namespace(article_dir=article, dry_run=True, not_ai_generated=False)
            )
            self.assertTrue(dry_run["dry_run"])
            self.assertEqual(len(dry_run["public_urls"]), 5)
            self.assertEqual(dry_run["approval"], "valid")

    def test_prepare_always_regenerates_current_rendered_cards(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            article = self.make_article(Path(temporary))
            first = publisher.prepare_assets(
                article, "https://cdn.example.com/instagram/example", None, None, 92, False
            )
            rendered = article / "rendered" / "01-neobrutalism-card.png"
            Image.new("RGB", (1080, 1350), (240, 30, 20)).save(rendered)
            second = publisher.prepare_assets(
                article, "https://cdn.example.com/instagram/example", None, None, 92, False
            )
            self.assertNotEqual(first["cards"][0]["source_sha256"], second["cards"][0]["source_sha256"])
            self.assertNotEqual(first["cards"][0]["sha256"], second["cards"][0]["sha256"])

    def test_changed_card_invalidates_durable_approval(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            article = self.make_article(Path(temporary))
            publisher.prepare_assets(article, "https://cdn.example.com/instagram/example", None, None, 92, False)
            self.approve_current_carousel_locally(article)
            assets = publisher.load_assets(article)
            publisher.require_valid_approval(
                article,
                "carousel",
                publisher.instagram_caption(article),
                assets,
                {"is_ai_generated": True},
            )
            Image.new("RGB", (1080, 1350), (10, 200, 40)).save(
                article / "rendered" / "01-neobrutalism-card.png"
            )
            with self.assertRaises(publisher.PublishError):
                publisher.validate_current_local_assets(article, assets, "carousel")

    def test_idempotency_refuses_second_published_post(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            original_db_path = publisher.ARTICLES_DB_PATH
            try:
                publisher.ARTICLES_DB_PATH = Path(temporary) / "articles.sqlite3"
                connection = sqlite3.connect(str(publisher.ARTICLES_DB_PATH))
                connection.execute(
                    "CREATE TABLE articles (id INTEGER PRIMARY KEY, canonical_url TEXT, package_dir TEXT)"
                )
                connection.execute(
                    "INSERT INTO articles(id, canonical_url, package_dir) VALUES (1, ?, ?)",
                    ("https://skift.com/example", "runs/skift/example"),
                )
                connection.commit()
                connection.close()
                database = publisher.open_database()
                article = publisher.ArticleRecord(1, "https://skift.com/example", "runs/skift/example")
                first = publisher.create_or_resume_publication(
                    database, article, "carousel", "캡션", ["asset-hash"]
                )
                same = publisher.create_or_resume_publication(
                    database, article, "carousel", "캡션", ["asset-hash"]
                )
                self.assertEqual(first.publication_id, same.publication_id)
                publisher.update_publication(
                    database,
                    first.publication_id,
                    status="published",
                    published_media_id="123",
                    published=True,
                )
                with self.assertRaises(publisher.PublishError):
                    publisher.create_or_resume_publication(
                        database, article, "carousel", "캡션", ["asset-hash"]
                    )
                database.close()
            finally:
                publisher.ARTICLES_DB_PATH = original_db_path

    def test_active_lease_blocks_second_worker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            original_db_path = publisher.ARTICLES_DB_PATH
            try:
                publisher.ARTICLES_DB_PATH = Path(temporary) / "articles.sqlite3"
                connection = sqlite3.connect(str(publisher.ARTICLES_DB_PATH))
                connection.execute(
                    "CREATE TABLE articles (id INTEGER PRIMARY KEY, canonical_url TEXT, package_dir TEXT)"
                )
                connection.execute(
                    "INSERT INTO articles(id, canonical_url, package_dir) VALUES (1, ?, ?)",
                    ("https://skift.com/example", "runs/skift/example"),
                )
                connection.commit()
                connection.close()
                first_connection = publisher.open_database()
                article = publisher.ArticleRecord(1, "https://skift.com/example", "runs/skift/example")
                publication = publisher.create_or_resume_publication(
                    first_connection, article, "carousel", "캡션", ["asset-hash"]
                )
                publisher.claim_publication(first_connection, publication.publication_id, "worker-one", 300)
                second_connection = publisher.open_database()
                with self.assertRaises(publisher.PublishError):
                    publisher.claim_publication(second_connection, publication.publication_id, "worker-two", 300)
                second_connection.close()
                first_connection.close()
            finally:
                publisher.ARTICLES_DB_PATH = original_db_path

    def test_published_state_is_not_downgraded_by_late_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            original_db_path = publisher.ARTICLES_DB_PATH
            try:
                publisher.ARTICLES_DB_PATH = Path(temporary) / "articles.sqlite3"
                connection = sqlite3.connect(str(publisher.ARTICLES_DB_PATH))
                connection.execute(
                    "CREATE TABLE articles (id INTEGER PRIMARY KEY, canonical_url TEXT, package_dir TEXT)"
                )
                connection.execute(
                    "INSERT INTO articles(id, canonical_url, package_dir) VALUES (1, ?, ?)",
                    ("https://skift.com/example", "runs/skift/example"),
                )
                connection.commit()
                connection.close()
                database = publisher.open_database()
                article_record = publisher.ArticleRecord(1, "https://skift.com/example", "runs/skift/example")
                publication = publisher.create_or_resume_publication(
                    database, article_record, "carousel", "캡션", ["asset-hash"]
                )
                publisher.update_publication(
                    database, publication.publication_id, status="published", published_media_id="media-1", published=True
                )
                article_dir = Path(temporary) / "package"
                article_dir.mkdir()
                publisher.mark_error_and_mirror(
                    database,
                    article_dir,
                    article_record,
                    publication,
                    RuntimeError("late mirror failure"),
                )
                current = publisher.publication_for(database, 1, "carousel")
                self.assertIsNotNone(current)
                self.assertEqual(current.status, "published")
                database.close()
            finally:
                publisher.ARTICLES_DB_PATH = original_db_path

    def test_public_media_preflight_binds_cdn_bytes_to_manifest_hash(self) -> None:
        payload = b"jpeg-bytes-from-cdn"

        class FakeResponse:
            status = 200
            headers = {"Content-Type": "image/jpeg", "Content-Length": str(len(payload))}

            def __init__(self) -> None:
                self.offset = 0

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def geturl(self) -> str:
                return "https://cdn.example.com/card.jpg"

            def getcode(self) -> int:
                return 200

            def read(self, amount: int) -> bytes:
                value = payload[self.offset : self.offset + amount]
                self.offset += len(value)
                return value

        class FakeOpener:
            def open(self, request, timeout: int):
                return FakeResponse()

        expected = publisher.sha256_text(payload.decode("utf-8"))
        with mock.patch.object(publisher, "build_opener", return_value=FakeOpener()):
            verified = publisher.verify_public_media(
                "https://cdn.example.com/card.jpg", "image/jpeg", expected, 1024, "Card 01", 5
            )
        self.assertEqual(verified["sha256"], expected)
        with mock.patch.object(publisher, "build_opener", return_value=FakeOpener()):
            with self.assertRaises(publisher.PublishError):
                publisher.verify_public_media(
                    "https://cdn.example.com/card.jpg", "image/jpeg", "not-the-same", 1024, "Card 01", 5
                )


if __name__ == "__main__":
    unittest.main()
