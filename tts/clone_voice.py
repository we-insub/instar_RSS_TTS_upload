#!/usr/bin/env python3
"""Generate Korean speech in the registered local voice.

Examples:
  .venv-qwen-tts/bin/python tts/clone_voice.py \
    --text '오늘의 여행 산업 뉴스를 전해드립니다.' \
    --output tts/output/demo.wav

  .venv-qwen-tts/bin/python tts/clone_voice.py \
    --input tts/scripts/news.txt --output-dir tts/output/news
"""

from __future__ import annotations

import argparse
from pathlib import Path

import soundfile as sf
import torch
from qwen_tts import Qwen3TTSModel


DEFAULT_MODEL = "Qwen/Qwen3-TTS-12Hz-0.6B-Base"
DEFAULT_REFERENCE = Path("voice_sample/cleaned/reference_60s_10s.wav")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Local Korean voice-clone TTS")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--text", help="One sentence or paragraph to synthesize")
    source.add_argument("--input", type=Path, help="UTF-8 text file; each nonempty line becomes one WAV")
    parser.add_argument("--output", type=Path, help="Output WAV path (required with --text)")
    parser.add_argument("--output-dir", type=Path, help="Output directory (required with --input)")
    parser.add_argument("--reference", type=Path, default=DEFAULT_REFERENCE, help="Clean voice reference WAV")
    parser.add_argument("--reference-text", help="Exact transcript of the reference; improves similarity when supplied")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--seed", type=int, default=20260717)
    return parser.parse_args()


def load_model(model_name: str) -> Qwen3TTSModel:
    device = "mps" if torch.backends.mps.is_available() else "cpu"
    # float16 generation on Apple MPS can yield invalid sampling probabilities.
    # Float32 is slower but stable on this machine and still fits the 0.6B model.
    dtype = torch.float32
    print(f"Loading {model_name} on {device} …", flush=True)
    return Qwen3TTSModel.from_pretrained(model_name, device_map=device, dtype=dtype)


def synthesize(model: Qwen3TTSModel, text: str, reference: Path, reference_text: str | None):
    kwargs = {
        "text": text,
        "language": "Korean",
        "ref_audio": str(reference),
        "x_vector_only_mode": reference_text is None,
        "do_sample": True,
    }
    if reference_text is not None:
        kwargs["ref_text"] = reference_text
    return model.generate_voice_clone(**kwargs)


def main() -> int:
    args = parse_args()
    if not args.reference.is_file():
        raise FileNotFoundError(f"Reference audio not found: {args.reference}")
    if args.text and args.output is None:
        raise ValueError("--output is required with --text")
    if args.input and args.output_dir is None:
        raise ValueError("--output-dir is required with --input")

    torch.manual_seed(args.seed)
    model = load_model(args.model)
    items = [args.text] if args.text else [line.strip() for line in args.input.read_text(encoding="utf-8").splitlines() if line.strip()]
    destinations = [args.output] if args.text else [args.output_dir / f"{number:02d}.wav" for number in range(1, len(items) + 1)]

    for text, destination in zip(items, destinations):
        destination.parent.mkdir(parents=True, exist_ok=True)
        print(f"Synthesizing: {text[:48]}", flush=True)
        wavs, sample_rate = synthesize(model, text, args.reference, args.reference_text)
        sf.write(destination, wavs[0], sample_rate)
        print(f"Saved: {destination}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
