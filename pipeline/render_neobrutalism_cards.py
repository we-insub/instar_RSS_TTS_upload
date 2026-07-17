#!/usr/bin/env python3
"""Render filled five-card packages with the fixed neo-brutalist photo template."""

from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import os
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence


KST = timezone(timedelta(hours=9), name="KST")
DEFAULT_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CANVAS_WIDTH = 1080
CANVAS_HEIGHT = 1350


def today_kst_label() -> str:
    return datetime.now(tz=KST).strftime("%Y.%m.%d")


def load_image_data_url(path: Path) -> str:
    mime_type, _ = mimetypes.guess_type(str(path))
    if mime_type not in {"image/jpeg", "image/png", "image/webp"}:
        raise ValueError("Unsupported image type: {}".format(path))
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return "data:{};base64,{}".format(mime_type, encoded)


def required_text(card: Dict[str, object], key: str) -> str:
    value = str(card.get(key, "")).strip()
    if not value or "{{" in value or "}}" in value:
        raise ValueError("Card {} needs a filled '{}' value".format(card.get("id", "?"), key))
    return value


def html_with_breaks(value: str) -> str:
    return "<br>".join(html.escape(part) for part in value.splitlines())


def card_html(
    date_label: str,
    small_title: str,
    main_title: str,
    caption: str,
    image_data_url: str,
    source_footer: str,
) -> str:
    footer_html = ""
    if source_footer:
        footer_html = '<p class="source-footer">{}</p>'.format(html.escape(source_footer))
    return """<!doctype html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<style>
* {{ box-sizing: border-box; }}
html, body {{ width: 1080px; height: 1350px; margin: 0; overflow: hidden; }}
body {{
  display: flex; justify-content: center; align-items: flex-start;
  /* Keep the visible canvas margin at about 20px, including the 10px shadow. */
  padding: 20px 30px 20px 20px;
  background: #f3f4f6; color: #000;
  font-family: "Apple SD Gothic Neo", Arial, Helvetica, sans-serif;
}}
.news-card {{
  width: 100%; height: calc(100% - 10px); padding: 16px; background: #fff;
  border: 4px solid #000; border-radius: 24px; box-shadow: 10px 10px 0 #000;
}}
.image-area {{
  position: relative; width: 100%; aspect-ratio: 1 / 1; margin-bottom: 10px;
  overflow: hidden; background: #e5e5e5; border: 3px solid #000; border-radius: 16px;
}}
.image-area::after {{
  position: absolute; inset: 0; content: ""; pointer-events: none;
  background: linear-gradient(180deg, rgba(0,0,0,.12), transparent 28%);
}}
.image-area img {{ width: 100%; height: 100%; display: block; object-fit: cover; object-position: center; }}
.date-label {{
  position: absolute; z-index: 1; top: 14px; left: 14px; padding: 6px 10px;
  color: #fff; background: #000; border: 1px solid rgba(255,255,255,.24);
  border-radius: 6px; font-family: "Courier New", Courier, monospace;
  font-size: 15px; font-weight: 700; letter-spacing: .08em; line-height: 1.2;
}}
.location {{
  display: flex; align-items: center; gap: 8px; margin-bottom: 8px; color: #646464;
  font-size: 18px; font-weight: 700; letter-spacing: -.02em; line-height: 1.25;
}}
.location-dot {{ width: 13px; height: 13px; flex-shrink: 0; background: #ef4444; border: 1px solid rgba(0,0,0,.18); border-radius: 50%; }}
.news-title {{ margin: 0 0 10px; font-size: 39px; font-weight: 900; letter-spacing: -.06em; line-height: 1.08; word-break: keep-all; }}
.news-caption {{
  margin: 0; padding-top: 10px; color: #3f3f3f; border-top: 1px solid rgba(0,0,0,.12);
  font-family: AppleMyungjo, "Apple SD Gothic Neo", Georgia, serif;
  font-size: 20px; font-style: italic; letter-spacing: -.035em; line-height: 1.42; word-break: keep-all;
}}
.source-footer {{ margin: 8px 0 0; color: #737373; font-size: 12px; font-weight: 700; line-height: 1.25; }}
</style>
</head>
<body>
  <article class="news-card">
    <div class="image-area">
      <img src="{image_data_url}" alt="기사 기반 생성 이미지">
      <span class="date-label">{date_label}</span>
    </div>
    <div class="content-area">
      <div class="location"><span class="location-dot"></span><span>{small_title}</span></div>
      <h1 class="news-title">{main_title}</h1>
      <p class="news-caption">{caption}</p>
      {footer_html}
    </div>
  </article>
</body>
</html>""".format(
        image_data_url=image_data_url,
        date_label=html.escape(date_label),
        small_title=html.escape(small_title),
        main_title=html_with_breaks(main_title),
        caption=html.escape(caption),
        footer_html=footer_html,
    )


def screenshot_with_chrome(command: List[str], temporary_output: Path, card_id: str) -> None:
    """Chrome can keep its headless process alive after writing a screenshot.

    Wait for the output file, then end only the temporary Chrome process group.
    This avoids a hanging renderer while keeping the user's normal Chrome open.
    """
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if temporary_output.exists() and temporary_output.stat().st_size > 0:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.communicate(timeout=5)
            return
        if process.poll() is not None:
            stdout, stderr = process.communicate()
            raise RuntimeError(
                "Chrome exited before rendering card {}: {}".format(card_id, (stderr or stdout).strip())
            )
        time.sleep(0.1)

    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    stdout, stderr = process.communicate(timeout=5)
    raise RuntimeError(
        "Chrome timed out while rendering card {}: {}".format(card_id, (stderr or stdout).strip())
    )


def render_package(article_dir: Path, upload_date: str, chrome_path: Path) -> List[Path]:
    data_path = article_dir / "cards" / "card-data.json"
    if not data_path.exists():
        raise ValueError("Missing card data: {}".format(data_path))
    payload = json.loads(data_path.read_text(encoding="utf-8"))
    cards = payload.get("cards", [])
    if len(cards) < 5:
        raise ValueError("At least 5 cards are required; found {}".format(len(cards)))
    if not chrome_path.exists():
        raise ValueError("Google Chrome executable not found: {}".format(chrome_path))

    rendered_dir = article_dir / "rendered"
    rendered_dir.mkdir(parents=True, exist_ok=True)
    output_paths: List[Path] = []
    with tempfile.TemporaryDirectory(prefix="neobrutalism-render-") as temporary_dir:
        temporary_root = Path(temporary_dir)
        for card in cards:
            card_id = str(card.get("id", "")).zfill(2)
            if not card_id or card_id == "00":
                raise ValueError("Every card needs an id")
            image_value = required_text(card, "image_path")
            image_path = article_dir / image_value
            if not image_path.exists():
                raise ValueError("Card {} image does not exist: {}".format(card_id, image_path))

            source_footer = str(card.get("source_footer", "")).strip()
            if card_id != "05":
                source_footer = ""
            page_html = card_html(
                date_label=upload_date,
                small_title=required_text(card, "small_title"),
                main_title=required_text(card, "main_title"),
                caption=required_text(card, "caption"),
                image_data_url=load_image_data_url(image_path),
                source_footer=source_footer,
            )
            html_path = temporary_root / ("card-{}.html".format(card_id))
            html_path.write_text(page_html, encoding="utf-8")
            output_path = rendered_dir / ("{}-neobrutalism-card.png".format(card_id))
            temporary_output = temporary_root / ("card-{}.png".format(card_id))
            print("rendering card {}".format(card_id), file=sys.stderr, flush=True)
            command = [
                str(chrome_path),
                "--headless=new",
                "--disable-gpu",
                "--hide-scrollbars",
                "--force-device-scale-factor=1",
                "--window-size={},{}".format(CANVAS_WIDTH, CANVAS_HEIGHT),
                "--user-data-dir={}".format(temporary_root / ("chrome-profile-" + card_id)),
                "--screenshot={}".format(temporary_output),
                html_path.as_uri(),
            ]
            screenshot_with_chrome(command, temporary_output, card_id)
            temporary_output.replace(output_path)
            output_paths.append(output_path)
    return output_paths


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("article_dir", type=Path, help="Article package directory under runs/skift")
    parser.add_argument(
        "--upload-date",
        default=today_kst_label(),
        help="Date badge in YYYY.MM.DD format; defaults to today's KST date.",
    )
    parser.add_argument("--chrome-path", type=Path, default=Path(DEFAULT_CHROME))
    return parser.parse_args(argv)


if __name__ == "__main__":
    arguments = parse_args()
    try:
        rendered = render_package(
            article_dir=arguments.article_dir.resolve(),
            upload_date=arguments.upload_date,
            chrome_path=arguments.chrome_path,
        )
        print(json.dumps({"rendered": [str(path) for path in rendered]}, ensure_ascii=False, indent=2))
    except (ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
        print("renderer error: {}".format(error), file=sys.stderr)
        raise SystemExit(1)
