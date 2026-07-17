"""Render a three-slide Korean Instagram carousel from original visual assets.

The copy is an original summary of a Skift-sponsored article.  It intentionally
does not reuse the publisher's photographs, logo, or article text.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps


ROOT = Path(__file__).resolve().parents[1]
ASSET_DIR = ROOT / "output" / "imagegen" / "luxury-travel-cardnews"
OUT_DIR = ROOT / "output" / "cardnews" / "luxury-travel-signal"

WIDTH, HEIGHT = 1080, 1350
FONT_PATH = "/System/Library/Fonts/AppleSDGothicNeo.ttc"
FONT_INDEX = {"regular": 0, "medium": 2, "semibold": 4, "bold": 6, "extra": 16}

WHITE = (255, 255, 251)
INK = (18, 23, 28)
MUTED = (210, 218, 216)
YELLOW = (255, 210, 80)
TEAL = (63, 202, 190)


def font(size: int, weight: str = "regular") -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONT_PATH, size=size, index=FONT_INDEX[weight])


def fit_background(filename: str, centering: tuple[float, float]) -> Image.Image:
    image = Image.open(ASSET_DIR / filename).convert("RGB")
    return ImageOps.fit(image, (WIDTH, HEIGHT), method=Image.Resampling.LANCZOS, centering=centering).convert("RGBA")


def vertical_tint(
    image: Image.Image,
    top_alpha: int,
    bottom_alpha: int,
    color: tuple[int, int, int] = (4, 11, 15),
) -> None:
    overlay = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    pixels = overlay.load()
    for y in range(HEIGHT):
        alpha = int(top_alpha + (bottom_alpha - top_alpha) * y / (HEIGHT - 1))
        for x in range(WIDTH):
            pixels[x, y] = (*color, alpha)
    image.alpha_composite(overlay)


def rounded_panel(
    image: Image.Image,
    box: tuple[int, int, int, int],
    fill: tuple[int, int, int, int],
    radius: int = 36,
    outline: tuple[int, int, int, int] | None = None,
    width: int = 1,
) -> None:
    panel = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(panel)
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)
    image.alpha_composite(panel)


def text(
    image: Image.Image,
    position: tuple[int, int],
    value: str,
    size: int,
    fill: tuple[int, int, int] | tuple[int, int, int, int],
    weight: str = "regular",
    spacing: int = 10,
    stroke_width: int = 0,
    stroke_fill: tuple[int, int, int] | None = None,
) -> None:
    ImageDraw.Draw(image).multiline_text(
        position,
        value,
        font=font(size, weight),
        fill=fill,
        spacing=spacing,
        stroke_width=stroke_width,
        stroke_fill=stroke_fill,
    )


def top_label(image: Image.Image, number: str, label: str) -> None:
    rounded_panel(image, (70, 66, 258, 116), (255, 255, 255, 220), 24)
    text(image, (91, 78), number, 20, INK, "bold")
    text(image, (70, 145), label, 22, WHITE, "medium")


def footer(image: Image.Image, value: str, dark: bool = False) -> None:
    fill = (52, 58, 63) if dark else (232, 237, 236)
    text(image, (70, 1280), value, 19, fill, "regular", spacing=4)


def card_01() -> Image.Image:
    image = fit_background("01-nighttime-city-moment.png", (0.52, 0.45))
    vertical_tint(image, 170, 105)
    top_label(image, "01", "TRAVEL SIGNAL")

    rounded_panel(image, (54, 244, 864, 650), (5, 11, 14, 172), 42)
    text(image, (88, 285), "럭셔리 여행의 기준,\n‘얼마나 비싼가’에서\n‘얼마나 깊이 남는가’로", 69, WHITE, "extra", 14)
    text(image, (91, 545), "화려한 소비보다\n현지에서만 만날 수 있는 경험이 중요해지고 있습니다.", 30, (237, 241, 239), "medium", 11)

    rounded_panel(image, (70, 1047, 830, 1160), (255, 210, 80, 235), 28)
    text(image, (99, 1071), "더 많이 누리는 여행보다, 더 깊이 연결되는 여행", 27, INK, "bold")
    footer(image, "출처: Skift × Lindblad Expeditions 스폰서드 콘텐츠 · 2026.07")
    return image


def card_02() -> Image.Image:
    image = fit_background("02-slow-train-journey.png", (0.56, 0.48))
    vertical_tint(image, 88, 175)
    top_label(image, "02", "WHAT CHANGED")

    rounded_panel(image, (54, 376, 1026, 1118), (7, 18, 22, 202), 44)
    text(image, (89, 425), "‘럭셔리’의 핵심은\n진짜 문화 경험", 71, WHITE, "extra", 15)
    text(image, (91, 647), "기사에 인용된 Skift Research에 따르면,\n고소득 여행자 절반 이상은\n진정성 있는 문화 경험을 럭셔리의\n주요 기준으로 봅니다.", 34, WHITE, "medium", 14)
    rounded_panel(image, (87, 919, 938, 1048), (63, 202, 190, 228), 30)
    text(image, (119, 946), "숙소 등급보다 현지 이해 · 전문성 · 발견의 순간", 28, INK, "bold")
    footer(image, "※ 기사에 인용된 리서치 기준이며, 수치는 독립 확인이 필요합니다.")
    return image


def card_03() -> Image.Image:
    image = fit_background("03-european-discovery-path.png", (0.51, 0.42))
    vertical_tint(image, 85, 178, (20, 26, 24))
    top_label(image, "03", "PLAN YOUR TRIP")

    rounded_panel(image, (54, 240, 1026, 1169), (255, 253, 246, 236), 46)
    text(image, (91, 291), "여행을 고를 때\n이 3가지를 보세요", 68, INK, "extra", 14)

    checks = [
        "01   현지의 문화·자연을\n      깊이 만나는 경험인가?",
        "02   운영사와 가이드의\n      전문성을 확인했는가?",
        "03   자연·지역사회에 미칠\n      영향도 살폈는가?",
    ]
    y = 540
    for item in checks:
        rounded_panel(image, (88, y, 950, y + 138), (236, 241, 236, 240), 28)
        text(image, (119, y + 24), item, 31, INK, "semibold", 8)
        y += 157

    text(image, (91, 1053), "기사의 사례·수치는 브랜드 협업 콘텐츠에 기반합니다.\n예약·공유 전 공식 정보와 독립 자료를 다시 확인하세요.", 22, (71, 77, 75), "regular", 6)
    footer(image, "출처: Skift × Lindblad Expeditions 스폰서드 콘텐츠", dark=False)
    return image


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    outputs = [
        ("01-luxury-travel-shift.png", card_01()),
        ("02-authentic-experience-signal.png", card_02()),
        ("03-travel-planning-checklist.png", card_03()),
    ]
    for filename, image in outputs:
        image.convert("RGB").save(OUT_DIR / filename, quality=96)
        print(OUT_DIR / filename)


if __name__ == "__main__":
    main()
