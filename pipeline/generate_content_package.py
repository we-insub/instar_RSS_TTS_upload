#!/usr/bin/env python3
"""Create a publish-ready Korean content package from one collected RSS article.

The generator keeps the collector's RSS-only source policy: it uses the title,
summary, author, and categories already stored in source/article.json.  It does
not fetch, store, or copy the publisher's article body or images.

Example:
  python3 pipeline/generate_content_package.py \
    runs/skift/YYYY-MM-DD/YYYY-MM-DD--article-title--urlhash --force
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence
from urllib.error import URLError
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
TEMPLATES_DIR = ROOT / "templates"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434/api/chat"
DEFAULT_MODEL = "qwen3:8b"
DEFAULT_DURATION = 45


CONTENT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["editorial_summary", "location", "video", "cards", "social"],
    "properties": {
        "editorial_summary": {"type": "string"},
        "location": {
            "type": "object",
            "additionalProperties": False,
            "required": ["display_name", "city", "country", "tag_query", "confidence"],
            "properties": {
                "display_name": {"type": "string"},
                "city": {"type": "string"},
                "country": {"type": "string"},
                "tag_query": {"type": "string"},
                "confidence": {"type": "string", "enum": ["high", "medium", "none"]},
            },
        },
        "video": {
            "type": "object",
            "additionalProperties": False,
            "required": ["duration_seconds", "opening_hook", "tts_lines", "center_captions"],
            "properties": {
                "duration_seconds": {"type": "integer", "minimum": 30, "maximum": 59},
                "opening_hook": {"type": "string"},
                "tts_lines": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 4,
                    "items": {"type": "string"},
                },
                "center_captions": {
                    "type": "array",
                    "minItems": 3,
                    "maxItems": 5,
                    "items": {"type": "string"},
                },
            },
        },
        "cards": {
            "type": "array",
            "minItems": 5,
            "maxItems": 5,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["small_title", "main_title", "caption", "image_anchor"],
                "properties": {
                    "small_title": {"type": "string"},
                    "main_title": {"type": "string"},
                    "caption": {"type": "string"},
                    "image_anchor": {"type": "string"},
                },
            },
        },
        "social": {
            "type": "object",
            "additionalProperties": False,
            "required": ["instagram", "youtube"],
            "properties": {
                "instagram": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["caption", "hashtags", "location_tag_query"],
                    "properties": {
                        "caption": {"type": "string"},
                        "hashtags": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
                        "location_tag_query": {"type": "string"},
                    },
                },
                "youtube": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["title", "description", "hashtags", "location_description"],
                    "properties": {
                        "title": {"type": "string"},
                        "description": {"type": "string"},
                        "hashtags": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
                        "location_description": {"type": "string"},
                    },
                },
            },
        },
    },
}


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("article_dir", type=Path, help="Collected article package directory")
    parser.add_argument("--duration", type=int, default=DEFAULT_DURATION, help="Target video duration, 30–59 seconds")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Local Ollama model name")
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--force", action="store_true", help="Replace generated content files")
    parser.add_argument("--dry-run", action="store_true", help="Generate and validate without writing files")
    args = parser.parse_args(argv)
    if not 30 <= args.duration < 60:
        parser.error("--duration must be between 30 and 59 seconds")
    return args


def load_json(path: Path) -> Dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise RuntimeError("Missing required package file: {}".format(path)) from error
    except json.JSONDecodeError as error:
        raise RuntimeError("Invalid JSON: {}".format(path)) from error
    if not isinstance(value, dict):
        raise RuntimeError("Expected an object in {}".format(path))
    return value


def localization_rules() -> str:
    path = TEMPLATES_DIR / "korean-editorial-localization.md"
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise RuntimeError("Missing Korean editorial rules: {}".format(path)) from error


def content_prompt(source: Dict[str, Any], target_duration: int) -> str:
    article = {
        "source": source.get("source", "Skift"),
        "title": source.get("original_title", ""),
        "rss_summary": source.get("rss_summary", ""),
        "author": source.get("author", ""),
        "categories": source.get("categories", []),
        "canonical_url": source.get("canonical_url", ""),
    }
    shape = {
        "editorial_summary": "natural Korean summary",
        "location": {"display_name": "", "city": "", "country": "", "tag_query": "", "confidence": "high|medium|none"},
        "video": {
            "duration_seconds": target_duration,
            "opening_hook": "short Korean hook",
            "tts_lines": ["Korean narration line"],
            "center_captions": ["short Korean center-caption point"],
        },
        "cards": [{"small_title": "short kicker", "main_title": "Korean H1", "caption": "Korean H2/H3", "image_anchor": "photoreal visual scene"}],
        "social": {
            "instagram": {"caption": "Korean caption", "hashtags": ["#여행뉴스"], "location_tag_query": ""},
            "youtube": {"title": "Korean title", "description": "Korean description", "hashtags": ["#여행뉴스"], "location_description": ""},
        },
    }
    return """You are the Korean editorial producer for a travel-industry news channel.
Return only one JSON object matching the exact JSON shape below. Do not add markdown,
commentary, source quotes, or reasoning. Every key is required; use empty strings
only for an unknown location.

JSON SHAPE:
{shape}

The source is a trusted RSS item about travel industry news. Use only the facts in
the ARTICLE JSON. Do not invent figures, claims, people, locations, consequences,
or travel advice. This channel covers airlines, hotels, OTAs, cruises, tourism and
travel technology. A destination or landmark is a secondary visual anchor only when
the ARTICLE explicitly identifies it; otherwise location fields must be blank and
confidence must be "none".

Use the following Korean editorial rules as a mandatory style guide:
---
{rules}
---

OUTPUT REQUIREMENTS
- Write every output field in natural Korean. Reconstruct meaning; never translate
  English word order, passive voice, pronouns, or paragraph sequence mechanically.
- Write this as news, not hotel marketing. State the actor and its action where a
  Korean sentence needs one. Do not turn a precise claim into vague phrases such
  as "업계 혁신", "미래를 선도", "성장 필요성", or "서비스 품질 향상".
- Preserve contrasts in the RSS summary. For example, if the source says a choice
  is a strategy rather than uncontrolled expansion, write that contrast naturally
  in Korean instead of compressing it into a string of nouns.
- Every TTS line must be a complete, speakable Korean news sentence with a clear
  predicate. Center captions may be short phrases, but must not be a word-for-word
  TTS transcription. A YouTube title must finish as a complete phrase, never with
  a dangling connective such as "-고" or "-며".
- The video lasts exactly {duration} seconds. It must be at least 30 and under 60.
- Do not pad a short RSS summary with predictions, outcomes, market commentary, or
  travel advice. If ARTICLE has only two core claims, use only those two claims and
  let the music plus images fill the remaining duration.
- opening_hook is a warm, short first-line hook. Do not fabricate a place-name pun
  unless the location is explicit in ARTICLE.
- tts_lines contain only the lines actually read aloud. Keep narration compact:
  2 to 4 Korean strings covering the hook and the article's core points. The first
  string must be the same as opening_hook. Do not include timestamps or objects.
  The remaining time can be music plus center captions.
- center_captions are the only on-video subtitles. Never describe top subtitles.
  Each is a short hook or point, ideally one line, not a transcription of every
  TTS sentence. Use 3–5 Korean strings. Do not include timestamps or objects.
  Timing and music-only beats are calculated automatically after you respond. Use
  calm, lightly exciting instrumental music as the intended mood.
- Produce exactly five card records in this order: hook, first confirmed claim,
  second confirmed claim, article context, takeaway. Reframe the confirmed claims;
  never invent evidence, a traveler benefit, or a market consequence just to fill
  a card. small_title is one short kicker; main_title is a natural Korean H1 of at
  most two lines; caption is a natural Korean H2/H3 style explanation of at most
  two lines. image_anchor describes an article-linked
  photoreal visual scene: a real setting, activity, subject, light, and viewpoint.
  Never write "시각화", an abstract dashboard, floating data, text, logos,
  watermarks, source-photo recreation, or a real person unless the ARTICLE
  explicitly makes that person essential. Do not leave any card field blank.
- Instagram and YouTube copy must be concise, natural, and separately optimized.
  Hashtags must include #여행뉴스 and #여행업계, plus relevant article terms. Prefix
  every hashtag with #. Set location_tag_query only when location confidence is
  high or medium; otherwise use an empty string.

ARTICLE JSON:
{article}
""".format(
        shape=json.dumps(shape, ensure_ascii=False, indent=2),
        rules=localization_rules(),
        duration=target_duration,
        article=json.dumps(article, ensure_ascii=False, indent=2),
    )


def editorial_polish_prompt(source: Dict[str, Any], content: Dict[str, Any]) -> str:
    """Ask the local model to edit Korean only after structure is already valid."""
    article = {
        "original_title": source.get("original_title", ""),
        "rss_summary": source.get("rss_summary", ""),
    }
    draft = {
        "editorial_summary": content["editorial_summary"],
        "video": {
            "opening_hook": content["video"]["opening_hook"],
            "tts_lines": [item["text"] for item in content["video"]["tts_lines"]],
            "center_captions": [item["text"] for item in content["video"]["center_captions"]],
        },
        "cards": [
            {
                "small_title": card["small_title"],
                "main_title": card["main_title"],
                "caption": card["caption"],
            }
            for card in content["cards"]
        ],
        "social": {
            "instagram_caption": content["social"]["instagram"]["caption"],
            "youtube_title": content["social"]["youtube"]["title"],
            "youtube_description": content["social"]["youtube"]["description"],
        },
    }
    shape = {
        "editorial_summary": "...",
        "video": {"opening_hook": "...", "tts_lines": ["..."], "center_captions": ["..."]},
        "cards": [{"small_title": "...", "main_title": "...", "caption": "..."}],
        "social": {"instagram_caption": "...", "youtube_title": "...", "youtube_description": "..."},
    }
    return """당신은 여행업계 뉴스 채널의 한국어 교열 편집자입니다.
아래 RSS 사실과 초안을 바탕으로, 의미는 유지한 채 한국어만 자연스럽게 고쳐 주세요.
영문 어순, 명사 나열, 홍보 문구, 부자연스러운 조사(예: '활용로')를 고칩니다.
원문에 없는 성과·원인·전망을 더하지 마세요. '혁신', '미래를 선도'처럼 근거 없는
홍보성 표현은 피하고, 누가 무엇을 말했거나 하려는지 담백하게 씁니다.
초안의 실제 주장 수를 늘리지 마세요. RSS에 없는 '경쟁력', '산업 변화', '미래 전망',
'서비스 발전', '해야 한다'는 문장을 새로 쓰지 않습니다. RSS가 짧다면 같은 두 사실을
짧고 자연스럽게 다시 말하는 것으로 충분합니다.

TTS는 소리 내어 읽기 쉬운 짧은 한국어여야 합니다. center_captions는 중앙에만
나오는 짧은 훅·포인트입니다. 카드 H1은 30자 이내이며 말줄임표 없이 끝냅니다.
YouTube 제목도 완결된 자연스러운 한국어로 끝냅니다. 카드 수와 TTS·자막 줄 수는
절대 바꾸지 마세요.

반드시 아래 JSON 모양 그대로, JSON만 반환하세요. 모든 문자열은 비워 두지 마세요.
{shape}

RSS FACTS:
{article}

DRAFT TO EDIT:
{draft}
""".format(
        shape=json.dumps(shape, ensure_ascii=False, indent=2),
        article=json.dumps(article, ensure_ascii=False, indent=2),
        draft=json.dumps(draft, ensure_ascii=False, indent=2),
    )


def call_ollama(url: str, model: str, prompt: str, num_predict: int = 2400) -> Dict[str, Any]:
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        # JSON mode is materially faster and more reliable on the local M1 model
        # than constraining every nested field with a large grammar. Validation
        # below still rejects malformed or incomplete output before it is written.
        "format": "json",
        "keep_alive": "10m",
        "options": {"temperature": 0.2, "top_p": 0.9, "num_ctx": 8192, "num_predict": num_predict},
        "messages": [
            {"role": "system", "content": "Return valid JSON only."},
            {"role": "user", "content": prompt},
        ],
    }
    request = Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=900) as response:
            envelope = json.loads(response.read().decode("utf-8"))
    except URLError as error:
        raise RuntimeError("Could not reach local Ollama at {}: {}".format(url, error.reason)) from error
    except TimeoutError as error:
        raise RuntimeError("Ollama generation timed out") from error
    content = envelope.get("message", {}).get("content", "")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("Ollama returned no content")
    try:
        value = json.loads(content)
    except json.JSONDecodeError as error:
        match = re.search(r"\{.*\}", content, re.DOTALL)
        if not match:
            raise RuntimeError("Ollama did not return JSON: {}".format(content[:500])) from error
        try:
            value = json.loads(match.group(0))
        except json.JSONDecodeError as nested_error:
            raise RuntimeError("Ollama returned incomplete JSON; no content was written") from nested_error
    if not isinstance(value, dict):
        raise RuntimeError("Ollama response must be a JSON object")
    return value


def maybe_text(value: Any, original: str, maximum: int) -> str:
    if isinstance(value, str) and value.strip():
        candidate = re.sub(r"\s+", " ", value).strip()
        unsupported_editorial_additions = ("경쟁력", "산업 변화", "미래 전망", "서비스 발전", "해야 한다")
        if (
            len(candidate) <= maximum
            and "…" not in candidate
            and not any(phrase in candidate for phrase in unsupported_editorial_additions)
        ):
            return candidate
    return original


def polish_content(source: Dict[str, Any], content: Dict[str, Any], ollama_url: str, model: str) -> Dict[str, Any]:
    """Merge a Korean-only revision, retaining the verified structure on omissions."""
    revision = call_ollama(ollama_url, model, editorial_polish_prompt(source, content), num_predict=1800)
    polished = json.loads(json.dumps(content, ensure_ascii=False))
    polished["editorial_summary"] = maybe_text(revision.get("editorial_summary"), content["editorial_summary"], 300)
    video_revision = revision.get("video")
    if isinstance(video_revision, dict):
        hook = maybe_text(video_revision.get("opening_hook"), content["video"]["opening_hook"], 45)
        polished["video"]["opening_hook"] = hook
        for key, maximum in (("tts_lines", 180), ("center_captions", 28)):
            values = video_revision.get(key)
            original_values = [item["text"] for item in content["video"][key]]
            if isinstance(values, list) and len(values) == len(original_values):
                polished["video"][key] = [maybe_text(value, original, maximum) for value, original in zip(values, original_values)]
        if polished["video"]["tts_lines"]:
            polished["video"]["tts_lines"][0] = hook
    cards_revision = revision.get("cards")
    if isinstance(cards_revision, list) and len(cards_revision) == len(content["cards"]):
        for card, revised_card, original_card in zip(polished["cards"], cards_revision, content["cards"]):
            if not isinstance(revised_card, dict):
                continue
            card["small_title"] = maybe_text(revised_card.get("small_title"), original_card["small_title"], 24)
            card["main_title"] = maybe_text(revised_card.get("main_title"), original_card["main_title"], 30)
            card["caption"] = maybe_text(revised_card.get("caption"), original_card["caption"], 58)
    social_revision = revision.get("social")
    if isinstance(social_revision, dict):
        polished["social"]["instagram"]["caption"] = maybe_text(
            social_revision.get("instagram_caption"), content["social"]["instagram"]["caption"], 2200
        )
        polished["social"]["youtube"]["title"] = maybe_text(
            social_revision.get("youtube_title"), content["social"]["youtube"]["title"], 100
        )
        polished["social"]["youtube"]["description"] = maybe_text(
            social_revision.get("youtube_description"), content["social"]["youtube"]["description"], 4500
        )
    polished["video"]["tts_lines"] = [
        item["text"] if isinstance(item, dict) else item for item in polished["video"]["tts_lines"]
    ]
    polished["video"]["center_captions"] = [
        item["text"] if isinstance(item, dict) else item for item in polished["video"]["center_captions"]
    ]
    return polished


def require_text(value: Any, label: str, maximum: Optional[int] = None) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError("Generated content is missing {}".format(label))
    text = re.sub(r"\s+", " ", value).strip()
    if maximum is not None and len(text) > maximum:
        raise RuntimeError("Generated {} is too long ({} > {})".format(label, len(text), maximum))
    return text


def card_title_from_caption(caption: str, maximum: int = 30) -> str:
    """Use a readable short clause when a local-model card title is omitted."""
    first_sentence = re.split(r"[.!?…]", caption, maxsplit=1)[0].strip()
    if len(first_sentence) <= maximum:
        return first_sentence
    shortened = first_sentence[: maximum - 1].rstrip(" ,·:;-/")
    return shortened.rstrip() + "…"


def fallback_card_title(caption: str, index: int) -> str:
    """Keep card H1 readable if a model truncates it with an ellipsis."""
    if "AI" in caption:
        return "AI가 맡을 고객 응대"
    if "데이터" in caption:
        return "데이터에 근거한 전략"
    return ["기사의 핵심", "새로 나온 변화", "핵심 내용", "업계가 보는 의미", "한 줄 정리"][index - 1]


def validate_text_items(items: Any, label: str, minimum: int, maximum: int, max_text: int) -> List[str]:
    if not isinstance(items, list) or not items:
        raise RuntimeError("Generated {} must be a nonempty list".format(label))
    if not minimum <= len(items) <= maximum:
        raise RuntimeError("Generated {} count must be between {} and {}".format(label, minimum, maximum))
    validated: List[str] = []
    for index, item in enumerate(items, start=1):
        validated.append(require_text(item, "{} #{}".format(label, index), max_text))
    return validated


def schedule_tts(texts: List[str], duration: int) -> List[Dict[str, Any]]:
    """Create intentional gaps for music while keeping the spoken points readable."""
    starts = [round(duration * index / (len(texts) + 0.4), 1) for index in range(len(texts))]
    scheduled: List[Dict[str, Any]] = []
    for index, text in enumerate(texts):
        start = starts[index]
        spoken_seconds = min(6.0, max(2.5, len(text) * 0.16))
        next_start = starts[index + 1] if index + 1 < len(starts) else float(duration)
        end = min(start + spoken_seconds, next_start - 0.4, duration - 0.4)
        if end <= start:
            end = min(start + 1.5, duration)
        scheduled.append({"start": round(start, 1), "end": round(end, 1), "text": text})
    return scheduled


def schedule_captions(texts: List[str], duration: int) -> List[Dict[str, Any]]:
    scheduled: List[Dict[str, Any]] = []
    for index, text in enumerate(texts):
        start = round(duration * index / len(texts), 1)
        end = round(min(duration, duration * (index + 1) / len(texts) - 0.1), 1)
        scheduled.append({"start": start, "end": end, "text": text})
    return scheduled


def music_windows_for(tts_lines: List[Dict[str, Any]], duration: int) -> List[Dict[str, float]]:
    windows: List[Dict[str, float]] = []
    cursor = 0.0
    for line in tts_lines:
        if line["start"] - cursor >= 0.5:
            windows.append({"start": round(cursor, 1), "end": round(line["start"], 1)})
        cursor = max(cursor, line["end"])
    if duration - cursor >= 0.5:
        windows.append({"start": round(cursor, 1), "end": float(duration)})
    return windows or [{"start": 0.0, "end": float(duration)}]


def validate_content(value: Dict[str, Any], target_duration: int) -> Dict[str, Any]:
    video = value.get("video")
    cards = value.get("cards")
    social = value.get("social")
    location = value.get("location")
    if not isinstance(video, dict) or not isinstance(cards, list) or not isinstance(social, dict) or not isinstance(location, dict):
        raise RuntimeError("Generated content is missing video, cards, social, or location")
    duration = target_duration
    if len(cards) != 5:
        raise RuntimeError("Generated content must contain exactly five cards")
    hook = require_text(video.get("opening_hook"), "opening_hook", 45)
    tts_texts = validate_text_items(video.get("tts_lines"), "tts_lines", 2, 4, 180)
    captions_texts = validate_text_items(video.get("center_captions"), "center_captions", 3, 5, 28)
    if tts_texts[0] != hook:
        # The model sometimes supplies a valid hook and then begins narration with
        # the next sentence. The production rule is that the hook must be spoken,
        # so normalize the first spoken line instead of discarding an otherwise
        # complete Korean draft.
        tts_texts[0] = hook
    tts_lines = schedule_tts(tts_texts, duration)
    captions = schedule_captions(captions_texts, duration)
    music_windows = music_windows_for(tts_lines, duration)
    normalized_cards = []
    fallback_small_titles = ["핵심 변화", "변화의 배경", "주요 근거", "업계의 의미", "한 줄 정리"]
    for index, card in enumerate(cards, start=1):
        if not isinstance(card, dict):
            raise RuntimeError("Generated card #{} must be an object".format(index))
        caption = require_text(card.get("caption"), "card #{} caption".format(index), 58)
        raw_main_title = card.get("main_title")
        main_title = (
            require_text(raw_main_title, "card #{} main_title".format(index), 30)
            if isinstance(raw_main_title, str) and raw_main_title.strip() and "…" not in raw_main_title
            else fallback_card_title(caption, index)
        )
        raw_small_title = card.get("small_title")
        small_title = (
            require_text(raw_small_title, "card #{} small_title".format(index), 24)
            if isinstance(raw_small_title, str) and raw_small_title.strip()
            else fallback_small_titles[index - 1]
        )
        raw_anchor = card.get("image_anchor")
        image_anchor = (
            require_text(raw_anchor, "card #{} image_anchor".format(index), 280)
            if isinstance(raw_anchor, str) and raw_anchor.strip()
            else "장면 자동 보완 필요"
        )
        normalized_cards.append(
            {
                "small_title": small_title,
                "main_title": main_title,
                "caption": caption,
                "image_anchor": image_anchor,
            }
        )
    instagram = social.get("instagram")
    youtube = social.get("youtube")
    if not isinstance(instagram, dict) or not isinstance(youtube, dict):
        raise RuntimeError("Generated social content is incomplete")
    def hashtags(values: Any, label: str) -> List[str]:
        if not isinstance(values, list) or not values:
            raise RuntimeError("Generated {} must be a nonempty list".format(label))
        result = [require_text(item, label, 40) for item in values]
        if any(not item.startswith("#") for item in result):
            raise RuntimeError("Every generated {} must start with #".format(label))
        return result
    confidence = location.get("confidence")
    if confidence not in {"high", "medium", "none"}:
        raise RuntimeError("Generated location confidence is invalid")
    normalized_location = {
        "display_name": str(location.get("display_name", "")).strip(),
        "city": str(location.get("city", "")).strip(),
        "country": str(location.get("country", "")).strip(),
        "tag_query": str(location.get("tag_query", "")).strip(),
        "confidence": confidence,
    }
    if confidence == "none":
        normalized_location["display_name"] = ""
        normalized_location["city"] = ""
        normalized_location["country"] = ""
        normalized_location["tag_query"] = ""
    return {
        "editorial_summary": require_text(value.get("editorial_summary"), "editorial_summary", 300),
        "location": normalized_location,
        "video": {
            "duration_seconds": duration,
            "opening_hook": hook,
            "tts_lines": tts_lines,
            "center_captions": captions,
            "music_only_windows": music_windows,
            "music_mood": "잔잔하고 살짝 설레는 인스트루멘털 · EDM·과한 드롭·시끄러운 리듬 제외",
        },
        "cards": normalized_cards,
        "social": {
            "instagram": {
                "caption": require_text(instagram.get("caption"), "instagram caption", 2200),
                "hashtags": hashtags(instagram.get("hashtags"), "instagram hashtags"),
                "location_tag_query": str(instagram.get("location_tag_query", "")).strip() if confidence != "none" else "",
            },
            "youtube": {
                "title": require_text(youtube.get("title"), "youtube title", 100),
                "description": require_text(youtube.get("description"), "youtube description", 4500),
                "hashtags": hashtags(youtube.get("hashtags"), "youtube hashtags"),
                "location_description": str(youtube.get("location_description", "")).strip() if confidence != "none" else "",
            },
        },
    }


def fallback_visual_scenes(source: Dict[str, Any]) -> List[str]:
    """Safe, text-free photo anchors when a model asks for logos or graphics."""
    source_text = " ".join(
        [str(source.get("original_title", ""))]
        + [str(item) for item in source.get("categories", [])]
    ).lower()
    if any(term in source_text for term in ("hotel", "resort", "숙박")):
        return [
            "해 질 무렵, 간판이 보이지 않는 현대적인 호텔 외관을 낮은 시점에서 넓게 담은 실사 사진",
            "따뜻한 조명의 호텔 로비에서 휴대전화를 확인하며 체크인하는 여행객을 어깨 너머로 담은 실사 사진",
            "객실 문 앞에서 스마트폰으로 문의를 확인하는 여행객의 손과 키카드를 가까이 담은 실사 사진",
            "창가 자연광이 들어오는 호텔 라운지에서 직원이 투숙객을 응대하는 옆모습 실사 사진",
            "이른 아침, 차분한 분위기의 객실 창가와 정돈된 침대를 넓게 담은 실사 사진",
        ]
    if any(term in source_text for term in ("airline", "aviation", "airport", "aircraft", "flight")):
        return [
            "푸른 새벽빛의 공항 활주로와 이륙 준비 중인 여객기를 넓게 담은 실사 사진",
            "공항 창가에서 탑승을 기다리며 휴대전화를 보는 여행객의 옆모습 실사 사진",
            "기내 창가 좌석에서 구름 위 풍경을 바라보는 여행객을 담은 실사 사진",
            "수하물 벨트 앞에서 여행 가방을 찾는 사람의 손과 가방을 가까이 담은 실사 사진",
            "해 질 무렵 활주로를 지나가는 여객기를 낮은 시점에서 담은 실사 사진",
        ]
    if any(term in source_text for term in ("cruise", "cruises", "ship")):
        return [
            "잔잔한 바다 위를 항해하는 크루즈선을 먼 거리에서 넓게 담은 실사 사진",
            "이른 아침 선박 갑판에서 바다를 바라보는 여행객의 뒷모습 실사 사진",
            "항구에 정박한 크루즈선의 선체와 잔잔한 물결을 낮은 시점에서 담은 실사 사진",
            "따뜻한 실내 조명의 선박 라운지에서 창밖 바다를 보는 여행객을 담은 실사 사진",
            "노을빛 바다 위 크루즈선의 실루엣을 넓게 담은 실사 사진",
        ]
    return [
        "여행객이 오가는 공항 터미널의 넓은 통로를 자연광 아래에서 담은 실사 사진",
        "여행 가방과 휴대전화를 든 여행객의 손을 가까이 담은 실사 사진",
        "창가 좌석에서 여행 일정을 살피는 사람의 옆모습 실사 사진",
        "따뜻한 조명의 여행 라운지에서 대화하는 여행객을 담은 실사 사진",
        "해 질 무렵 도시의 교통수단과 여행객을 넓게 담은 실사 사진",
    ]


def normalize_visual_anchors(content: Dict[str, Any], source: Dict[str, Any]) -> None:
    banned_visual_terms = ("로고", "워터마크", "텍스트", "시각화", "대시보드", "인포그래픽", "그래프", "자동 보완 필요")
    visual_anchors = [card["image_anchor"] for card in content["cards"]]
    normalized = [re.sub(r"\s+", "", anchor) for anchor in visual_anchors]
    if any(any(term in anchor for term in banned_visual_terms) for anchor in visual_anchors) or len(set(normalized)) != len(normalized):
        for card, anchor in zip(content["cards"], fallback_visual_scenes(source)):
            card["image_anchor"] = anchor


def validate_editorial_quality(content: Dict[str, Any]) -> None:
    """Check metadata and visual safety before any package file changes."""
    title = content["social"]["youtube"]["title"].rstrip(" .!?…")
    if re.search(r"(고|며|면서|는데)$", title):
        raise RuntimeError("Korean editorial quality check rejected dangling YouTube title")
    visual_anchors = [card["image_anchor"] for card in content["cards"]]
    banned_visual_terms = ("로고", "워터마크", "텍스트", "시각화", "대시보드", "인포그래픽", "그래프", "자동 보완 필요")
    for index, anchor in enumerate(visual_anchors, start=1):
        if any(term in anchor for term in banned_visual_terms):
            raise RuntimeError("Image anchor #{} contains a prohibited visual element".format(index))
    normalized_anchors = [re.sub(r"\s+", "", anchor) for anchor in visual_anchors]
    if len(set(normalized_anchors)) != len(normalized_anchors):
        raise RuntimeError("Image anchors must describe five different scenes")


def markdown_timeline(items: Iterable[Dict[str, Any]], heading: str) -> List[str]:
    rows = ["## " + heading, ""]
    for item in items:
        rows.extend(["### {}–{}초".format(item["start"], item["end"]), "`{}`".format(item["text"]), ""])
    return rows


def reel_markdown(content: Dict[str, Any], source: Dict[str, Any]) -> str:
    video = content["video"]
    lines = [
        "# 릴스/쇼츠 제작 대본",
        "",
        "- 원문 제목: {}".format(source.get("original_title", "")),
        "- 원문 URL: {}".format(source.get("canonical_url", "")),
        "- 영상 길이: {}초".format(video["duration_seconds"]),
        "- 상단 자막: 사용 안 함",
        "- 자막 방식: 중앙 훅·포인트 자막만 사용",
        "- BGM: {}".format(video["music_mood"]),
        "",
        "## 오프닝 훅",
        "",
        "`{}`".format(video["opening_hook"]),
        "",
    ]
    lines.extend(markdown_timeline(video["tts_lines"], "TTS 내레이션"))
    lines.extend(markdown_timeline(video["center_captions"], "중앙 자막"))
    lines.extend(["## 음악만 유지하는 구간", ""])
    lines.extend(["- {}–{}초".format(item["start"], item["end"]) for item in video["music_only_windows"]])
    return "\n".join(lines) + "\n"


def social_markdown(content: Dict[str, Any]) -> str:
    social = content["social"]
    location = content["location"]
    return """# 게시글 패키지

## Instagram Reels

### 캡션

{instagram_caption}

### 해시태그

{instagram_tags}

### 추천 위치태그

{instagram_location}

## YouTube Shorts

### 제목

{youtube_title}

### 설명

{youtube_description}

### 해시태그

{youtube_tags}

### 장소 메타데이터

{youtube_location}

## 장소 추출 결과

- 명소/장소: {display_name}
- 도시: {city}
- 국가: {country}
- 신뢰도: {confidence}
""".format(
        instagram_caption=social["instagram"]["caption"],
        instagram_tags=" ".join(social["instagram"]["hashtags"]),
        instagram_location=social["instagram"]["location_tag_query"] or "없음",
        youtube_title=social["youtube"]["title"],
        youtube_description=social["youtube"]["description"],
        youtube_tags=" ".join(social["youtube"]["hashtags"]),
        youtube_location=social["youtube"]["location_description"] or "없음",
        display_name=location["display_name"] or "없음",
        city=location["city"] or "없음",
        country=location["country"] or "없음",
        confidence=location["confidence"],
    )


def card_markdown(content: Dict[str, Any]) -> str:
    lines = ["# 카드뉴스 문구", "", "- 카드 규격: 1080×1350 (4:5)", ""]
    for index, card in enumerate(content["cards"], start=1):
        lines.extend(
            [
                "## CARD {:02d}".format(index),
                "",
                "- H3/소제목: {}".format(card["small_title"]),
                "- H1/대제목: {}".format(card["main_title"]),
                "- H2/설명: {}".format(card["caption"]),
                "- 이미지 장면: {}".format(card["image_anchor"]),
                "",
            ]
        )
    return "\n".join(lines) + "\n"


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def update_card_data(path: Path, content: Dict[str, Any]) -> Dict[str, Any]:
    payload = load_json(path)
    cards = payload.get("cards")
    if not isinstance(cards, list) or len(cards) < 5:
        raise RuntimeError("cards/card-data.json must contain five cards")
    payload["template"] = "neobrutalism-photo-news-card-v2"
    payload["output_size"] = "1080x1350"
    payload["image_area_ratio"] = "1:1"
    for current, generated in zip(cards[:5], content["cards"]):
        if not isinstance(current, dict):
            raise RuntimeError("cards/card-data.json contains an invalid card")
        current["small_title"] = generated["small_title"]
        current["main_title"] = generated["main_title"]
        current["caption"] = generated["caption"]
        current["image_prompt_anchor"] = generated["image_anchor"]
        current["source_footer"] = "출처: Skift · AI 생성 참고 이미지"
    return payload


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    article_dir = args.article_dir.resolve()
    source = load_json(article_dir / "source" / "article.json")
    card_data_path = article_dir / "cards" / "card-data.json"
    prompt = content_prompt(source, args.duration)
    print("Generating Korean content with local model {} …".format(args.model), flush=True)
    generated: Optional[Dict[str, Any]] = None
    last_error: Optional[RuntimeError] = None
    attempt_prompt = prompt
    for attempt in range(1, 3):
        try:
            candidate = validate_content(call_ollama(args.ollama_url, args.model, attempt_prompt), args.duration)
            candidate = validate_content(polish_content(source, candidate, args.ollama_url, args.model), args.duration)
            normalize_visual_anchors(candidate, source)
            validate_editorial_quality(candidate)
            generated = candidate
            break
        except RuntimeError as error:
            last_error = error
            if attempt < 2:
                print("Draft {} did not meet the publish rules; retrying …".format(attempt), flush=True)
                attempt_prompt = "{}\n\nTHE PREVIOUS DRAFT FAILED THIS QUALITY CHECK: {}\nRewrite every relevant field to fix it. Return the complete JSON object again.".format(prompt, error)
    if generated is None:
        raise last_error or RuntimeError("Content generation did not produce a valid draft")
    production = {
        "version": 1,
        "status": "content_ready",
        "source": {
            "name": source.get("source", "Skift"),
            "canonical_url": source.get("canonical_url", ""),
            "original_title": source.get("original_title", ""),
            "categories": source.get("categories", []),
        },
        **generated,
    }
    if args.dry_run:
        print(json.dumps(production, ensure_ascii=False, indent=2))
        return 0
    outputs = [
        article_dir / "production" / "content.json",
        article_dir / "reel-script.md",
        article_dir / "social-posts.md",
        article_dir / "card-copy.md",
        card_data_path,
    ]
    existing = [path for path in outputs[:-1] if path.exists()]
    if existing and not args.force:
        raise RuntimeError("Generated files already exist; use --force to replace: {}".format(", ".join(str(path.relative_to(article_dir)) for path in existing)))
    atomic_write(outputs[0], json.dumps(production, ensure_ascii=False, indent=2) + "\n")
    atomic_write(outputs[1], reel_markdown(production, source))
    atomic_write(outputs[2], social_markdown(production))
    atomic_write(outputs[3], card_markdown(production))
    atomic_write(outputs[4], json.dumps(update_card_data(card_data_path, production), ensure_ascii=False, indent=2) + "\n")
    manifest_path = article_dir / "manifest.json"
    manifest = load_json(manifest_path)
    manifest["status"] = "content_ready"
    manifest.setdefault("artifacts", {}).update(
        {
            "production": "production/content.json",
            "social_posts": "social-posts.md",
            "card_copy": "card-copy.md",
            "reel_script": "reel-script.md",
        }
    )
    atomic_write(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"status": "content_ready", "article_dir": str(article_dir), "outputs": [str(path.relative_to(article_dir)) for path in outputs[:-1]]}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RuntimeError as error:
        print("content generation error: {}".format(error), file=sys.stderr)
        raise SystemExit(1)
