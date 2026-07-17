#!/usr/bin/env python3
"""Render a 30–59 second vertical Reel/Short from one content package.

The renderer uses the article's five original vertical images, centered point
caption overlays, cloned TTS clips, and a quiet locally synthesized ambient bed.
The ambient bed is an original placeholder and can be replaced later with a
chosen royalty-free music file.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Sequence

from PIL import Image, ImageDraw, ImageFont


WIDTH = 1080
HEIGHT = 1920
FPS = 30
FONT = "/System/Library/Fonts/AppleSDGothicNeo.ttc"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("article_dir", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--output", type=Path, help="Default: video/reel.mp4")
    return parser.parse_args()


def load_json(path: Path) -> Dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise RuntimeError("Could not read {}: {}".format(path, error)) from error
    if not isinstance(payload, dict):
        raise RuntimeError("Expected a JSON object in {}".format(path))
    return payload


def require_list(value: Any, label: str) -> List[Dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise RuntimeError("{} must be a nonempty list".format(label))
    if not all(isinstance(item, dict) for item in value):
        raise RuntimeError("{} must contain objects".format(label))
    return value


def wrap_centered(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, maximum: int) -> List[str]:
    if draw.textbbox((0, 0), text, font=font)[2] <= maximum:
        return [text]
    words = text.split(" ")
    lines: List[str] = []
    current = ""
    for word in words:
        candidate = (current + " " + word).strip()
        if current and draw.textbbox((0, 0), candidate, font=font)[2] > maximum:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines[:2]


def caption_overlay(path: Path, text: str) -> None:
    image = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(FONT, 70)
    lines = wrap_centered(draw, text, font, 880)
    line_boxes = [draw.textbbox((0, 0), line, font=font, stroke_width=2) for line in lines]
    line_height = max(box[3] - box[1] for box in line_boxes)
    text_height = line_height * len(lines) + 20 * (len(lines) - 1)
    text_width = max(box[2] - box[0] for box in line_boxes)
    padding_x, padding_y = 48, 30
    box_left = (WIDTH - text_width) // 2 - padding_x
    box_top = (HEIGHT - text_height) // 2 - padding_y
    box_right = (WIDTH + text_width) // 2 + padding_x
    box_bottom = (HEIGHT + text_height) // 2 + padding_y
    draw.rounded_rectangle((box_left, box_top, box_right, box_bottom), radius=32, fill=(0, 0, 0, 142))
    current_y = (HEIGHT - text_height) // 2
    for line, box in zip(lines, line_boxes):
        width = box[2] - box[0]
        draw.text(
            ((WIDTH - width) // 2, current_y),
            line,
            font=font,
            fill=(255, 255, 255, 255),
            stroke_width=2,
            stroke_fill=(0, 0, 0, 230),
        )
        current_y += line_height + 20
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)


def run(command: Sequence[str]) -> None:
    completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if completed.returncode:
        raise RuntimeError("FFmpeg failed:\n{}".format(completed.stderr[-4000:]))


def make_ambient_bed(ffmpeg: str, output: Path, duration: float) -> None:
    """Create a quiet original pad; it is intentionally not a loud or rhythmic track."""
    expression = "0.08*(sin(2*PI*261.63*t)+0.72*sin(2*PI*329.63*t)+0.58*sin(2*PI*392*t)+0.36*sin(2*PI*493.88*t))"
    command = [
        ffmpeg,
        "-y",
        "-f",
        "lavfi",
        "-i",
        "aevalsrc={}:s=48000".format(expression),
        "-t",
        "{:.3f}".format(duration),
        "-af",
        "lowpass=f=2100,volume=0.16,afade=t=in:st=0:d=1.2,afade=t=out:st={:.3f}:d=2.5".format(max(0.0, duration - 2.5)),
        "-ac",
        "2",
        str(output),
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    run(command)


def main() -> int:
    args = parse_args()
    article_dir = args.article_dir.resolve()
    content = load_json(article_dir / "production" / "content.json")
    video = content.get("video")
    if not isinstance(video, dict):
        raise RuntimeError("production/content.json has no video object")
    duration = float(video.get("duration_seconds", 0))
    if not 30 <= duration < 60:
        raise RuntimeError("Video duration must be 30–59 seconds")
    captions = require_list(video.get("center_captions"), "center_captions")
    tts_lines = require_list(video.get("tts_lines"), "tts_lines")
    card_data = load_json(article_dir / "cards" / "card-data.json")
    cards = require_list(card_data.get("cards"), "cards")[:5]
    if len(cards) != 5:
        raise RuntimeError("Exactly five cards are required")
    images: List[Path] = []
    for card in cards:
        image_path = article_dir / str(card.get("image_path", ""))
        if not image_path.is_file():
            raise RuntimeError("Missing card image: {}".format(image_path))
        images.append(image_path)
    tts_paths = [article_dir / "audio" / "tts" / "{:02d}.wav".format(index) for index in range(1, len(tts_lines) + 1)]
    for tts_path in tts_paths:
        if not tts_path.is_file():
            raise RuntimeError("Missing TTS clip: {}".format(tts_path))

    video_dir = article_dir / "video"
    overlay_dir = video_dir / "caption-overlays"
    for index, caption in enumerate(captions, start=1):
        text = str(caption.get("text", "")).strip()
        if not text:
            raise RuntimeError("Caption {} has no text".format(index))
        caption_overlay(overlay_dir / "{:02d}.png".format(index), text)
    overlays = [overlay_dir / "{:02d}.png".format(index) for index in range(1, len(captions) + 1)]
    ambient_path = article_dir / "audio" / "original-calm-ambient-bed.wav"
    make_ambient_bed(args.ffmpeg, ambient_path, duration)
    output = args.output.resolve() if args.output else video_dir / "reel.mp4"
    output.parent.mkdir(parents=True, exist_ok=True)

    visual_seconds = duration / len(images)
    command: List[str] = [args.ffmpeg, "-y"]
    for image_path in images:
        command.extend(["-loop", "1", "-framerate", str(FPS), "-t", "{:.3f}".format(visual_seconds), "-i", str(image_path)])
    for overlay in overlays:
        command.extend(["-loop", "1", "-framerate", str(FPS), "-t", "{:.3f}".format(duration), "-i", str(overlay)])
    command.extend(["-i", str(ambient_path)])
    for tts_path in tts_paths:
        command.extend(["-i", str(tts_path)])

    filters: List[str] = []
    for index in range(len(images)):
        filters.append(
            "[{}:v]scale={}:{}:force_original_aspect_ratio=increase,crop={}:{},setsar=1,setpts=PTS-STARTPTS[v{}]".format(
                index, WIDTH, HEIGHT, WIDTH, HEIGHT, index
            )
        )
    filters.append("{}concat=n={}:v=1:a=0[base]".format("".join("[v{}]".format(index) for index in range(len(images))), len(images)))
    current_video = "base"
    for index, caption in enumerate(captions):
        start = float(caption.get("start", 0))
        end = float(caption.get("end", 0))
        if not 0 <= start < end <= duration:
            raise RuntimeError("Caption {} has invalid timing".format(index + 1))
        output_label = "cap{}".format(index)
        filters.append("[{}][{}:v]overlay=0:0:enable='between(t,{:.3f},{:.3f})'[{}]".format(current_video, len(images) + index, start, end, output_label))
        current_video = output_label

    ambient_index = len(images) + len(overlays)
    filters.append("[{}:a]volume=1.0[bgm]".format(ambient_index))
    voice_labels: List[str] = []
    for index, line in enumerate(tts_lines):
        start_ms = int(round(float(line.get("start", 0)) * 1000))
        label = "voice{}".format(index)
        filters.append("[{}:a]adelay={}:all=1,volume=1.45[{}]".format(ambient_index + 1 + index, start_ms, label))
        voice_labels.append(label)
    filters.append("{}amix=inputs={}:duration=longest:normalize=0[voice]".format("".join("[{}]".format(label) for label in voice_labels), len(voice_labels)))
    filters.append("[voice]asplit=2[voice_sc][voice_mix]")
    filters.append("[bgm][voice_sc]sidechaincompress=threshold=0.015:ratio=10:attack=25:release=650[ducked]")
    filters.append("[ducked][voice_mix]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.9[aout]")
    command.extend(
        [
            "-filter_complex",
            ";".join(filters),
            "-map",
            "[{}]".format(current_video),
            "-map",
            "[aout]",
            "-t",
            "{:.3f}".format(duration),
            "-r",
            str(FPS),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(output),
        ]
    )
    run(command)
    manifest_path = article_dir / "manifest.json"
    manifest = load_json(manifest_path)
    manifest["status"] = "video_ready"
    manifest.setdefault("artifacts", {}).update(
        {
            "reel_video": str(output.relative_to(article_dir)),
            "ambient_bed": str(ambient_path.relative_to(article_dir)),
            "caption_overlays": str(overlay_dir.relative_to(article_dir)),
            "tts_dir": "audio/tts",
        }
    )
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"reel": str(output), "duration_seconds": duration}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as error:
        print("reel renderer error: {}".format(error), file=sys.stderr)
        raise SystemExit(1)
