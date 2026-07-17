# 기사 기반 실사 이미지 공통 프롬프트

아래 프롬프트는 카드별 이미지 생성 직전에 쓴다. `{{...}}`를 카드별 값으로 바꾸고, 결과 사진에는 글자를 생성하지 않는다.

```text
Use case: photorealistic-natural
Asset type: Instagram 4:5 photo-news card background.
The final embedded photo panel is a square 1:1 crop.

Create one original photorealistic editorial image based on the article facts below.

ARTICLE TITLE:
{{original_article_title}}

RSS SUMMARY FOR CANDIDATE REVIEW ONLY:
{{rss_summary}}

VERIFIED FACTS FOR THIS CARD:
{{verified_facts_for_this_card}}

CARD ROLE:
{{card_role}}

CARD MESSAGE:
{{card_message}}

First identify the article's true visual anchor: place, event, people, object,
animal, action, consequence, or atmosphere. Choose a scene that genuinely
belongs to this article. Do not choose a generic travel-lifestyle image merely
because the topic is travel.

Visual realism lock:
Create highly realistic real-camera editorial documentary photography, not
illustration, stock-photo posing, or glossy advertising. Use believable natural
lighting, physically accurate materials, subtle imperfections, realistic
environment texture, and a plausible camera position.

Depth lock:
Create a clear three-layer composition: a naturally blurred nearby foreground
element; the article's main subject/action in the middle ground; and a credible
location with atmospheric depth behind it.

Camera lock:
Choose 24–35mm for a place/vehicle/landscape, 35–50mm for a documentary moment,
and 50–85mm only when a subject needs focus. Use natural depth of field and
realistic perspective.

Composition lock:
Generate a portrait source image that can safely crop to a square 1:1 panel.
Keep the main visual anchor inside the central 70% of the frame; do not
place essential details at the extreme top or bottom where the final crop can
remove them. Reserve the upper-left 15% as simple space for the date badge. Do
not create any text, caption, logo, or watermark in the image.

Authenticity rules:
Use anonymous adults only if people are necessary to the article scene. Include
objects or animals only if they naturally belong in the article. Do not recreate
the source photograph, use publisher branding, depict a real person, invent a
dramatic event, or make a synthetic photo look like verified breaking-news
evidence.
```

## 카드 역할 값

- `change_hook`: 기사 핵심 변화가 한눈에 보이는 넓은 장면
- `what_changed`: 변화가 실제로 발생하는 과정
- `evidence_or_case`: 수치 또는 사례와 연결된 관찰 장면
- `reader_relevance`: 독자가 판단하는 순간
- `takeaway_and_source`: 차분한 결론 장면, 중복 구도 금지
