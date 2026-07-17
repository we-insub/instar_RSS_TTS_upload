#!/usr/bin/env python3
"""Collect Skift RSS metadata and create review-ready card-news packages.

This collector intentionally stores RSS metadata and a short RSS summary only.
It does not download publisher photos, article pages, or media assets.  Images
for the package must be original generated/licensed assets added later.
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_module
import json
import re
import sqlite3
import sys
import unicodedata
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data" / "skift"
RUNS_DIR = ROOT / "runs" / "skift"
TEMPLATES_DIR = ROOT / "templates"
DEFAULT_FEED_URL = "https://skift.com/feed/"
# Korea Standard Time is UTC+09:00 and has no daylight-saving adjustment.
# A fixed offset keeps this collector compatible with macOS's older Python 3.8.
KST = timezone(timedelta(hours=9), name="KST")
USER_AGENT = "SkiftCardNewsCollector/1.0 (+local editorial workflow)"


@dataclass
class FeedEntry:
    title: str
    canonical_url: str
    guid: str
    published_at_kst: Optional[str]
    author: str
    categories: List[str]
    rss_summary: str
    source_key: str


class HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: List[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)

    def text(self) -> str:
        return " ".join(self.parts)


def now_kst() -> datetime:
    return datetime.now(tz=KST)


def iso_now_kst() -> str:
    return now_kst().isoformat(timespec="seconds")


def compact_text(value: Optional[str]) -> str:
    return re.sub(r"\s+", " ", (value or "")).strip()


def html_to_text(value: Optional[str]) -> str:
    parser = HtmlTextExtractor()
    parser.feed(html_module.unescape(value or ""))
    parser.close()
    return compact_text(parser.text())


def canonicalize_url(value: str) -> str:
    """Remove tracking-only URL parts while preserving a source URL's path."""
    split = urlsplit(value.strip())
    scheme = (split.scheme or "https").lower()
    netloc = split.netloc.lower()
    path = split.path or "/"
    if path != "/":
        path = path.rstrip("/")

    tracking_keys = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref"}
    query = [
        (key, item)
        for key, item in parse_qsl(split.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in tracking_keys
    ]
    return urlunsplit((scheme, netloc, path, urlencode(query, doseq=True), ""))


def feed_page_url(feed_url: str, page_number: int) -> str:
    if page_number == 1:
        return feed_url
    split = urlsplit(feed_url)
    query = [(key, value) for key, value in parse_qsl(split.query) if key != "paged"]
    query.append(("paged", str(page_number)))
    return urlunsplit((split.scheme, split.netloc, split.path, urlencode(query), ""))


def parse_published_at(value: Optional[str]) -> Optional[str]:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(KST).isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return None


def source_key_for(guid: str, canonical_url: str) -> str:
    match = re.search(r"(?:[?&]p=|/p/)(\d+)", guid or "")
    if match:
        return "skift:post:" + match.group(1)
    fallback = hashlib.sha256(canonical_url.encode("utf-8")).hexdigest()
    return "skift:url:" + fallback


def slugify_title(title: str) -> str:
    normalized = unicodedata.normalize("NFKC", title).strip().lower()
    allowed: List[str] = []
    for character in normalized:
        if character.isalnum():
            allowed.append(character)
        elif character in {" ", "-", "_"}:
            allowed.append("-")
    slug = re.sub(r"-+", "-", "".join(allowed)).strip("-")
    return (slug or "untitled-article")[:76].rstrip("-")


def package_path(entry: FeedEntry) -> Path:
    published_date = (entry.published_at_kst or iso_now_kst())[:10]
    url_hash = hashlib.sha256(entry.canonical_url.encode("utf-8")).hexdigest()[:8]
    directory_name = "{}--{}--{}".format(published_date, slugify_title(entry.title), url_hash)
    return RUNS_DIR / published_date / directory_name


def open_database() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DATA_DIR / "articles.sqlite3", timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS feed_cache (
          feed_url TEXT PRIMARY KEY,
          etag TEXT,
          last_modified TEXT,
          last_checked_at_kst TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS articles (
          id INTEGER PRIMARY KEY,
          source TEXT NOT NULL,
          source_key TEXT NOT NULL UNIQUE,
          canonical_url TEXT NOT NULL UNIQUE,
          guid TEXT,
          title TEXT NOT NULL,
          published_at_kst TEXT,
          collected_at_kst TEXT NOT NULL,
          package_dir TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'collected_needs_review'
        );

        CREATE INDEX IF NOT EXISTS idx_articles_collected_at
          ON articles(collected_at_kst DESC);
        """
    )
    connection.commit()
    return connection


def cache_headers(connection: sqlite3.Connection, feed_url: str, force: bool) -> Dict[str, str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.1",
        "Accept-Encoding": "identity",
    }
    if force:
        return headers
    row = connection.execute(
        "SELECT etag, last_modified FROM feed_cache WHERE feed_url = ?", (feed_url,)
    ).fetchone()
    if row:
        if row["etag"]:
            headers["If-None-Match"] = row["etag"]
        if row["last_modified"]:
            headers["If-Modified-Since"] = row["last_modified"]
    return headers


def update_feed_cache(
    connection: sqlite3.Connection,
    feed_url: str,
    etag: Optional[str],
    last_modified: Optional[str],
) -> None:
    existing = connection.execute(
        "SELECT etag, last_modified FROM feed_cache WHERE feed_url = ?", (feed_url,)
    ).fetchone()
    connection.execute(
        """
        INSERT INTO feed_cache(feed_url, etag, last_modified, last_checked_at_kst)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(feed_url) DO UPDATE SET
          etag = excluded.etag,
          last_modified = excluded.last_modified,
          last_checked_at_kst = excluded.last_checked_at_kst
        """,
        (
            feed_url,
            etag if etag is not None else (existing["etag"] if existing else None),
            last_modified
            if last_modified is not None
            else (existing["last_modified"] if existing else None),
            iso_now_kst(),
        ),
    )
    connection.commit()


def fetch_feed(
    connection: sqlite3.Connection,
    feed_url: str,
    force: bool,
    persist_cache: bool = True,
) -> Tuple[Optional[bytes], bool]:
    request = Request(feed_url, headers=cache_headers(connection, feed_url, force))
    try:
        with urlopen(request, timeout=25) as response:
            body = response.read()
            if persist_cache:
                update_feed_cache(
                    connection,
                    feed_url,
                    response.headers.get("ETag"),
                    response.headers.get("Last-Modified"),
                )
            return body, False
    except HTTPError as error:
        if error.code == 304:
            if persist_cache:
                update_feed_cache(connection, feed_url, None, None)
            return None, True
        raise RuntimeError("RSS request failed (HTTP {}): {}".format(error.code, feed_url)) from error
    except URLError as error:
        raise RuntimeError("RSS request failed: {} ({})".format(feed_url, error.reason)) from error


def element_text(parent: ET.Element, tag: str) -> str:
    child = parent.find(tag)
    return compact_text(child.text if child is not None else "")


def parse_rss(xml_bytes: bytes) -> List[FeedEntry]:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as error:
        raise RuntimeError("Skift RSS XML could not be parsed") from error

    channel = root.find("channel")
    if channel is None:
        raise RuntimeError("Skift RSS did not contain an RSS channel")

    entries: List[FeedEntry] = []
    dc_creator = "{http://purl.org/dc/elements/1.1/}creator"
    for item in channel.findall("item"):
        title = element_text(item, "title") or "Untitled Skift article"
        canonical_url = canonicalize_url(element_text(item, "link"))
        if not canonical_url:
            continue
        guid = element_text(item, "guid")
        summary_element = item.find("description")
        summary = html_to_text(summary_element.text if summary_element is not None else "")
        categories = [compact_text(category.text) for category in item.findall("category")]
        categories = [category for category in categories if category]
        published_at_kst = parse_published_at(element_text(item, "pubDate"))
        author_element = item.find(dc_creator)
        author = compact_text(author_element.text if author_element is not None else "")
        entries.append(
            FeedEntry(
                title=title,
                canonical_url=canonical_url,
                guid=guid,
                published_at_kst=published_at_kst,
                author=author,
                categories=categories,
                rss_summary=summary,
                source_key=source_key_for(guid, canonical_url),
            )
        )
    return entries


def atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_name(path.name + ".tmp")
    temporary_path.write_text(content, encoding="utf-8")
    temporary_path.replace(path)


def write_if_missing(path: Path, content: str) -> None:
    if not path.exists():
        atomic_write(path, content)


def markdown_safe(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ").strip()


def read_template(name: str) -> str:
    template_path = TEMPLATES_DIR / name
    if not template_path.exists():
        raise RuntimeError("Missing template: {}".format(template_path))
    return template_path.read_text(encoding="utf-8")


def replace_tokens(content: str, replacements: Dict[str, str]) -> str:
    rendered = content
    for token, value in replacements.items():
        rendered = rendered.replace("{{" + token + "}}", value)
    return rendered


def source_footer(entry: FeedEntry) -> str:
    return "원문 표기 확인 필요 · 출처: Skift · {} 수집".format(iso_now_kst()[:10])


def card_data(entry: FeedEntry) -> Dict[str, object]:
    roles = [
        ("01", "change_hook", "변화 훅"),
        ("02", "what_changed", "무엇이 달라졌나"),
        ("03", "evidence_or_case", "근거 또는 사례"),
        ("04", "reader_relevance", "여행자 관점의 의미"),
        ("05", "takeaway_and_source", "결론·출처"),
    ]
    return {
        "template": "neobrutalism-photo-news-card-v2",
        "output_size": "1080x1350",
        "image_area_ratio": "1:1",
        "language": "ko-KR",
        "publish_date_kst": "{{upload_date_kst}}",
        "source": {
            "name": "Skift",
            "canonical_url": entry.canonical_url,
            "original_title": entry.title,
            "published_at_kst": entry.published_at_kst,
            "source_content_type": "unknown_verify_manually",
        },
        "cards": [
            {
                "id": card_id,
                "role": role,
                "purpose": purpose,
                "small_title": "{{small_title}}",
                "main_title": "{{main_title}}",
                "caption": "{{caption}}",
                "source_footer": source_footer(entry),
                "image_path": "images/{}-generated.png".format(card_id),
                "image_status": "pending_original_generated_or_licensed_asset",
            }
            for card_id, role, purpose in roles
        ],
    }


def create_article_package(entry: FeedEntry) -> Path:
    package_dir = package_path(entry)
    source_dir = package_dir / "source"
    cards_dir = package_dir / "cards"
    images_dir = package_dir / "images"
    rendered_dir = package_dir / "rendered"
    for directory in (source_dir, cards_dir, images_dir, rendered_dir):
        directory.mkdir(parents=True, exist_ok=True)

    collected_at = iso_now_kst()
    source_payload = {
        "source": "Skift",
        "source_key": entry.source_key,
        "guid": entry.guid,
        "canonical_url": entry.canonical_url,
        "original_title": entry.title,
        "published_at_kst": entry.published_at_kst,
        "author": entry.author,
        "categories": entry.categories,
        "rss_summary": entry.rss_summary,
        "collected_at_kst": collected_at,
        "usage_policy": {
            "store": "RSS metadata and short summary only",
            "do_not_reuse": "publisher photos, thumbnails, screenshots, logos, copied article body",
            "image_requirement": "use original generated or appropriately licensed image assets",
        },
    }
    write_if_missing(
        source_dir / "article.json",
        json.dumps(source_payload, ensure_ascii=False, indent=2) + "\n",
    )
    write_if_missing(
        source_dir / "source.md",
        "# 원문 메타데이터\n\n"
        "- 원문 제목: {}\n"
        "- 원문 URL: {}\n"
        "- 발행 시각(KST): {}\n"
        "- RSS 수집 시각(KST): {}\n"
        "- 작성자: {}\n"
        "- 카테고리: {}\n\n"
        "## RSS 요약 (검토용, 게시물 문구 재사용 금지)\n\n{}\n\n"
        "## 사용 제한\n\n"
        "- 이 패키지는 후보 탐지와 검토용입니다.\n"
        "- Skift 원문 사진·썸네일·스크린샷·로고·본문을 카드나 릴스에 재사용하지 않습니다.\n"
        "- 사실은 원문 또는 1차 출처에서 다시 확인한 뒤, 자체 한국어 문장과 생성/라이선스 이미지를 사용합니다.\n".format(
            markdown_safe(entry.title),
            entry.canonical_url,
            entry.published_at_kst or "미확인",
            collected_at,
            markdown_safe(entry.author or "미확인"),
            ", ".join(entry.categories) or "미분류",
            markdown_safe(entry.rss_summary or "RSS 요약 없음"),
        ),
    )
    write_if_missing(
        package_dir / "brief.md",
        "# 콘텐츠 브리프 — 검토 필요\n\n"
        "- 원문: [{}]({})\n"
        "- 원문 제목: {}\n"
        "- 수집 상태: `collected_needs_review`\n"
        "- 후원/광고 여부: `원문 페이지에서 확인 필요`\n\n"
        "## 검증할 사실\n\n"
        "- [ ] 사실 1: \n"
        "- [ ] 사실 2: \n"
        "- [ ] 사실 3: \n\n"
        "## 한국 독자에게 연결할 한 줄\n\n"
        "- [ ] 기사에 없는 추정은 사실처럼 쓰지 않는다.\n\n"
        "## 영문 기사 의미 구조 — 직역 전 필수\n\n"
        "- [ ] 배경/맥락: \n"
        "- [ ] 핵심 변화: \n"
        "- [ ] 근거·사례: \n"
        "- [ ] 독자에게 연결할 점: \n\n"
        "## 한국어 편집 검수\n\n"
        "- [ ] 영어 어순·문단 순서가 아니라 한국어 흐름으로 다시 썼다.\n"
        "- [ ] 번역투, 모호한 대명사, 어색한 수식어 연결이 없다.\n"
        "- [ ] 카드·TTS·자막이 같은 검증 사실과 의미 구조를 사용한다.\n\n"
        "## 편집 결정\n\n"
        "- [ ] 카드뉴스 생성\n"
        "- [ ] 릴스 대본 생성\n"
        "- [ ] 보류/제외\n".format(markdown_safe(entry.title), entry.canonical_url, markdown_safe(entry.title)),
    )

    replacement_values = {
        "canonical_article_url": entry.canonical_url,
        "original_article_title": markdown_safe(entry.title),
        "article_published_at": entry.published_at_kst or "{{article_published_at}}",
        "collected_at_kst": collected_at,
        "source_name": "Skift",
        "rss_summary": markdown_safe(entry.rss_summary or "{{verified_article_summary}}"),
        "source_footer": source_footer(entry),
    }
    write_if_missing(
        package_dir / "card-news.md",
        replace_tokens(read_template("neobrutalism-card-news-5.md"), replacement_values),
    )
    write_if_missing(
        package_dir / "image-prompts.md",
        replace_tokens(read_template("image-generation-common.md"), replacement_values),
    )
    write_if_missing(
        package_dir / "korean-localization.md",
        replace_tokens(read_template("korean-editorial-localization.md"), replacement_values),
    )
    write_if_missing(
        package_dir / "reel-script.md",
        replace_tokens(read_template("reel-script-5-scenes.md"), replacement_values),
    )
    write_if_missing(
        cards_dir / "card-data.json",
        json.dumps(card_data(entry), ensure_ascii=False, indent=2) + "\n",
    )
    write_if_missing(images_dir / ".gitkeep", "")
    write_if_missing(rendered_dir / ".gitkeep", "")
    manifest = {
        "version": 1,
        "status": "collected_needs_review",
        "created_at_kst": collected_at,
        "source_key": entry.source_key,
        "canonical_url": entry.canonical_url,
        "original_title": entry.title,
        "artifacts": {
            "source": "source/article.json",
            "brief": "brief.md",
            "card_template": "card-news.md",
            "image_prompts": "image-prompts.md",
            "korean_localization": "korean-localization.md",
            "reel_script": "reel-script.md",
            "card_data": "cards/card-data.json",
            "images_dir": "images",
            "rendered_dir": "rendered",
        },
    }
    write_if_missing(package_dir / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return package_dir


def sort_entries(entries: Iterable[FeedEntry]) -> List[FeedEntry]:
    unique: Dict[str, FeedEntry] = {}
    for entry in entries:
        unique.setdefault(entry.source_key, entry)
    return sorted(
        unique.values(),
        key=lambda entry: entry.published_at_kst or "",
        reverse=True,
    )


def export_seen_urls(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        "SELECT canonical_url FROM articles WHERE source = 'Skift' ORDER BY collected_at_kst ASC"
    ).fetchall()
    lines = [
        "# SQLite articles.sqlite3 is the authoritative deduplication store.",
        "# This file is a read-only human-readable export of collected URLs.",
    ]
    lines.extend(row["canonical_url"] for row in rows)
    atomic_write(DATA_DIR / "seen_urls.txt", "\n".join(lines) + "\n")


def is_seen(connection: sqlite3.Connection, entry: FeedEntry) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM articles WHERE source_key = ? OR canonical_url = ? LIMIT 1",
            (entry.source_key, entry.canonical_url),
        ).fetchone()
        is not None
    )


def process_entry(connection: sqlite3.Connection, entry: FeedEntry, dry_run: bool) -> Tuple[bool, str]:
    if dry_run:
        return (not is_seen(connection, entry), "dry_run")

    connection.execute("BEGIN IMMEDIATE")
    try:
        if is_seen(connection, entry):
            connection.rollback()
            return False, "already_seen"
        package_dir = create_article_package(entry)
        relative_package_dir = str(package_dir.relative_to(ROOT))
        connection.execute(
            """
            INSERT INTO articles(
              source, source_key, canonical_url, guid, title,
              published_at_kst, collected_at_kst, package_dir, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "Skift",
                entry.source_key,
                entry.canonical_url,
                entry.guid,
                entry.title,
                entry.published_at_kst,
                iso_now_kst(),
                relative_package_dir,
                "collected_needs_review",
            ),
        )
        connection.commit()
        return True, relative_package_dir
    except Exception:
        connection.rollback()
        raise


def run(args: argparse.Namespace) -> int:
    connection = open_database()
    try:
        entries: List[FeedEntry] = []
        checked_pages = 0
        not_modified_pages = 0
        for page_number in range(1, args.pages + 1):
            page_url = feed_page_url(args.feed_url, page_number)
            body, not_modified = fetch_feed(
                connection,
                page_url,
                force=args.force or args.dry_run,
                # A limited run intentionally leaves part of a page unprocessed.
                # Do not cache that response as fully scanned, or a later 304 could
                # hide the remaining entries from a full collection run.
                persist_cache=not args.dry_run and args.limit == 0,
            )
            checked_pages += 1
            if not_modified:
                not_modified_pages += 1
                continue
            if body:
                entries.extend(parse_rss(body))

        candidates = sort_entries(entries)
        parsed_candidate_count = len(candidates)

        created: List[Dict[str, str]] = []
        skipped = 0
        for entry in candidates:
            if args.limit > 0 and len(created) >= args.limit:
                break
            was_created, detail = process_entry(connection, entry, dry_run=args.dry_run)
            if was_created:
                created.append({"title": entry.title, "url": entry.canonical_url, "detail": detail})
            else:
                skipped += 1

        if not args.dry_run:
            export_seen_urls(connection)

        print(
            json.dumps(
                {
                    "source": "Skift",
                    "feed_url": args.feed_url,
                    "checked_pages": checked_pages,
                    "not_modified_pages": not_modified_pages,
                    "parsed_candidates": parsed_candidate_count,
                    "created": created,
                    "created_count": len(created),
                    "skipped_count": skipped,
                    "dry_run": args.dry_run,
                    "finished_at_kst": iso_now_kst(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    finally:
        connection.close()


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--feed-url", default=DEFAULT_FEED_URL)
    parser.add_argument(
        "--pages",
        type=int,
        default=3,
        help="RSS pages to inspect; Skift exposes about 10 items per page.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum new candidates to process; 0 means no limit.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Ignore ETag/Last-Modified cache for this run.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and report candidates without creating packages or DB rows.",
    )
    parsed = parser.parse_args(argv)
    if parsed.pages < 1:
        parser.error("--pages must be at least 1")
    if parsed.limit < 0:
        parser.error("--limit cannot be negative")
    return parsed


if __name__ == "__main__":
    try:
        raise SystemExit(run(parse_args()))
    except RuntimeError as error:
        print("collector error: {}".format(error), file=sys.stderr)
        raise SystemExit(1)
