#!/usr/bin/env python3
"""Prepare and publish one article package to Instagram via the Graph API.

This module deliberately separates content collection from publication. It never
downloads publisher media and never posts unless ``--confirm-publish`` is passed.

Workflow:
  1. Render five card PNGs with render_neobrutalism_cards.py.
  2. Run ``prepare`` to make Instagram-ready JPEG assets and an asset manifest.
  3. Copy ``publish/instagram/`` to a public HTTPS media host, or supply its
     matching ``--media-base-url`` during prepare.
  4. Run ``publish-carousel`` and/or ``publish-reel`` with Meta credentials in
     environment variables.

Example:
  python3 pipeline/publish_instagram.py prepare runs/skift/... \
    --media-base-url https://cdn.example.com/instagram/article-123

  META_IG_ACCESS_TOKEN='...' META_IG_USER_ID='...' \
  python3 pipeline/publish_instagram.py publish-carousel runs/skift/... \
    --confirm-publish
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


ROOT = Path(__file__).resolve().parents[1]
ARTICLES_DB_PATH = ROOT / "data" / "skift" / "articles.sqlite3"
DEFAULT_API_VERSION = os.environ.get("META_IG_API_VERSION", "v25.0")
DEFAULT_GRAPH_HOST = "https://graph.instagram.com"
DEFAULT_POLL_INTERVAL_SECONDS = 60
DEFAULT_POLL_TIMEOUT_SECONDS = 300
CARD_COUNT = 5
KST = timezone(timedelta(hours=9), name="KST")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_REEL_BYTES = 300 * 1024 * 1024
MIN_REEL_SECONDS = 3.0
MAX_REEL_SECONDS = 15 * 60.0
DEFAULT_PUBLIC_MEDIA_TIMEOUT_SECONDS = 120


class PublishError(RuntimeError):
    """A recoverable validation, state, or Meta API error."""


class MetaApiError(PublishError):
    """A Graph API request did not succeed."""


@dataclass
class ArticleRecord:
    article_id: int
    canonical_url: str
    package_dir: str


@dataclass
class PublicationRecord:
    publication_id: int
    article_id: int
    post_kind: str
    status: str
    idempotency_key: str
    caption_sha256: str
    root_container_id: Optional[str]
    published_media_id: Optional[str]
    published_permalink: Optional[str]
    publish_requested_at_kst: Optional[str]
    published_at_kst: Optional[str]
    last_error: Optional[str]
    worker_id: Optional[str]
    lease_expires_at_kst: Optional[str]


def now_kst() -> str:
    return datetime.now(tz=KST).isoformat(timespec="seconds")


def relative_to_root(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError as error:
        raise PublishError("Article package must be inside the workspace: {}".format(path)) from error


def atomic_write(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=str(path.parent), delete=False, prefix=path.name + "."
    ) as temporary:
        temporary.write(value)
        temporary_path = Path(temporary.name)
    temporary_path.replace(path)


def load_json(path: Path) -> Dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise PublishError("Missing required file: {}".format(path)) from error
    except json.JSONDecodeError as error:
        raise PublishError("Invalid JSON: {}".format(path)) from error
    if not isinstance(value, dict):
        raise PublishError("Expected a JSON object in {}".format(path))
    return value


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while True:
            block = source.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def compact_text(value: Any) -> str:
    return " ".join(str(value or "").split())


def require_https_url(value: Any, label: str) -> str:
    url = str(value or "").strip()
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise PublishError("{} must be a public HTTPS URL: {}".format(label, url or "(empty)"))
    return url


def require_nonempty(value: Any, label: str) -> str:
    text = compact_text(value)
    if not text:
        raise PublishError("{} is required".format(label))
    return text


def publication_dir(article_dir: Path) -> Path:
    return article_dir / "publish" / "instagram"


def assets_path(article_dir: Path) -> Path:
    return publication_dir(article_dir) / "assets.json"


def package_state_path(article_dir: Path) -> Path:
    return publication_dir(article_dir) / "publish.json"


def source_article(article_dir: Path) -> Dict[str, Any]:
    return load_json(article_dir / "source" / "article.json")


def production_content(article_dir: Path) -> Dict[str, Any]:
    return load_json(article_dir / "production" / "content.json")


def find_rendered_cards(article_dir: Path) -> List[Path]:
    rendered = article_dir / "rendered"
    paths: List[Path] = []
    for index in range(1, CARD_COUNT + 1):
        prefix = "{:02d}-neobrutalism-card".format(index)
        candidates = [
            rendered / (prefix + ".png"),
            rendered / (prefix + ".jpg"),
            rendered / (prefix + ".jpeg"),
        ]
        chosen = next((candidate for candidate in candidates if candidate.is_file()), None)
        if chosen is None:
            raise PublishError(
                "Missing rendered card {:02d}. Run the card renderer first; expected {}".format(
                    index, rendered / (prefix + ".png")
                )
            )
        paths.append(chosen)
    return paths


def jpeg_dimensions(path: Path) -> Tuple[int, int]:
    try:
        from PIL import Image  # type: ignore

        with Image.open(path) as image:
            return image.size
    except ImportError:
        pass
    except OSError as error:
        raise PublishError("Could not inspect image {}: {}".format(path, error)) from error

    sips = shutil.which("sips")
    if not sips:
        raise PublishError("Image inspection requires Pillow or macOS sips")
    result = subprocess.run(
        [sips, "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise PublishError("Could not inspect image {}: {}".format(path, result.stderr.strip()))
    values: Dict[str, int] = {}
    for line in result.stdout.splitlines():
        if ":" not in line:
            continue
        key, raw_value = line.split(":", 1)
        key = key.strip()
        if key in {"pixelWidth", "pixelHeight"}:
            values[key] = int(raw_value.strip())
    if "pixelWidth" not in values or "pixelHeight" not in values:
        raise PublishError("Could not read dimensions for {}".format(path))
    return values["pixelWidth"], values["pixelHeight"]


def convert_to_jpeg(source: Path, destination: Path, quality: int) -> Tuple[int, int]:
    """Convert a rendered PNG/JPEG to opaque JPEG without relying on a shell pipeline."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        from PIL import Image  # type: ignore

        with Image.open(source) as original:
            image = original.convert("RGBA")
            background = Image.new("RGB", image.size, "white")
            background.paste(image, mask=image.getchannel("A"))
            with tempfile.NamedTemporaryFile(
                suffix=".jpg", dir=str(destination.parent), delete=False, prefix=destination.stem + "."
            ) as temporary:
                temporary_path = Path(temporary.name)
            try:
                background.save(str(temporary_path), format="JPEG", quality=quality, optimize=True)
                temporary_path.replace(destination)
            finally:
                if temporary_path.exists():
                    temporary_path.unlink()
            return background.size
    except ImportError:
        pass
    except OSError as error:
        raise PublishError("Could not convert {} to JPEG: {}".format(source, error)) from error

    sips = shutil.which("sips")
    if not sips:
        raise PublishError("JPEG conversion requires Pillow or macOS sips")
    with tempfile.NamedTemporaryFile(
        suffix=".jpg", dir=str(destination.parent), delete=False, prefix=destination.stem + "."
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        result = subprocess.run(
            [
                sips,
                "-s",
                "format",
                "jpeg",
                "-s",
                "formatOptions",
                str(quality),
                str(source),
                "--out",
                str(temporary_path),
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            raise PublishError("Could not convert {} to JPEG: {}".format(source, result.stderr.strip()))
        temporary_path.replace(destination)
    finally:
        if temporary_path.exists():
            temporary_path.unlink()
    return jpeg_dimensions(destination)


def validate_card_image(path: Path) -> Tuple[int, int]:
    """Check the local JPEG against Meta's image constraints before deployment."""
    if not path.is_file():
        raise PublishError("Prepared card is missing: {}".format(path))
    size_bytes = path.stat().st_size
    if size_bytes > MAX_IMAGE_BYTES:
        raise PublishError(
            "Card {} is {:.1f} MB; Instagram JPEG cards must be 8 MB or smaller. "
            "Lower --jpeg-quality and run prepare again.".format(path.name, size_bytes / 1024 / 1024)
        )
    width, height = jpeg_dimensions(path)
    if (width, height) != (1080, 1350):
        raise PublishError(
            "Card {} must be exactly 1080×1350 before Instagram upload; got {}×{}".format(
                path.name, width, height
            )
        )
    try:
        from PIL import Image  # type: ignore

        with Image.open(path) as image:
            if image.format != "JPEG":
                raise PublishError("Card {} must be a JPEG file".format(path.name))
            # CMYK JPEGs are a common source of incorrect colors in social upload
            # pipelines. RGB is the expected sRGB-compatible pixel layout here.
            if image.mode != "RGB":
                raise PublishError(
                    "Card {} must use RGB/sRGB-compatible color, not {}".format(path.name, image.mode)
                )
    except ImportError:
        # macOS sips remains a supported runtime fallback for the conversion and
        # dimension check above. Pillow gives the stronger RGB validation when
        # available, which it is in the documented development environment.
        pass
    except OSError as error:
        raise PublishError("Could not validate JPEG {}: {}".format(path, error)) from error
    return width, height


def parse_fraction(value: Any) -> float:
    raw = str(value or "")
    if "/" in raw:
        numerator, denominator = raw.split("/", 1)
        try:
            denominator_value = float(denominator)
            return float(numerator) / denominator_value if denominator_value else 0.0
        except ValueError:
            return 0.0
    try:
        return float(raw)
    except ValueError:
        return 0.0


def mp4_moov_before_mdat(path: Path) -> bool:
    """Require fast-start MP4/MOV layout so Meta can retrieve it reliably."""
    total_size = path.stat().st_size
    offset = 0
    with path.open("rb") as source:
        while offset + 8 <= total_size:
            source.seek(offset)
            header = source.read(8)
            if len(header) != 8:
                return False
            atom_size = int.from_bytes(header[:4], "big")
            atom_type = header[4:8]
            header_size = 8
            if atom_size == 1:
                extended = source.read(8)
                if len(extended) != 8:
                    return False
                atom_size = int.from_bytes(extended, "big")
                header_size = 16
            elif atom_size == 0:
                atom_size = total_size - offset
            if atom_size < header_size or offset + atom_size > total_size:
                return False
            if atom_type == b"moov":
                return True
            if atom_type == b"mdat":
                return False
            offset += atom_size
    return False


def validate_reel_file(path: Path) -> Dict[str, Any]:
    """Validate a locally generated reel before it reaches public storage."""
    if not path.is_file():
        raise PublishError("Prepared reel is missing: {}".format(path))
    if path.suffix.lower() not in {".mp4", ".mov"}:
        raise PublishError("Reel must be MP4 or MOV: {}".format(path))
    size_bytes = path.stat().st_size
    if size_bytes > MAX_REEL_BYTES:
        raise PublishError(
            "Reel {} is {:.1f} MB; Instagram reels must be 300 MB or smaller.".format(
                path.name, size_bytes / 1024 / 1024
            )
        )
    if not mp4_moov_before_mdat(path):
        raise PublishError(
            "Reel {} is not fast-start (the moov atom must be before mdat). "
            "Export with ffmpeg -movflags +faststart before preparing it.".format(path.name)
        )
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise PublishError("Reel validation requires ffprobe. Install FFmpeg before preparing a reel.")
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration,size:stream=codec_type,codec_name,width,height,avg_frame_rate,r_frame_rate",
            "-of",
            "json",
            str(path),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise PublishError("ffprobe could not inspect reel {}: {}".format(path, result.stderr.strip()))
    try:
        metadata = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise PublishError("ffprobe returned invalid JSON for {}".format(path)) from error
    streams = metadata.get("streams") if isinstance(metadata, dict) else None
    container = metadata.get("format") if isinstance(metadata, dict) else None
    if not isinstance(streams, list) or not isinstance(container, dict):
        raise PublishError("ffprobe did not return stream metadata for {}".format(path))
    video = next((stream for stream in streams if isinstance(stream, dict) and stream.get("codec_type") == "video"), None)
    audio = next((stream for stream in streams if isinstance(stream, dict) and stream.get("codec_type") == "audio"), None)
    if not isinstance(video, dict) or str(video.get("codec_name", "")).lower() not in {"h264", "hevc"}:
        raise PublishError("Reel {} must contain an H.264 or HEVC video stream".format(path.name))
    if not isinstance(audio, dict) or str(audio.get("codec_name", "")).lower() != "aac":
        raise PublishError("Reel {} must contain an AAC audio stream".format(path.name))
    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if not width or not height or max(width, height) > 1920:
        raise PublishError("Reel {} must be no larger than 1920px on either side".format(path.name))
    fps = parse_fraction(video.get("avg_frame_rate")) or parse_fraction(video.get("r_frame_rate"))
    if fps < 23 or fps > 60:
        raise PublishError("Reel {} must use a frame rate between 23 and 60 fps; got {:.2f}".format(path.name, fps))
    try:
        duration = float(container.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if not MIN_REEL_SECONDS <= duration <= MAX_REEL_SECONDS:
        raise PublishError(
            "Reel {} must be 3 seconds to 15 minutes; got {:.2f} seconds".format(path.name, duration)
        )
    return {
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "duration_seconds": round(duration, 3),
        "size_bytes": size_bytes,
        "video_codec": str(video.get("codec_name")),
        "audio_codec": str(audio.get("codec_name")),
    }


def joined_public_url(base_url: Optional[str], relative_path: str) -> Optional[str]:
    if not base_url:
        return None
    base = require_https_url(base_url, "--media-base-url").rstrip("/")
    return base + "/" + relative_path.lstrip("/")


def copy_reel(source: Path, destination: Path) -> None:
    if source.suffix.lower() not in {".mp4", ".mov"}:
        raise PublishError("Reel source must be an MP4 or MOV file: {}".format(source))
    if not source.is_file():
        raise PublishError("Reel source does not exist: {}".format(source))
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.resolve() != destination.resolve():
        with tempfile.NamedTemporaryFile(
            suffix=".mp4", dir=str(destination.parent), delete=False, prefix=destination.stem + "."
        ) as temporary:
            temporary_path = Path(temporary.name)
        try:
            shutil.copy2(str(source), str(temporary_path))
            temporary_path.replace(destination)
        finally:
            if temporary_path.exists():
                temporary_path.unlink()


def prepare_assets(
    article_dir: Path,
    media_base_url: Optional[str],
    reel_source: Optional[Path],
    reel_url: Optional[str],
    quality: int,
    dry_run: bool,
) -> Dict[str, Any]:
    if not 70 <= quality <= 100:
        raise PublishError("--jpeg-quality must be between 70 and 100")
    source = source_article(article_dir)
    card_sources = find_rendered_cards(article_dir)
    output_root = publication_dir(article_dir)
    cards_root = output_root / "carousel"
    cards: List[Dict[str, Any]] = []

    for index, source_path in enumerate(card_sources, start=1):
        output_path = cards_root / ("{:02d}.jpg".format(index))
        source_hash = sha256_file(source_path)
        if dry_run:
            width, height = jpeg_dimensions(source_path)
        else:
            # Always recreate the public JPEG from the current renderer output.
            # Reusing a previous file here could publish an older card after a
            # caption/image correction.
            width, height = convert_to_jpeg(source_path, output_path, quality)
            width, height = validate_card_image(output_path)
        if (width, height) != (1080, 1350):
            raise PublishError(
                "Card {:02d} must be exactly 1080×1350 before Instagram upload; got {}×{}".format(
                    index, width, height
                )
            )
        relative_asset_path = "carousel/{:02d}.jpg".format(index)
        cards.append(
            {
                "ordinal": index,
                "local_path": "publish/instagram/" + relative_asset_path,
                "source_path": str(source_path.relative_to(article_dir)),
                "source_sha256": source_hash,
                "mime_type": "image/jpeg",
                "width": width,
                "height": height,
                "sha256": sha256_file(output_path) if output_path.exists() else sha256_file(source_path),
                "public_url": joined_public_url(media_base_url, relative_asset_path),
            }
        )

    reel: Optional[Dict[str, Any]] = None
    if reel_source is not None:
        reel_source = reel_source.resolve()
        reel_extension = reel_source.suffix.lower()
        reel_destination = output_root / "reel" / ("reel" + reel_extension)
        if not dry_run:
            # The source can be re-rendered without changing the filename, so
            # make every prepared package from the current source bytes.
            copy_reel(reel_source, reel_destination)
        if not dry_run and not reel_destination.exists():
            raise PublishError("Prepared reel file is missing: {}".format(reel_destination))
        reel_path = reel_destination if reel_destination.exists() else reel_source
        reel_metadata = validate_reel_file(reel_path)
        relative_reel_path = "reel/" + reel_destination.name
        reel = {
            "local_path": "publish/instagram/" + relative_reel_path,
            "source_path": str(reel_source.relative_to(article_dir.resolve()))
            if article_dir.resolve() in reel_source.parents
            else str(reel_source),
            "source_sha256": sha256_file(reel_source),
            "mime_type": "video/quicktime" if reel_extension == ".mov" else "video/mp4",
            "sha256": sha256_file(reel_path),
            "public_url": require_https_url(reel_url, "--reel-url")
            if reel_url
            else joined_public_url(media_base_url, relative_reel_path),
            "metadata": reel_metadata,
        }
    elif reel_url:
        reel = {
            "local_path": None,
            "source_path": None,
            "source_sha256": None,
            "mime_type": "video/mp4",
            "sha256": None,
            "public_url": require_https_url(reel_url, "--reel-url"),
        }

    manifest = {
        "version": 2,
        "status": "prepared" if all(card["public_url"] for card in cards) else "awaiting_public_urls",
        "prepared_at_kst": now_kst(),
        "article": {
            "canonical_url": source.get("canonical_url", ""),
            "original_title": source.get("original_title", ""),
        },
        "media_base_url": media_base_url or None,
        "cards": cards,
        "reel": reel,
        "notes": [
            "Meta retrieves media from public HTTPS URLs. Local workspace paths are not publishable.",
            "Upload this publish/instagram directory to the configured media base URL before publishing.",
            "Card images are intentionally converted from PNG to JPEG for the Instagram Content Publishing API.",
        ],
    }
    if not dry_run:
        atomic_write(assets_path(article_dir), json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return manifest


def open_database() -> sqlite3.Connection:
    if not ARTICLES_DB_PATH.exists():
        raise PublishError("Skift article database not found. Run pipeline/collect_skift.py first.")
    connection = sqlite3.connect(str(ARTICLES_DB_PATH), timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS instagram_publications (
          id INTEGER PRIMARY KEY,
          article_id INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
          post_kind TEXT NOT NULL CHECK(post_kind IN ('carousel', 'reel')),
          status TEXT NOT NULL,
          idempotency_key TEXT NOT NULL UNIQUE,
          caption_sha256 TEXT NOT NULL,
          root_container_id TEXT,
          published_media_id TEXT,
          published_permalink TEXT,
          publish_requested_at_kst TEXT,
          published_at_kst TEXT,
          last_error TEXT,
          worker_id TEXT,
          lease_expires_at_kst TEXT,
          created_at_kst TEXT NOT NULL,
          updated_at_kst TEXT NOT NULL,
          UNIQUE(article_id, post_kind)
        );

        CREATE TABLE IF NOT EXISTS instagram_assets (
          id INTEGER PRIMARY KEY,
          publication_id INTEGER NOT NULL REFERENCES instagram_publications(id) ON DELETE CASCADE,
          ordinal INTEGER NOT NULL,
          local_path TEXT,
          sha256 TEXT,
          public_url TEXT NOT NULL,
          child_container_id TEXT,
          container_status TEXT,
          created_at_kst TEXT NOT NULL,
          updated_at_kst TEXT NOT NULL,
          UNIQUE(publication_id, ordinal)
        );

        CREATE INDEX IF NOT EXISTS idx_instagram_publications_status
          ON instagram_publications(status, updated_at_kst DESC);
        """
    )
    ensure_column(connection, "instagram_publications", "worker_id", "TEXT")
    ensure_column(connection, "instagram_publications", "lease_expires_at_kst", "TEXT")
    connection.commit()
    return connection


def ensure_column(connection: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    """Perform the tiny additive migration needed by existing local databases."""
    if table not in {"instagram_publications", "instagram_assets"}:
        raise PublishError("Unexpected schema migration target")
    columns = {str(row["name"]) for row in connection.execute("PRAGMA table_info({})".format(table)).fetchall()}
    if column not in columns:
        connection.execute("ALTER TABLE {} ADD COLUMN {} {}".format(table, column, definition))


def resolve_article_record(connection: sqlite3.Connection, article_dir: Path) -> ArticleRecord:
    source = source_article(article_dir)
    canonical_url = require_nonempty(source.get("canonical_url"), "source/article.json canonical_url")
    relative_dir = relative_to_root(article_dir)
    row = connection.execute(
        "SELECT id, canonical_url, package_dir FROM articles WHERE canonical_url = ? AND package_dir = ?",
        (canonical_url, relative_dir),
    ).fetchone()
    if row is None:
        matching_url = connection.execute(
            "SELECT package_dir FROM articles WHERE canonical_url = ?", (canonical_url,)
        ).fetchone()
        matching_dir = connection.execute(
            "SELECT canonical_url FROM articles WHERE package_dir = ?", (relative_dir,)
        ).fetchone()
        if matching_url is not None or matching_dir is not None:
            raise PublishError(
                "source/article.json canonical_url and the package directory do not point to the same "
                "registered article. Refuse to bind publishing state to a mismatched package."
            )
        raise PublishError(
            "This package is not registered in data/skift/articles.sqlite3. "
            "Use a package created by collect_skift.py."
        )
    return ArticleRecord(article_id=int(row["id"]), canonical_url=str(row["canonical_url"]), package_dir=str(row["package_dir"]))


def row_to_publication(row: sqlite3.Row) -> PublicationRecord:
    return PublicationRecord(
        publication_id=int(row["id"]),
        article_id=int(row["article_id"]),
        post_kind=str(row["post_kind"]),
        status=str(row["status"]),
        idempotency_key=str(row["idempotency_key"]),
        caption_sha256=str(row["caption_sha256"]),
        root_container_id=str(row["root_container_id"]) if row["root_container_id"] else None,
        published_media_id=str(row["published_media_id"]) if row["published_media_id"] else None,
        published_permalink=str(row["published_permalink"]) if row["published_permalink"] else None,
        publish_requested_at_kst=str(row["publish_requested_at_kst"]) if row["publish_requested_at_kst"] else None,
        published_at_kst=str(row["published_at_kst"]) if row["published_at_kst"] else None,
        last_error=str(row["last_error"]) if row["last_error"] else None,
        worker_id=str(row["worker_id"]) if row["worker_id"] else None,
        lease_expires_at_kst=str(row["lease_expires_at_kst"]) if row["lease_expires_at_kst"] else None,
    )


def publication_for(
    connection: sqlite3.Connection, article_id: int, post_kind: str
) -> Optional[PublicationRecord]:
    row = connection.execute(
        "SELECT * FROM instagram_publications WHERE article_id = ? AND post_kind = ?", (article_id, post_kind)
    ).fetchone()
    return row_to_publication(row) if row is not None else None


def create_or_resume_publication(
    connection: sqlite3.Connection,
    article: ArticleRecord,
    post_kind: str,
    caption: str,
    asset_fingerprints: Iterable[str],
) -> PublicationRecord:
    caption_hash = sha256_text(caption)
    idempotency_key = sha256_text(
        "|".join([article.canonical_url, post_kind, caption_hash] + list(asset_fingerprints))
    )
    connection.execute("BEGIN IMMEDIATE")
    try:
        existing = publication_for(connection, article.article_id, post_kind)
        if existing is not None:
            if existing.status == "published":
                raise PublishError(
                    "{} is already published for this article (Instagram media ID: {}). "
                    "The uploader refuses to create a duplicate post.".format(
                        post_kind, existing.published_media_id or "unknown"
                    )
                )
            if existing.status == "error":
                raise PublishError(
                    "This {} draft has a failed container state. Run `status`, correct the media problem, "
                    "then use `reset --kind {}` to create new containers; failed containers are not reused.".format(
                        post_kind, post_kind
                    )
                )
            if existing.idempotency_key != idempotency_key:
                raise PublishError(
                    "A different {} draft already has publishing state ({}) for this article. "
                    "Do not overwrite it automatically; inspect publish/instagram/publish.json first.".format(
                        post_kind, existing.status
                    )
                )
            connection.commit()
            return existing

        timestamp = now_kst()
        cursor = connection.execute(
            """
            INSERT INTO instagram_publications(
              article_id, post_kind, status, idempotency_key, caption_sha256,
              created_at_kst, updated_at_kst
            ) VALUES (?, ?, 'prepared', ?, ?, ?, ?)
            """,
            (article.article_id, post_kind, idempotency_key, caption_hash, timestamp, timestamp),
        )
        publication_id = int(cursor.lastrowid)
        connection.commit()
        created = publication_for(connection, article.article_id, post_kind)
        if created is None or created.publication_id != publication_id:
            raise PublishError("Could not save Instagram publication state")
        return created
    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise


def parse_timestamp(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=KST)
    return parsed


def worker_lease_seconds(poll_interval: int) -> int:
    # Status callbacks renew this lease. It must cover normal network latency,
    # but not be so long that a crashed process blocks recovery indefinitely.
    return max(300, min(3600, int(poll_interval) * 3))


def claim_publication(
    connection: sqlite3.Connection, publication_id: int, worker_id: str, lease_seconds: int
) -> None:
    """Atomically give one publisher process the right to call Meta APIs."""
    if lease_seconds < 60:
        raise PublishError("Publication lease must be at least 60 seconds")
    connection.execute("BEGIN IMMEDIATE")
    try:
        row = connection.execute("SELECT * FROM instagram_publications WHERE id = ?", (publication_id,)).fetchone()
        if row is None:
            raise PublishError("Publication state disappeared before it could be claimed")
        if str(row["status"]) == "published":
            raise PublishError("This publication is already published and cannot be claimed again")
        current_owner = str(row["worker_id"]) if row["worker_id"] else None
        lease_until = parse_timestamp(str(row["lease_expires_at_kst"]) if row["lease_expires_at_kst"] else None)
        now = datetime.now(tz=KST)
        if current_owner and current_owner != worker_id and lease_until is not None and lease_until > now:
            raise PublishError(
                "Another publishing worker is active for this {} until {}. "
                "It may be waiting for Meta to process a container; do not start a second upload.".format(
                    row["post_kind"], row["lease_expires_at_kst"]
                )
            )
        expires_at = (now + timedelta(seconds=lease_seconds)).isoformat(timespec="seconds")
        connection.execute(
            """
            UPDATE instagram_publications
            SET worker_id = ?, lease_expires_at_kst = ?, updated_at_kst = ?
            WHERE id = ?
            """,
            (worker_id, expires_at, now.isoformat(timespec="seconds"), publication_id),
        )
        connection.commit()
    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise


def renew_publication_claim(
    connection: sqlite3.Connection, publication_id: int, worker_id: str, lease_seconds: int
) -> None:
    """Keep ownership alive immediately before Meta calls and while polling."""
    connection.execute("BEGIN IMMEDIATE")
    try:
        row = connection.execute("SELECT status, worker_id FROM instagram_publications WHERE id = ?", (publication_id,)).fetchone()
        if row is None:
            raise PublishError("Publication state disappeared while publishing")
        if str(row["status"]) == "published":
            raise PublishError("Publication was marked published by another process; refusing another API call")
        if str(row["worker_id"] or "") != worker_id:
            raise PublishError("This publishing worker no longer owns the publication lock")
        expires_at = (datetime.now(tz=KST) + timedelta(seconds=lease_seconds)).isoformat(timespec="seconds")
        connection.execute(
            "UPDATE instagram_publications SET lease_expires_at_kst = ?, updated_at_kst = ? WHERE id = ?",
            (expires_at, now_kst(), publication_id),
        )
        connection.commit()
    except Exception:
        if connection.in_transaction:
            connection.rollback()
        raise


def clear_publication_claim(connection: sqlite3.Connection, publication_id: int, worker_id: Optional[str] = None) -> None:
    if worker_id:
        connection.execute(
            "UPDATE instagram_publications SET worker_id = NULL, lease_expires_at_kst = NULL WHERE id = ? AND worker_id = ?",
            (publication_id, worker_id),
        )
    else:
        connection.execute(
            "UPDATE instagram_publications SET worker_id = NULL, lease_expires_at_kst = NULL WHERE id = ?",
            (publication_id,),
        )
    connection.commit()


def update_publication(
    connection: sqlite3.Connection,
    publication_id: int,
    *,
    status: Optional[str] = None,
    root_container_id: Optional[str] = None,
    published_media_id: Optional[str] = None,
    published_permalink: Optional[str] = None,
    publish_requested: bool = False,
    published: bool = False,
    last_error: Optional[str] = None,
) -> None:
    current = connection.execute("SELECT status FROM instagram_publications WHERE id = ?", (publication_id,)).fetchone()
    if current is None:
        raise PublishError("Publication state does not exist")
    current_status = str(current["status"])
    if current_status == "published" and status not in {None, "published"}:
        raise PublishError("Refusing to downgrade an already published Instagram publication")
    changes: List[str] = ["updated_at_kst = ?"]
    values: List[Any] = [now_kst()]
    if status is not None:
        changes.append("status = ?")
        values.append(status)
    if root_container_id is not None:
        changes.append("root_container_id = ?")
        values.append(root_container_id)
    if published_media_id is not None:
        changes.append("published_media_id = ?")
        values.append(published_media_id)
    if published_permalink is not None:
        changes.append("published_permalink = ?")
        values.append(published_permalink)
    if publish_requested:
        changes.append("publish_requested_at_kst = ?")
        values.append(now_kst())
    if published:
        changes.append("published_at_kst = ?")
        values.append(now_kst())
    if last_error is not None:
        changes.append("last_error = ?")
        values.append(last_error[:2000])
    values.append(publication_id)
    connection.execute(
        "UPDATE instagram_publications SET {} WHERE id = ?".format(", ".join(changes)), values
    )
    connection.commit()


def store_assets(
    connection: sqlite3.Connection, publication_id: int, cards: List[Dict[str, Any]]
) -> None:
    for card in cards:
        ordinal = int(card["ordinal"])
        connection.execute(
            """
            INSERT INTO instagram_assets(
              publication_id, ordinal, local_path, sha256, public_url, created_at_kst, updated_at_kst
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(publication_id, ordinal) DO UPDATE SET
              local_path = excluded.local_path,
              sha256 = excluded.sha256,
              public_url = excluded.public_url,
              updated_at_kst = excluded.updated_at_kst
            """,
            (
                publication_id,
                ordinal,
                card.get("local_path"),
                card.get("sha256"),
                card["public_url"],
                now_kst(),
                now_kst(),
            ),
        )
    connection.commit()


def stored_assets(connection: sqlite3.Connection, publication_id: int) -> List[sqlite3.Row]:
    return connection.execute(
        "SELECT * FROM instagram_assets WHERE publication_id = ? ORDER BY ordinal ASC", (publication_id,)
    ).fetchall()


def update_asset_container(
    connection: sqlite3.Connection,
    publication_id: int,
    ordinal: int,
    container_id: Optional[str] = None,
    status: Optional[str] = None,
) -> None:
    changes = ["updated_at_kst = ?"]
    values: List[Any] = [now_kst()]
    if container_id is not None:
        changes.append("child_container_id = ?")
        values.append(container_id)
    if status is not None:
        changes.append("container_status = ?")
        values.append(status)
    values.extend([publication_id, ordinal])
    connection.execute(
        "UPDATE instagram_assets SET {} WHERE publication_id = ? AND ordinal = ?".format(", ".join(changes)), values
    )
    connection.commit()


def instagram_caption(article_dir: Path) -> str:
    content = production_content(article_dir)
    social = content.get("social")
    if not isinstance(social, dict) or not isinstance(social.get("instagram"), dict):
        raise PublishError("production/content.json is missing social.instagram")
    instagram = social["instagram"]
    caption = require_nonempty(instagram.get("caption"), "Instagram caption")
    hashtags_raw = instagram.get("hashtags", [])
    if not isinstance(hashtags_raw, list):
        raise PublishError("Instagram hashtags must be a list")
    hashtags = [require_nonempty(tag, "Instagram hashtag") for tag in hashtags_raw]
    if any(not tag.startswith("#") for tag in hashtags):
        raise PublishError("Every Instagram hashtag must start with #")
    if len(hashtags) > 30:
        raise PublishError("Instagram allows at most 30 hashtags")
    full_caption = caption + ("\n\n" + " ".join(hashtags) if hashtags else "")
    if len(full_caption) > 2200:
        raise PublishError("Instagram caption exceeds 2,200 characters")
    mentions = re.findall(r"(?<![\w.])@[A-Za-z0-9._]+", full_caption)
    if len(mentions) > 20:
        raise PublishError("Instagram allows at most 20 @mentions")
    return full_caption


def load_assets(article_dir: Path) -> Dict[str, Any]:
    payload = load_json(assets_path(article_dir))
    if int(payload.get("version", 0)) < 2:
        raise PublishError("assets.json is from an older preparation format. Run prepare again before publishing.")
    manifest_article = payload.get("article")
    source = source_article(article_dir)
    if not isinstance(manifest_article, dict) or manifest_article.get("canonical_url") != source.get("canonical_url"):
        raise PublishError("assets.json does not belong to this source/article.json package. Run prepare again.")
    cards = payload.get("cards")
    if not isinstance(cards, list) or len(cards) != CARD_COUNT:
        raise PublishError("assets.json must contain exactly five prepared carousel cards")
    for index, card in enumerate(cards, start=1):
        if not isinstance(card, dict) or int(card.get("ordinal", 0)) != index:
            raise PublishError("assets.json card order is invalid")
        card["public_url"] = require_https_url(card.get("public_url"), "Card {:02d} public_url".format(index))
        if card.get("mime_type") != "image/jpeg":
            raise PublishError("Card {:02d} must be JPEG".format(index))
        if (int(card.get("width", 0)), int(card.get("height", 0))) != (1080, 1350):
            raise PublishError("Card {:02d} must be 1080×1350".format(index))
        require_nonempty(card.get("sha256"), "Card {:02d} sha256".format(index))
        require_nonempty(card.get("source_sha256"), "Card {:02d} source_sha256".format(index))
        require_nonempty(card.get("local_path"), "Card {:02d} local_path".format(index))
    return payload


def package_relative_path(article_dir: Path, stored_path: Any, label: str) -> Path:
    raw_path = require_nonempty(stored_path, label)
    candidate = (article_dir / raw_path).resolve()
    try:
        candidate.relative_to(article_dir.resolve())
    except ValueError as error:
        raise PublishError("{} must stay inside the article package".format(label)) from error
    return candidate


def require_content_ready(article_dir: Path) -> Dict[str, Any]:
    content = production_content(article_dir)
    if content.get("status") != "content_ready":
        raise PublishError("production/content.json must have status content_ready before approval or publishing")
    source = source_article(article_dir)
    content_source = content.get("source")
    if not isinstance(content_source, dict) or content_source.get("canonical_url") != source.get("canonical_url"):
        raise PublishError("production/content.json does not belong to this source/article.json package")
    return content


def validate_current_local_assets(article_dir: Path, assets: Dict[str, Any], post_kind: str) -> None:
    """Reject stale prepared files before a human approves or a worker publishes."""
    rendered_cards = find_rendered_cards(article_dir)
    cards = assets["cards"]
    for index, (rendered_path, card) in enumerate(zip(rendered_cards, cards), start=1):
        expected_source_path = str(rendered_path.relative_to(article_dir))
        if card.get("source_path") != expected_source_path:
            raise PublishError("Card {:02d} source path changed. Run prepare again.".format(index))
        if sha256_file(rendered_path) != card.get("source_sha256"):
            raise PublishError("Card {:02d} renderer output changed. Run prepare and approve again.".format(index))
        prepared_path = package_relative_path(article_dir, card.get("local_path"), "Card {:02d} local_path".format(index))
        validate_card_image(prepared_path)
        if sha256_file(prepared_path) != card.get("sha256"):
            raise PublishError("Card {:02d} prepared JPEG changed. Run prepare and approve again.".format(index))

    if post_kind != "reel":
        return
    reel = assets.get("reel")
    if not isinstance(reel, dict):
        raise PublishError("assets.json has no prepared reel")
    if not reel.get("local_path") or not reel.get("sha256"):
        raise PublishError(
            "Reel approval requires a local generated MP4/MOV with a SHA-256 hash. "
            "Run prepare with --reel-source rather than only --reel-url."
        )
    reel_path = package_relative_path(article_dir, reel.get("local_path"), "Reel local_path")
    validate_reel_file(reel_path)
    if sha256_file(reel_path) != reel.get("sha256"):
        raise PublishError("Prepared reel changed. Run prepare and approve again.")
    source_path_value = reel.get("source_path")
    if source_path_value and reel.get("source_sha256"):
        source_path = Path(str(source_path_value))
        if not source_path.is_absolute():
            source_path = article_dir / source_path
        if not source_path.is_file() or sha256_file(source_path) != reel.get("source_sha256"):
            raise PublishError("Original reel source changed or is missing. Run prepare and approve again.")


def post_settings_from_args(args: argparse.Namespace, post_kind: str) -> Dict[str, Any]:
    settings: Dict[str, Any] = {"is_ai_generated": not bool(getattr(args, "not_ai_generated", False))}
    if post_kind == "reel":
        settings["share_to_feed"] = bool(getattr(args, "share_to_feed", True))
    return settings


def approval_fingerprint(
    post_kind: str, caption: str, assets: Dict[str, Any], settings: Dict[str, Any]
) -> str:
    if post_kind == "carousel":
        media = [
            {
                "ordinal": card["ordinal"],
                "sha256": card["sha256"],
                "source_sha256": card["source_sha256"],
                "public_url": card["public_url"],
                "mime_type": card["mime_type"],
            }
            for card in assets["cards"]
        ]
    elif post_kind == "reel":
        reel = assets.get("reel")
        if not isinstance(reel, dict):
            raise PublishError("assets.json has no prepared reel")
        media = {
            "sha256": reel.get("sha256"),
            "source_sha256": reel.get("source_sha256"),
            "public_url": reel.get("public_url"),
            "mime_type": reel.get("mime_type"),
        }
    else:
        raise PublishError("Unsupported Instagram post kind: {}".format(post_kind))
    stable_payload = {
        "version": 1,
        "post_kind": post_kind,
        "caption_sha256": sha256_text(caption),
        "media": media,
        "settings": settings,
    }
    return sha256_text(json.dumps(stable_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def approval_path(article_dir: Path) -> Path:
    return publication_dir(article_dir) / "approval.json"


def load_approval(article_dir: Path) -> Dict[str, Any]:
    path = approval_path(article_dir)
    if not path.exists():
        return {"version": 1, "approvals": {}}
    payload = load_json(path)
    if not isinstance(payload.get("approvals"), dict):
        raise PublishError("approval.json approvals must be an object")
    return payload


def require_valid_approval(
    article_dir: Path,
    post_kind: str,
    caption: str,
    assets: Dict[str, Any],
    settings: Dict[str, Any],
) -> Dict[str, Any]:
    source = source_article(article_dir)
    approval_document = load_approval(article_dir)
    article = approval_document.get("article")
    if not isinstance(article, dict) or article.get("canonical_url") != source.get("canonical_url"):
        raise PublishError("No valid approval exists for this article. Run the approve command after review.")
    approval = approval_document["approvals"].get(post_kind)
    if not isinstance(approval, dict) or approval.get("status") != "approved":
        raise PublishError("{} has not been durably approved. Run the approve command first.".format(post_kind))
    current_fingerprint = approval_fingerprint(post_kind, caption, assets, settings)
    if approval.get("fingerprint") != current_fingerprint:
        raise PublishError(
            "Caption, media bytes, media URL, or publishing setting changed after approval. "
            "Run prepare if needed, review the package, then approve it again."
        )
    return approval


class HTTPSOnlyRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Optional[Request]:
        if urlparse(newurl).scheme.lower() != "https":
            raise PublishError("Public media redirect must remain HTTPS: {}".format(newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def verify_public_media(
    public_url: str,
    expected_mime_type: str,
    expected_sha256: Optional[str],
    max_bytes: int,
    label: str,
    timeout_seconds: int,
) -> Dict[str, Any]:
    """GET a deployed asset, require its type, and bind it to local bytes."""
    url = require_https_url(public_url, label + " public_url")
    opener = build_opener(HTTPSOnlyRedirectHandler())
    request = Request(url, headers={"User-Agent": "skift-instagram-publisher/1.0"}, method="GET")
    try:
        with opener.open(request, timeout=timeout_seconds) as response:
            final_url = require_https_url(response.geturl(), label + " final public_url")
            response_code = getattr(response, "status", response.getcode())
            if response_code != 200:
                raise PublishError("{} public URL returned HTTP {}".format(label, response_code))
            content_type = str(response.headers.get("Content-Type", "")).split(";", 1)[0].strip().lower()
            if content_type != expected_mime_type.lower():
                raise PublishError(
                    "{} public URL must serve {}, but served {}".format(
                        label, expected_mime_type, content_type or "no Content-Type"
                    )
                )
            content_length = response.headers.get("Content-Length")
            if content_length:
                try:
                    if int(content_length) > max_bytes:
                        raise PublishError("{} public file exceeds the allowed size".format(label))
                except ValueError:
                    pass
            digest = hashlib.sha256()
            total_bytes = 0
            while True:
                block = response.read(1024 * 1024)
                if not block:
                    break
                total_bytes += len(block)
                if total_bytes > max_bytes:
                    raise PublishError("{} public file exceeds the allowed size".format(label))
                digest.update(block)
    except HTTPError as error:
        raise PublishError("{} public URL returned HTTP {}".format(label, error.code)) from error
    except URLError as error:
        raise PublishError("Could not retrieve {} public URL: {}".format(label, error.reason)) from error
    if total_bytes == 0:
        raise PublishError("{} public URL returned an empty file".format(label))
    received_sha256 = digest.hexdigest()
    if expected_sha256 and received_sha256 != expected_sha256:
        raise PublishError(
            "{} CDN bytes do not match assets.json. Deploy the current publish/instagram files, then retry.".format(label)
        )
    return {"final_url": final_url, "content_type": content_type, "size_bytes": total_bytes, "sha256": received_sha256}


def verify_public_media_set(
    assets: Dict[str, Any], post_kind: str, timeout_seconds: int
) -> List[Dict[str, Any]]:
    if timeout_seconds <= 0:
        raise PublishError("--public-media-timeout must be greater than zero")
    if post_kind == "carousel":
        return [
            verify_public_media(
                card["public_url"],
                card["mime_type"],
                card["sha256"],
                MAX_IMAGE_BYTES,
                "Card {:02d}".format(int(card["ordinal"])),
                timeout_seconds,
            )
            for card in assets["cards"]
        ]
    reel = assets.get("reel")
    if not isinstance(reel, dict) or not reel.get("sha256"):
        raise PublishError("Reel must have a local SHA-256 before public-media verification")
    return [
        verify_public_media(
            require_https_url(reel.get("public_url"), "Reel public URL"),
            require_nonempty(reel.get("mime_type"), "Reel mime_type"),
            str(reel["sha256"]),
            MAX_REEL_BYTES,
            "Reel",
            timeout_seconds,
        )
    ]


def approve_publication(args: argparse.Namespace) -> Dict[str, Any]:
    article_dir = args.article_dir.resolve()
    post_kind = args.kind
    if not args.confirm_approval:
        raise PublishError(
            "Approval is durable and enables a later automated post. Re-run with --confirm-approval after reviewing the Korean copy and media."
        )
    require_content_ready(article_dir)
    assets = load_assets(article_dir)
    validate_current_local_assets(article_dir, assets, post_kind)
    caption = instagram_caption(article_dir)
    settings = post_settings_from_args(args, post_kind)
    public_checks = verify_public_media_set(assets, post_kind, args.public_media_timeout)
    connection = open_database()
    try:
        article = resolve_article_record(connection, article_dir)
    finally:
        connection.close()
    document = load_approval(article_dir)
    document["version"] = 1
    document["article"] = {"canonical_url": article.canonical_url, "package_dir": article.package_dir}
    approvals = document.setdefault("approvals", {})
    approvals[post_kind] = {
        "status": "approved",
        "approved_at_kst": now_kst(),
        "caption_sha256": sha256_text(caption),
        "fingerprint": approval_fingerprint(post_kind, caption, assets, settings),
        "settings": settings,
        "public_media_checks": public_checks,
    }
    atomic_write(approval_path(article_dir), json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    return {"post_kind": post_kind, "status": "approved", "approval_path": str(approval_path(article_dir))}


class GraphClient:
    def __init__(self, access_token: str, ig_user_id: str, api_version: str, graph_host: str) -> None:
        self.access_token = require_nonempty(access_token, "META_IG_ACCESS_TOKEN")
        self.ig_user_id = require_nonempty(ig_user_id, "META_IG_USER_ID")
        self.api_version = require_nonempty(api_version, "API version")
        self.graph_host = require_https_url(graph_host, "Graph host").rstrip("/")

    def request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        url = "{}/{}/{}".format(self.graph_host, self.api_version, path.lstrip("/"))
        normalized = {
            key: str(value).lower() if isinstance(value, bool) else str(value)
            for key, value in (params or {}).items()
            if value is not None
        }
        headers = {"Authorization": "Bearer " + self.access_token}
        body: Optional[bytes] = None
        if method.upper() == "GET":
            if normalized:
                url += "?" + urlencode(normalized)
        else:
            body = urlencode(normalized).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        request = Request(url, data=body, headers=headers, method=method.upper())
        try:
            with urlopen(request, timeout=60) as response:
                raw = response.read().decode("utf-8")
        except HTTPError as error:
            raw = error.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw)
                message = payload.get("error", {}).get("message", raw)
                code = payload.get("error", {}).get("code")
                subcode = payload.get("error", {}).get("error_subcode")
                if code == 190:
                    message = (
                        "Instagram access token is invalid or expired. Refresh the long-lived token in your "
                        "secret manager, then retry. Meta detail: {}".format(message)
                    )
                raise MetaApiError(
                    "Meta API {} {} failed (HTTP {}, code {}, subcode {}): {}".format(
                        method.upper(), path, error.code, code, subcode, message
                    )
                ) from error
            except json.JSONDecodeError:
                raise MetaApiError(
                    "Meta API {} {} failed (HTTP {}): {}".format(method.upper(), path, error.code, raw[:500])
                ) from error
        except URLError as error:
            raise MetaApiError("Could not reach Meta Graph API: {}".format(error.reason)) from error
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as error:
            raise MetaApiError("Meta API returned invalid JSON for {} {}".format(method.upper(), path)) from error
        if not isinstance(parsed, dict):
            raise MetaApiError("Meta API returned an unexpected response for {} {}".format(method.upper(), path))
        return parsed

    def create_container(self, params: Dict[str, Any]) -> str:
        payload = self.request("POST", "{}/media".format(self.ig_user_id), params)
        return require_nonempty(payload.get("id"), "Meta media container id")

    def container_status(self, container_id: str) -> str:
        payload = self.request("GET", container_id, {"fields": "status_code"})
        return require_nonempty(payload.get("status_code"), "Meta container status_code").upper()

    def publish_container(self, container_id: str) -> str:
        payload = self.request("POST", "{}/media_publish".format(self.ig_user_id), {"creation_id": container_id})
        return require_nonempty(payload.get("id"), "Published Instagram media id")

    def media_permalink(self, media_id: str) -> Optional[str]:
        payload = self.request("GET", media_id, {"fields": "permalink"})
        permalink = str(payload.get("permalink") or "").strip()
        return require_https_url(permalink, "Instagram permalink") if permalink else None

    def content_publishing_limit(self) -> Dict[str, int]:
        payload = self.request("GET", "{}/content_publishing_limit".format(self.ig_user_id), {"fields": "quota_usage,config"})
        rows = payload.get("data")
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            raise MetaApiError("Meta returned no content publishing quota data")
        row = rows[0]
        config = row.get("config")
        if not isinstance(config, dict):
            raise MetaApiError("Meta content publishing quota response has no config")
        try:
            usage = int(row.get("quota_usage"))
            total = int(config.get("quota_total"))
            duration = int(config.get("quota_duration"))
        except (TypeError, ValueError) as error:
            raise MetaApiError("Meta content publishing quota response is invalid") from error
        return {"quota_usage": usage, "quota_total": total, "quota_duration": duration}

    def refresh_access_token(self) -> Dict[str, Any]:
        """Refresh an Instagram Login long-lived token without persisting it."""
        url = self.graph_host + "/refresh_access_token?" + urlencode(
            {"grant_type": "ig_refresh_token", "access_token": self.access_token}
        )
        request = Request(url, headers={"Authorization": "Bearer " + self.access_token}, method="GET")
        try:
            with urlopen(request, timeout=60) as response:
                raw = response.read().decode("utf-8")
        except HTTPError as error:
            raw = error.read().decode("utf-8", errors="replace")
            raise MetaApiError("Meta token refresh failed (HTTP {}): {}".format(error.code, raw[:500])) from error
        except URLError as error:
            raise MetaApiError("Could not reach Meta token refresh endpoint: {}".format(error.reason)) from error
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as error:
            raise MetaApiError("Meta token refresh returned invalid JSON") from error
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise MetaApiError("Meta token refresh did not return an access token")
        return payload


def wait_for_finished(
    client: GraphClient,
    container_id: str,
    poll_interval: int,
    poll_timeout: int,
    on_status: Optional[Any] = None,
) -> str:
    if poll_interval < 60:
        raise PublishError("--poll-interval must be at least 60 seconds (Meta recommends no more than one status check/minute)")
    if poll_timeout < poll_interval:
        raise PublishError("--poll-timeout must be at least --poll-interval")
    deadline = time.monotonic() + poll_timeout
    last_status = ""
    while True:
        last_status = client.container_status(container_id)
        if on_status is not None:
            on_status(last_status)
        if last_status in {"FINISHED", "PUBLISHED"}:
            return last_status
        if last_status in {"ERROR", "EXPIRED"}:
            raise PublishError("Meta container {} reached terminal status {}".format(container_id, last_status))
        if time.monotonic() >= deadline:
            raise PublishError(
                "Meta container {} did not finish within {} seconds (last status: {})".format(
                    container_id, poll_timeout, last_status or "unknown"
                )
            )
        time.sleep(poll_interval)


def require_available_publishing_quota(client: GraphClient) -> Dict[str, int]:
    quota = client.content_publishing_limit()
    if quota["quota_total"] <= 0:
        raise PublishError("Meta reported an invalid content publishing quota")
    if quota["quota_usage"] >= quota["quota_total"]:
        raise PublishError(
            "Instagram content publishing quota is exhausted: {}/{} in the current {}-second window. "
            "Wait for the window to reset before creating a container.".format(
                quota["quota_usage"], quota["quota_total"], quota["quota_duration"]
            )
        )
    return quota


def mirror_package_state(
    article_dir: Path, connection: sqlite3.Connection, article: ArticleRecord, post_kind: str
) -> None:
    publication = publication_for(connection, article.article_id, post_kind)
    if publication is None:
        return
    assets = [dict(row) for row in stored_assets(connection, publication.publication_id)]
    payload = {
        "updated_at_kst": now_kst(),
        "article": {"canonical_url": article.canonical_url, "package_dir": article.package_dir},
        "publication": {
            "post_kind": publication.post_kind,
            "status": publication.status,
            "root_container_id": publication.root_container_id,
            "published_media_id": publication.published_media_id,
            "published_permalink": publication.published_permalink,
            "publish_requested_at_kst": publication.publish_requested_at_kst,
            "published_at_kst": publication.published_at_kst,
            "last_error": publication.last_error,
            "worker_id": publication.worker_id,
            "lease_expires_at_kst": publication.lease_expires_at_kst,
        },
        "assets": assets,
    }
    atomic_write(package_state_path(article_dir), json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def mirror_package_state_safely(
    article_dir: Path, connection: sqlite3.Connection, article: ArticleRecord, post_kind: str
) -> None:
    """The SQLite record is authoritative; a mirror write must not alter post state."""
    try:
        mirror_package_state(article_dir, connection, article, post_kind)
    except OSError:
        # A filesystem issue after Meta accepted media_publish must not cause the
        # outer error handler to downgrade the authoritative published state.
        pass


def mark_error_and_mirror(
    connection: sqlite3.Connection,
    article_dir: Path,
    article: ArticleRecord,
    publication: PublicationRecord,
    error: Exception,
    worker_id: Optional[str] = None,
) -> None:
    # A network failure after media_publish may mean Meta accepted the request but
    # the response was lost. Never turn that state back into a normal retry, or a
    # retry could create a second public post.
    current = publication_for(connection, publication.article_id, publication.post_kind)
    if current is None:
        return
    if current.status == "published":
        mirror_package_state_safely(article_dir, connection, article, current.post_kind)
        return
    if worker_id and current.worker_id != worker_id:
        # A lease may have expired and a newer worker can now be recovering the
        # same state. Never let an old process overwrite its status.
        return
    next_status = "publish_uncertain" if current.status in {"publish_requested", "publish_uncertain"} else "error"
    update_publication(connection, current.publication_id, status=next_status, last_error=str(error))
    clear_publication_claim(connection, current.publication_id, worker_id)
    mirror_package_state_safely(article_dir, connection, article, current.post_kind)


def require_publish_confirmation(args: argparse.Namespace) -> None:
    if args.dry_run:
        return
    if not args.confirm_publish:
        raise PublishError(
            "This command can create a public Instagram post. Re-run with --confirm-publish after reviewing assets.json and content.json."
        )


def make_client(args: argparse.Namespace) -> GraphClient:
    token = os.environ.get(args.access_token_env, "")
    user_id = args.ig_user_id or os.environ.get("META_IG_USER_ID", "")
    if not token:
        raise PublishError("Environment variable {} is required; never put the token in a package file.".format(args.access_token_env))
    if not user_id:
        raise PublishError("Set META_IG_USER_ID or pass --ig-user-id")
    return GraphClient(token, user_id, args.api_version, args.graph_host)


def finalize_published(
    connection: sqlite3.Connection,
    article_dir: Path,
    article: ArticleRecord,
    publication: PublicationRecord,
    client: GraphClient,
    worker_id: str,
    published_media_id: Optional[str],
) -> PublicationRecord:
    """Persist success before optional permalink lookup; never make a post retryable."""
    update_publication(
        connection,
        publication.publication_id,
        status="published",
        published_media_id=published_media_id,
        published=True,
    )
    clear_publication_claim(connection, publication.publication_id, worker_id)
    if published_media_id:
        try:
            permalink = client.media_permalink(published_media_id)
            if permalink:
                update_publication(connection, publication.publication_id, published_permalink=permalink)
        except MetaApiError as error:
            # The post is already live. Keep this as an informational state note,
            # not an error that could lead to a second media_publish request.
            update_publication(
                connection,
                publication.publication_id,
                last_error="Published successfully; permalink lookup pending: {}".format(error),
            )
    mirror_package_state_safely(article_dir, connection, article, publication.post_kind)
    return publication_for(connection, article.article_id, publication.post_kind) or publication


def wait_with_claim(
    client: GraphClient,
    connection: sqlite3.Connection,
    publication: PublicationRecord,
    worker_id: str,
    args: argparse.Namespace,
    container_id: str,
    on_status: Optional[Any] = None,
) -> str:
    lease_seconds = worker_lease_seconds(args.poll_interval)

    def callback(status: str) -> None:
        renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
        if on_status is not None:
            on_status(status)

    renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
    return wait_for_finished(client, container_id, args.poll_interval, args.poll_timeout, callback)


def resume_or_create_carousel(
    args: argparse.Namespace,
    article_dir: Path,
    article: ArticleRecord,
    publication: PublicationRecord,
    caption: str,
    settings: Dict[str, Any],
    client: GraphClient,
    worker_id: str,
) -> PublicationRecord:
    connection = open_database()
    try:
        refreshed = publication_for(connection, article.article_id, "carousel")
        if refreshed is None:
            raise PublishError("Missing carousel publication state")
        publication = refreshed
        lease_seconds = worker_lease_seconds(args.poll_interval)
        renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
        if publication.root_container_id:
            status = wait_with_claim(
                client, connection, publication, worker_id, args, publication.root_container_id
            )
            if status == "PUBLISHED":
                return finalize_published(
                    connection, article_dir, article, publication, client, worker_id, publication.published_media_id
                )
            if publication.status in {"publish_requested", "publish_uncertain"}:
                raise PublishError(
                    "The previous media_publish result is uncertain. The container is not yet reported as "
                    "PUBLISHED, so the uploader will not send a second publish request automatically. "
                    "Check Instagram and the container status before resolving this publication manually."
                )
        else:
            stored = stored_assets(connection, publication.publication_id)
            if len(stored) != CARD_COUNT:
                raise PublishError("Carousel state must contain exactly five persisted card assets")
            child_ids: List[str] = []
            for asset in stored:
                ordinal = int(asset["ordinal"])
                child_id = str(asset["child_container_id"]) if asset["child_container_id"] else ""
                if not child_id:
                    renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
                    child_id = client.create_container(
                        {"image_url": asset["public_url"], "is_carousel_item": True}
                    )
                    update_asset_container(connection, publication.publication_id, ordinal, container_id=child_id, status="created")
                    mirror_package_state_safely(article_dir, connection, article, "carousel")
                wait_with_claim(
                    client,
                    connection,
                    publication,
                    worker_id,
                    args,
                    child_id,
                    lambda value, current_ordinal=ordinal: update_asset_container(
                        connection, publication.publication_id, current_ordinal, status=value
                    ),
                )
                child_ids.append(child_id)
            renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
            root_id = client.create_container(
                {
                    "media_type": "CAROUSEL",
                    "children": ",".join(child_ids),
                    "caption": caption,
                    "is_ai_generated": settings["is_ai_generated"],
                }
            )
            update_publication(
                connection,
                publication.publication_id,
                status="container_created",
                root_container_id=root_id,
            )
            mirror_package_state_safely(article_dir, connection, article, "carousel")
            publication = publication_for(connection, article.article_id, "carousel") or publication
            wait_with_claim(client, connection, publication, worker_id, args, root_id)

        publication = publication_for(connection, article.article_id, "carousel") or publication
        if not publication.root_container_id:
            raise PublishError("Carousel has no root container ID")
        renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
        update_publication(connection, publication.publication_id, status="publish_requested", publish_requested=True)
        mirror_package_state_safely(article_dir, connection, article, "carousel")
        renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
        published_id = client.publish_container(publication.root_container_id)
        return finalize_published(connection, article_dir, article, publication, client, worker_id, published_id)
    finally:
        connection.close()


def resume_or_create_reel(
    args: argparse.Namespace,
    article_dir: Path,
    article: ArticleRecord,
    publication: PublicationRecord,
    reel_url: str,
    caption: str,
    settings: Dict[str, Any],
    client: GraphClient,
    worker_id: str,
) -> PublicationRecord:
    connection = open_database()
    try:
        refreshed = publication_for(connection, article.article_id, "reel")
        if refreshed is None:
            raise PublishError("Missing reel publication state")
        publication = refreshed
        lease_seconds = worker_lease_seconds(args.poll_interval)
        renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
        if publication.root_container_id:
            status = wait_with_claim(
                client, connection, publication, worker_id, args, publication.root_container_id
            )
            if status == "PUBLISHED":
                return finalize_published(
                    connection, article_dir, article, publication, client, worker_id, publication.published_media_id
                )
            if publication.status in {"publish_requested", "publish_uncertain"}:
                raise PublishError(
                    "The previous media_publish result is uncertain. The container is not yet reported as "
                    "PUBLISHED, so the uploader will not send a second publish request automatically. "
                    "Check Instagram and the container status before resolving this publication manually."
                )
        else:
            renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
            root_id = client.create_container(
                {
                    "media_type": "REELS",
                    "video_url": reel_url,
                    "caption": caption,
                    "is_ai_generated": settings["is_ai_generated"],
                    "share_to_feed": settings["share_to_feed"],
                }
            )
            update_publication(
                connection,
                publication.publication_id,
                status="container_created",
                root_container_id=root_id,
            )
            mirror_package_state_safely(article_dir, connection, article, "reel")
            publication = publication_for(connection, article.article_id, "reel") or publication
            wait_with_claim(client, connection, publication, worker_id, args, root_id)

        publication = publication_for(connection, article.article_id, "reel") or publication
        if not publication.root_container_id:
            raise PublishError("Reel has no root container ID")
        renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
        update_publication(connection, publication.publication_id, status="publish_requested", publish_requested=True)
        mirror_package_state_safely(article_dir, connection, article, "reel")
        renew_publication_claim(connection, publication.publication_id, worker_id, lease_seconds)
        published_id = client.publish_container(publication.root_container_id)
        return finalize_published(connection, article_dir, article, publication, client, worker_id, published_id)
    finally:
        connection.close()


def validate_publish_inputs(
    args: argparse.Namespace, post_kind: str
) -> Tuple[Path, Dict[str, Any], str, Dict[str, Any]]:
    article_dir = args.article_dir.resolve()
    require_content_ready(article_dir)
    assets = load_assets(article_dir)
    validate_current_local_assets(article_dir, assets, post_kind)
    caption = instagram_caption(article_dir)
    settings = post_settings_from_args(args, post_kind)
    require_valid_approval(article_dir, post_kind, caption, assets, settings)
    return article_dir, assets, caption, settings


def publish_carousel(args: argparse.Namespace) -> Dict[str, Any]:
    article_dir, assets, caption, settings = validate_publish_inputs(args, "carousel")
    cards = assets["cards"]
    if args.dry_run:
        return {
            "dry_run": True,
            "post_kind": "carousel",
            "caption_characters": len(caption),
            "public_urls": [card["public_url"] for card in cards],
            "would_set_ai_generated": settings["is_ai_generated"],
            "approval": "valid",
        }
    require_publish_confirmation(args)
    verify_public_media_set(assets, "carousel", args.public_media_timeout)
    client = make_client(args)
    quota = require_available_publishing_quota(client)
    connection = open_database()
    worker_id = uuid.uuid4().hex
    try:
        article = resolve_article_record(connection, article_dir)
        fingerprint = approval_fingerprint("carousel", caption, assets, settings)
        publication = create_or_resume_publication(connection, article, "carousel", caption, [fingerprint])
        claim_publication(connection, publication.publication_id, worker_id, worker_lease_seconds(args.poll_interval))
        store_assets(connection, publication.publication_id, cards)
        mirror_package_state_safely(article_dir, connection, article, "carousel")
    finally:
        connection.close()
    try:
        completed = resume_or_create_carousel(
            args, article_dir, article, publication, caption, settings, client, worker_id
        )
    except Exception as error:
        state_connection = open_database()
        try:
            current = publication_for(state_connection, article.article_id, "carousel")
            if current is not None:
                mark_error_and_mirror(state_connection, article_dir, article, current, error, worker_id)
        finally:
            state_connection.close()
        raise
    return {
        "post_kind": "carousel",
        "status": completed.status,
        "instagram_media_id": completed.published_media_id,
        "instagram_permalink": completed.published_permalink,
        "root_container_id": completed.root_container_id,
        "quota": quota,
    }


def publish_reel(args: argparse.Namespace) -> Dict[str, Any]:
    article_dir, assets, caption, settings = validate_publish_inputs(args, "reel")
    reel = assets.get("reel")
    if not isinstance(reel, dict):
        raise PublishError("assets.json has no reel. Run prepare with --reel-source PATH first.")
    reel_url = require_https_url(reel.get("public_url"), "Reel public URL")
    requested_reel_url = getattr(args, "reel_url", None)
    if requested_reel_url and require_https_url(requested_reel_url, "--reel-url") != reel_url:
        raise PublishError("--reel-url changes the approved media. Run prepare and approve with the intended URL instead.")
    if args.dry_run:
        return {
            "dry_run": True,
            "post_kind": "reel",
            "caption_characters": len(caption),
            "public_url": reel_url,
            "would_set_ai_generated": settings["is_ai_generated"],
            "share_to_feed": settings["share_to_feed"],
            "approval": "valid",
        }
    require_publish_confirmation(args)
    verify_public_media_set(assets, "reel", args.public_media_timeout)
    client = make_client(args)
    quota = require_available_publishing_quota(client)
    connection = open_database()
    worker_id = uuid.uuid4().hex
    try:
        article = resolve_article_record(connection, article_dir)
        fingerprint = approval_fingerprint("reel", caption, assets, settings)
        publication = create_or_resume_publication(connection, article, "reel", caption, [fingerprint])
        claim_publication(connection, publication.publication_id, worker_id, worker_lease_seconds(args.poll_interval))
        mirror_package_state_safely(article_dir, connection, article, "reel")
    finally:
        connection.close()
    try:
        completed = resume_or_create_reel(
            args, article_dir, article, publication, reel_url, caption, settings, client, worker_id
        )
    except Exception as error:
        state_connection = open_database()
        try:
            current = publication_for(state_connection, article.article_id, "reel")
            if current is not None:
                mark_error_and_mirror(state_connection, article_dir, article, current, error, worker_id)
        finally:
            state_connection.close()
        raise
    return {
        "post_kind": "reel",
        "status": completed.status,
        "instagram_media_id": completed.published_media_id,
        "instagram_permalink": completed.published_permalink,
        "root_container_id": completed.root_container_id,
        "quota": quota,
    }


def local_status(article_dir: Path, post_kind: Optional[str]) -> Dict[str, Any]:
    connection = open_database()
    try:
        article = resolve_article_record(connection, article_dir)
        query = "SELECT * FROM instagram_publications WHERE article_id = ?"
        params: List[Any] = [article.article_id]
        if post_kind:
            query += " AND post_kind = ?"
            params.append(post_kind)
        rows = connection.execute(query + " ORDER BY id", params).fetchall()
        publications = []
        for row in rows:
            record = row_to_publication(row)
            publications.append(
                {
                    "post_kind": record.post_kind,
                    "status": record.status,
                    "root_container_id": record.root_container_id,
                    "published_media_id": record.published_media_id,
                    "published_at_kst": record.published_at_kst,
                    "last_error": record.last_error,
                    "worker_id": record.worker_id,
                    "lease_expires_at_kst": record.lease_expires_at_kst,
                    "assets": [dict(asset) for asset in stored_assets(connection, record.publication_id)],
                }
            )
        return {"article": {"canonical_url": article.canonical_url}, "publications": publications}
    finally:
        connection.close()


def reset_publication(article_dir: Path, post_kind: str, confirm_reset: bool) -> Dict[str, Any]:
    """Discard only a failed, never-published local job so new containers can be made.

    We intentionally refuse any job that has a root container. A container may
    become public asynchronously, so automatic deletion would make a duplicate
    post possible even when the local status says ``error``.
    """
    if not confirm_reset:
        raise PublishError(
            "Reset deletes local container state for a failed draft. Re-run with --confirm-reset after checking Instagram."
        )
    connection = open_database()
    try:
        article = resolve_article_record(connection, article_dir)
        publication = publication_for(connection, article.article_id, post_kind)
        if publication is None:
            raise PublishError("No {} publication state exists for this article".format(post_kind))
        if publication.status == "published":
            raise PublishError("A published post can never be reset for automatic republishing")
        lease_until = parse_timestamp(publication.lease_expires_at_kst)
        if publication.worker_id and lease_until is not None and lease_until > datetime.now(tz=KST):
            raise PublishError(
                "A publishing worker is still active until {}. Do not reset this state while it may be creating containers.".format(
                    publication.lease_expires_at_kst
                )
            )
        if publication.status in {"publish_requested", "publish_uncertain"}:
            raise PublishError(
                "This publication may already have been posted. Check Instagram and Meta container status; "
                "do not reset it automatically."
            )
        if publication.root_container_id:
            raise PublishError(
                "This publication has a root Meta container ({}). Check its final Meta/Instagram status manually; "
                "automatic reset is disabled because it could create a duplicate public post.".format(
                    publication.root_container_id
                )
            )
        connection.execute("DELETE FROM instagram_publications WHERE id = ?", (publication.publication_id,))
        connection.commit()
        payload = {
            "updated_at_kst": now_kst(),
            "article": {"canonical_url": article.canonical_url, "package_dir": article.package_dir},
            "publication": {
                "post_kind": post_kind,
                "status": "reset_after_failed_container",
                "message": "Local failed container state was removed. The next publish creates new containers.",
            },
        }
        atomic_write(package_state_path(article_dir), json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        return {"post_kind": post_kind, "status": "reset_after_failed_container"}
    finally:
        connection.close()


def add_publish_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("article_dir", type=Path, help="Article package directory under runs/skift")
    parser.add_argument(
        "--access-token-env",
        default="META_IG_ACCESS_TOKEN",
        help="Environment-variable name containing the Instagram Login access token.",
    )
    parser.add_argument("--ig-user-id", help="Instagram professional account ID; defaults to META_IG_USER_ID.")
    parser.add_argument("--api-version", default=DEFAULT_API_VERSION)
    parser.add_argument("--graph-host", default=DEFAULT_GRAPH_HOST)
    parser.add_argument("--poll-interval", type=int, default=DEFAULT_POLL_INTERVAL_SECONDS)
    parser.add_argument("--poll-timeout", type=int, default=DEFAULT_POLL_TIMEOUT_SECONDS)
    parser.add_argument(
        "--public-media-timeout",
        type=int,
        default=DEFAULT_PUBLIC_MEDIA_TIMEOUT_SECONDS,
        help="Seconds allowed for each HTTPS media verification download before Meta is called.",
    )
    parser.add_argument(
        "--not-ai-generated",
        action="store_true",
        help="Do not send is_ai_generated=true. Only use this for media that is not AI-generated.",
    )
    parser.add_argument(
        "--confirm-publish",
        action="store_true",
        help="Required for a real public post. Review assets and caption before using it.",
    )
    parser.add_argument("--dry-run", action="store_true", help="Validate the request without contacting Meta or writing publication state.")


def add_reel_settings_arguments(parser: argparse.ArgumentParser) -> None:
    parser.set_defaults(share_to_feed=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--share-to-feed",
        dest="share_to_feed",
        action="store_true",
        help="Also show the approved reel in the Instagram feed (default).",
    )
    group.add_argument(
        "--no-share-to-feed",
        dest="share_to_feed",
        action="store_false",
        help="Publish the approved reel only to the Reels surface.",
    )


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare_parser = subparsers.add_parser("prepare", help="Convert rendered cards to upload-ready JPEG assets")
    prepare_parser.add_argument("article_dir", type=Path)
    prepare_parser.add_argument(
        "--media-base-url",
        help="Public HTTPS URL corresponding to the contents of publish/instagram after your storage deploy.",
    )
    prepare_parser.add_argument(
        "--reel-source",
        type=Path,
        help="Optional local MP4/MOV to copy into publish/instagram/reel/.",
    )
    prepare_parser.add_argument("--reel-url", help="Optional public HTTPS MP4/MOV URL; overrides derived media-base URL.")
    prepare_parser.add_argument("--jpeg-quality", type=int, default=92)
    prepare_parser.add_argument("--dry-run", action="store_true", help="Validate inputs without writing prepared assets.")

    approve_parser = subparsers.add_parser(
        "approve", help="Durably approve the current Korean copy and deployed media for later publication"
    )
    approve_parser.add_argument("article_dir", type=Path)
    approve_parser.add_argument("--kind", required=True, choices=["carousel", "reel"])
    approve_parser.add_argument(
        "--public-media-timeout", type=int, default=DEFAULT_PUBLIC_MEDIA_TIMEOUT_SECONDS
    )
    approve_parser.add_argument(
        "--not-ai-generated",
        action="store_true",
        help="Approve this media without Meta's is_ai_generated=true flag.",
    )
    add_reel_settings_arguments(approve_parser)
    approve_parser.add_argument("--confirm-approval", action="store_true")

    carousel_parser = subparsers.add_parser("publish-carousel", help="Publish the prepared 5-card carousel")
    add_publish_arguments(carousel_parser)

    reel_parser = subparsers.add_parser("publish-reel", help="Publish the prepared reel MP4/MOV")
    add_publish_arguments(reel_parser)
    add_reel_settings_arguments(reel_parser)
    reel_parser.add_argument(
        "--reel-url",
        help="Must match the approved reel URL; use prepare and approve to change the URL.",
    )

    status_parser = subparsers.add_parser("status", help="Show local publication and idempotency state")
    status_parser.add_argument("article_dir", type=Path)
    status_parser.add_argument("--kind", choices=["carousel", "reel"])

    reset_parser = subparsers.add_parser(
        "reset", help="Discard a failed pre-publish job so new containers can be created"
    )
    reset_parser.add_argument("article_dir", type=Path)
    reset_parser.add_argument("--kind", required=True, choices=["carousel", "reel"])
    reset_parser.add_argument("--confirm-reset", action="store_true")

    refresh_parser = subparsers.add_parser(
        "refresh-token", help="Refresh an Instagram Login long-lived token without saving it to package files"
    )
    refresh_parser.add_argument("--access-token-env", default="META_IG_ACCESS_TOKEN")
    refresh_parser.add_argument("--graph-host", default=DEFAULT_GRAPH_HOST)
    refresh_parser.add_argument(
        "--emit-shell",
        action="store_true",
        help="Explicitly print an export command so a secret-manager job can capture the refreshed token.",
    )

    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    if args.command == "prepare":
        result = prepare_assets(
            article_dir=args.article_dir.resolve(),
            media_base_url=args.media_base_url,
            reel_source=args.reel_source,
            reel_url=args.reel_url,
            quality=args.jpeg_quality,
            dry_run=args.dry_run,
        )
    elif args.command == "approve":
        result = approve_publication(args)
    elif args.command == "publish-carousel":
        result = publish_carousel(args)
    elif args.command == "publish-reel":
        result = publish_reel(args)
    elif args.command == "status":
        result = local_status(args.article_dir.resolve(), args.kind)
    elif args.command == "reset":
        result = reset_publication(args.article_dir.resolve(), args.kind, args.confirm_reset)
    elif args.command == "refresh-token":
        if not args.emit_shell:
            raise PublishError(
                "Refreshing rotates a secret. Re-run with --emit-shell only from a secure secret-manager job or local shell."
            )
        token = os.environ.get(args.access_token_env, "")
        refresh_client = GraphClient(token, "token-refresh", DEFAULT_API_VERSION, args.graph_host)
        refreshed = refresh_client.refresh_access_token()
        refreshed_token = require_nonempty(refreshed.get("access_token"), "Refreshed Instagram access token")
        result = {
            "status": "refreshed",
            "expires_in_seconds": refreshed.get("expires_in"),
            "shell_export": "export {}={}".format(
                args.access_token_env, json.dumps(refreshed_token, ensure_ascii=False)
            ),
        }
    else:
        raise PublishError("Unsupported command: {}".format(args.command))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except PublishError as error:
        print("instagram publisher error: {}".format(error), file=sys.stderr)
        raise SystemExit(1)
