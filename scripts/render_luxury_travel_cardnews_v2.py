"""Render the article-matched v2 carousel using original generated polar visuals."""

from pathlib import Path

import render_luxury_travel_cardnews as base


base.ASSET_DIR = base.ROOT / "output" / "imagegen" / "luxury-travel-cardnews-v2"
OUT_DIR = base.ROOT / "output" / "cardnews" / "luxury-travel-signal-v2"


def card_01():
    image = base.fit_background("01-expedition-ship-polar-blue-hour.png", (0.52, 0.48))
    base.vertical_tint(image, 112, 118)
    base.top_label(image, "01", "TRAVEL SIGNAL")

    base.rounded_panel(image, (54, 246, 904, 664), (3, 11, 18, 166), 42)
    base.text(
        image,
        (89, 285),
        "럭셔리 여행의 기준,\n‘얼마나 비싼가’보다\n‘얼마나 깊이 만나는가’",
        61,
        base.WHITE,
        "extra",
        14,
    )
    base.text(
        image,
        (91, 555),
        "기사의 핵심은 화려한 소비보다\n탐험·발견·현지와의 연결입니다.",
        30,
        (237, 241, 239),
        "medium",
        10,
    )
    base.rounded_panel(image, (70, 1054, 875, 1165), (255, 210, 80, 235), 28)
    base.text(image, (100, 1080), "목적지는 같아도, 경험의 깊이가 달라집니다", 27, base.INK, "bold")
    base.footer(image, "출처: Skift × Lindblad Expeditions 스폰서드 콘텐츠", dark=False)
    return image


def card_02():
    image = base.fit_background("02-naturalist-observation-lounge.png", (0.54, 0.49))
    base.vertical_tint(image, 35, 130)
    base.top_label(image, "02", "WHAT CHANGED")

    # The narrow left panel deliberately keeps the guide and traveler visible.
    base.rounded_panel(image, (54, 360, 735, 1118), (4, 14, 18, 194), 42)
    base.text(image, (89, 410), "‘럭셔리’의 핵심은\n진짜 문화 경험", 61, base.WHITE, "extra", 14)
    base.text(
        image,
        (91, 620),
        "기사에 인용된 Skift Research에 따르면,\n고소득 여행자 절반 이상은\n진정성 있는 문화 경험을\n럭셔리의 주요 기준으로 봅니다.",
        30,
        base.WHITE,
        "medium",
        12,
    )
    base.rounded_panel(image, (87, 930, 700, 1045), (63, 202, 190, 230), 28)
    base.text(image, (117, 958), "현지 이해 · 전문성 · 발견의 순간", 25, base.INK, "bold")
    base.footer(image, "※ 기사에 인용된 리서치이며, 수치는 독립 확인이 필요합니다.", dark=False)
    return image


def card_03():
    image = base.fit_background("03-guided-penguin-shore.png", (0.51, 0.46))
    base.vertical_tint(image, 80, 116, (10, 17, 20))
    base.top_label(image, "03", "TRAVEL CHECK")

    base.rounded_panel(image, (54, 248, 816, 800), (3, 12, 17, 166), 42)
    base.text(image, (89, 290), "여행을 고를 때\n이 3가지를 보세요", 58, base.WHITE, "extra", 13)

    rows = [
        "01   현지의 문화·자연을\n      깊이 만나는 경험인가?",
        "02   운영사와 가이드의\n      전문성을 확인했는가?",
        "03   자연·지역사회에 미칠\n      영향도 살폈는가?",
    ]
    y = 526
    for row in rows:
        base.rounded_panel(image, (87, y, 733, y + 102), (255, 255, 251, 226), 24)
        base.text(image, (112, y + 17), row, 24, base.INK, "semibold", 5)
        y += 116

    base.rounded_panel(image, (70, 1057, 950, 1170), (255, 255, 251, 220), 28)
    base.text(
        image,
        (98, 1081),
        "브랜드 협업 콘텐츠의 사례·수치입니다.\n예약 전 공식 정보와 독립 자료를 확인하세요.",
        21,
        (53, 60, 58),
        "regular",
        5,
    )
    base.footer(image, "출처: Skift × Lindblad Expeditions 스폰서드 콘텐츠", dark=False)
    return image


def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    outputs = [
        ("01-expedition-travel-shift.png", card_01()),
        ("02-authentic-experience-signal.png", card_02()),
        ("03-responsible-expedition-checklist.png", card_03()),
    ]
    for filename, image in outputs:
        image.convert("RGB").save(OUT_DIR / filename, quality=96)
        print(OUT_DIR / filename)


if __name__ == "__main__":
    main()
