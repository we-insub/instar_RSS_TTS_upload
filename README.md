# Skift 카드뉴스 수집 파이프라인

Skift RSS를 **후보 탐지용**으로 수집하고, 중복 URL을 SQLite로 막은 뒤 기사별 작업 패키지를 만드는 로컬 파이프라인입니다.

## 공개 템플릿 빠른 시작

이 저장소는 실행 코드와 디자인·문구 규칙만 공개한다. 개인 RSS 기록, 생성 결과, API 토큰, 본인 음성 파일은 Git에서 제외된다.

```bash
git clone https://github.com/we-insub/instar_RSS_TTS_upload.git
cd instar_RSS_TTS_upload

python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-core.txt

# 음성 복제를 쓸 때만 별도 환경에 설치
python3 -m venv .venv-qwen-tts
.venv-qwen-tts/bin/python -m pip install -r requirements-tts.txt
```

- 공통 실행 도구: Python 3.10 이상, FFmpeg, Google Chrome 또는 Chromium, Ollama(로컬 콘텐츠 생성 사용 시).
- 개인 음성: [voice_sample/README.md](voice_sample/README.md)를 따라 본인 소유 음성만 로컬에 등록한다.
- Instagram 자동 게시: `.env.example`을 복사해 로컬 `.env`에만 토큰을 저장하고, CDN/S3/R2 같은 공개 HTTPS 미디어 호스팅을 연결한다.

## 수집 정책

- RSS: `https://skift.com/feed/`
- 기본 범위: 최신 3페이지(페이지당 약 10개 항목)
- 중복 기준: WordPress GUID의 post ID 우선, canonical URL 보조
- 상태 DB: `data/skift/articles.sqlite3`
- 사람이 보기 위한 URL 목록: `data/skift/seen_urls.txt`
- 원문 사진·썸네일·스크린샷·본문은 내려받거나 카드에 재사용하지 않습니다.

## 수동 실행

```bash
python3 pipeline/collect_skift.py --pages 3 --force
```

처음 동작을 확인할 때는 아래처럼 1개만 생성할 수 있습니다.

```bash
python3 pipeline/collect_skift.py --pages 1 --limit 1 --force
```

네트워크·RSS만 확인하고 파일을 만들지 않으려면:

```bash
python3 pipeline/collect_skift.py --pages 1 --dry-run
```

## 기사별 저장 구조

```text
runs/skift/YYYY-MM-DD/
  YYYY-MM-DD--article-title--urlhash/
    source/article.json       # RSS 메타데이터와 원문 URL
    source/source.md          # 검토용 원문 메타데이터
    brief.md                  # 사실 검증·편집 판단
    korean-localization.md    # 영문 이해 → 자연스러운 한국어 편집 규칙
    card-news.md              # 고정 5장 카드뉴스 명세
    image-prompts.md          # 실사 이미지 공통 프롬프트
    reel-script.md            # TTS/자막용 5장 연동 대본 초안
    cards/card-data.json      # 카드 렌더링 데이터 슬롯
    images/                   # 생성/라이선스 이미지 저장 위치
    rendered/                 # 최종 카드 PNG 저장 위치
    publish/instagram/        # JPEG/MP4 게시 자산·승인·Meta 게시 상태 미러
    manifest.json             # 상태와 산출물 목록
```

기사 제목을 기준으로 폴더명을 만들되, 동명 기사·특수문자·너무 긴 제목 충돌을 막기 위해 발행일과 URL 해시를 함께 붙입니다.

## 영어 기사 한국어화 원칙

영문 기사를 문장·문단 순서대로 번역하지 않습니다. 먼저 기사 전체의 배경, 핵심 변화, 근거, 독자 관점의 의미를 파악하고, 검증된 사실만으로 자연스러운 한국어 문장과 문단 흐름을 새로 만듭니다. 기사별 `korean-localization.md`가 카드 문구, 릴스 TTS, 자막의 공통 편집 기준입니다.

## 5장 고정 카드 템플릿

`templates/neobrutalism-card-news-5.md`가 기준입니다.

1. 변화 훅
2. 실제로 무엇이 달라졌나
3. 근거 또는 핵심 사례
4. 여행자 관점의 의미
5. 결론·출처·다음 행동

각 카드는 인스타그램 피드용 `1080×1350 (4:5)` 캔버스를 거의 채우는 네오 브루탈리즘 템플릿을 사용합니다. 카드 외곽 여백은 드롭 섀도를 포함해 약 `20px`만 남기며, 사진 영역은 `1:1` 정사각형 패널입니다. 제목·설명은 최대 2줄로 제한해 카드 폭이나 사진 영역을 줄이지 않습니다.

## 카드 PNG 렌더링

기사 패키지의 `cards/card-data.json`에 각 카드의 `small_title`, `main_title`, `caption`을 채우고, 해당 `images/01-generated.png`~`05-generated.png`에 원본 생성 이미지를 넣은 뒤 실행합니다.

```bash
python3 pipeline/render_neobrutalism_cards.py \
  runs/skift/YYYY-MM-DD/YYYY-MM-DD--article-title--urlhash \
  --upload-date 2026.07.17
```

완성된 PNG 5장은 해당 패키지의 `rendered/`에 저장됩니다. 렌더러는 macOS의 Google Chrome 헤드리스 모드를 사용하며, 기존 네오 브루탈리즘 HTML 템플릿과 같은 구조를 적용합니다.

## Instagram 자동 게시 준비

`pipeline/publish_instagram.py`는 완성된 카드 5장과 릴스 MP4/MOV를 Instagram Content Publishing API에 게시하는 모듈이다. 실제 게시 전에는 카드 PNG를 JPEG로 변환하고, 생성된 `publish/instagram/` 디렉터리를 Meta가 접근할 수 있는 공개 HTTPS 저장소에 배포해야 한다. 저장소 업로드 자체는 선택한 S3/R2/CDN 공급자의 자격 증명이 필요하므로 이 프로젝트가 임의로 수행하지 않는다.

```bash
ARTICLE='runs/skift/YYYY-MM-DD/YYYY-MM-DD--article-title--urlhash'

python3 pipeline/publish_instagram.py prepare "$ARTICLE" \
  --media-base-url 'https://cdn.example.com/instagram/article-2026-07-17'

python3 pipeline/publish_instagram.py approve "$ARTICLE" \
  --kind carousel --confirm-approval

python3 pipeline/publish_instagram.py publish-carousel "$ARTICLE" --dry-run
```

승인은 `content_ready` 상태, 현재 카드/영상 해시, CDN의 실제 공개 파일을 묶어 기록한다. 캡션·이미지·URL·게시 설정이 바뀌면 다시 승인해야 한다. 토큰과 Instagram Professional Account ID를 환경변수로 설정한 뒤, 검토·승인된 패키지에만 `--confirm-publish`를 붙여 실제 캐러셀 또는 릴스를 게시한다. 같은 기사와 같은 형식은 SQLite 잠금과 상태 DB가 막아 중복 게시하지 않는다. 전체 설정·릴스·호스팅·토큰 갱신·재시도 방식은 [Instagram 자동 게시 운영 가이드](docs/instagram-automation.md)를 참고한다.

## 내 채널에 맞게 커스터마이징하기

이 저장소는 여행업계 뉴스를 기본값으로 사용한다. 하지만 RSS, 말투, 보이스, 카드 디자인, 해시태그를 바꾸면 다른 분야의 뉴스 채널에도 쓸 수 있다. **기사별 최종 기준 파일은 `production/content.json`**이며, 카드·TTS·릴스·게시 문구는 이 파일을 바탕으로 만든다.

### 1. 개인 RSS 설정

기본 RSS는 Skift이지만, 수집 명령에서 원하는 공개 RSS 주소를 바로 지정할 수 있다. RSS는 신뢰할 수 있고 게시 권한이 있는 출처만 등록한다.

```bash
python3 pipeline/collect_skift.py \
  --feed-url 'https://example.com/rss.xml' \
  --pages 3 \
  --force
```

- 수집 결과는 `runs/skift/YYYY-MM-DD/` 아래 기사별 패키지로 저장된다.
- 같은 URL은 `data/skift/articles.sqlite3`에서 중복을 막는다. 다른 채널을 완전히 분리하려면 저장소를 Fork하거나 별도 작업 폴더와 SQLite DB를 사용한다.
- 기본 RSS 주소만 바꾸고 싶다면 `pipeline/collect_skift.py`의 `DEFAULT_FEED_URL`을 수정할 수 있다.
- RSS 요약은 콘텐츠 생성의 사실 근거이며, 원문 문장·사진을 그대로 복사하거나 재사용하지 않는다.

### 2. 채널의 언어·톤·콘텐츠 범위 설정

| 바꾸는 대상 | 기준 파일 | 사용 방법 |
| --- | --- | --- |
| 자연스러운 한국어 편집 원칙 | `templates/korean-editorial-localization.md` | 존댓말/반말, 전문성, 금지 표현, 사실 확인 기준을 채널에 맞게 수정한다. 영문 어순을 따라 번역하지 않는 규칙은 유지한다. |
| 카드 5장 구성과 글자량 | `templates/neobrutalism-card-news-5.md` | 카드별 역할, H1/H2/H3 글자 수, 출처 표기 방식을 수정한다. |
| 릴스 구성 | `templates/reel-script-5-scenes.md` | 영상 길이, 훅의 성격, TTS 비중, 음악만 나오는 구간을 정한다. |
| 생성 모델 | `pipeline/generate_content_package.py` | 기본은 `qwen3:8b`이며, 실행 때 `--model`과 `--ollama-url`로 교체할 수 있다. |

콘텐츠를 다시 만들 때는 다음처럼 실행한다. 이미 사람이 다듬은 문구가 있다면 `--force`는 그 내용을 덮어쓰므로 사용하지 않는다.

```bash
ARTICLE='runs/skift/YYYY-MM-DD/YYYY-MM-DD--article-title--urlhash'
python3 pipeline/generate_content_package.py "$ARTICLE" --duration 45 --model qwen3:8b
```

생성 후에는 `production/content.json`의 아래 항목을 한 번에 검수한다.

- `video.tts_lines`: 실제로 읽을 문장만 넣는다. `다음 카드는`, Markdown 제목, 제작 메모처럼 시청자에게 말하면 어색한 문구는 넣지 않는다.
- `video.center_captions`: 상단 고정 자막 없이 중앙에 보일 짧은 훅·포인트만 넣는다.
- `cards`: 카드 5장의 `small_title`, `main_title`, `caption`, `image_anchor`를 확인한다.
- `social`: Instagram 캡션·해시태그·위치 태그와 YouTube 제목·설명을 확인한다. 기사에 직접 나온 장소가 없으면 위치 태그는 비워 둔다.

### 3. 본인 목소리 TTS 설정

음성 복제에는 **본인 소유 또는 명시적 사용 허락을 받은 목소리만** 사용한다. 음성 파일과 토큰은 공개 Git에 올리지 않는다.

1. 조용한 환경에서 10~60초 분량의 한국어 음성을 녹음한다. 기침·헛기침·큰 숨소리·배경 음악이 없는 WAV를 권장한다.
2. 깨끗한 참조 파일을 `voice_sample/cleaned/reference_60s_10s.wav`에 둔다. 다른 경로를 쓰려면 실행 때 `--reference`로 지정한다.
3. 기사 패키지의 `audio/tts-lines.txt`에는 한 줄당 한 TTS 구간만 넣는다. 줄 수는 `production/content.json`의 `video.tts_lines`와 같아야 한다.
4. Qwen TTS 환경에서 음성을 만든 뒤 릴스를 다시 렌더링한다.

```bash
ARTICLE='runs/skift/YYYY-MM-DD/YYYY-MM-DD--article-title--urlhash'

.venv-qwen-tts/bin/python tts/clone_voice.py \
  --input "$ARTICLE/audio/tts-lines.txt" \
  --output-dir "$ARTICLE/audio/tts" \
  --reference 'voice_sample/cleaned/reference_60s_10s.wav'

python3 pipeline/render_reel.py "$ARTICLE"
```

`audio/tts/01.wav`, `02.wav`처럼 순서대로 만들어지며, 릴스 렌더러가 각 음성을 지정된 시점에 배치한다. 발음이 뭉개지거나 기침·쇳소리가 크게 들리면 참조 음성을 더 깨끗한 파일로 교체하고 해당 구간만 다시 생성한다.

### 4. 이미지·카드·릴스 디자인 설정

각 기사에서 이미지와 카드 문구를 바꾼 뒤 아래 순서로 렌더링한다.

```bash
ARTICLE='runs/skift/YYYY-MM-DD/YYYY-MM-DD--article-title--urlhash'

# images/01-generated.png ~ 05-generated.png를 준비한 뒤
python3 pipeline/render_neobrutalism_cards.py "$ARTICLE" --upload-date 2026.07.17
python3 pipeline/render_reel.py "$ARTICLE"
```

- 카드: `1080×1350 (4:5)` PNG 5장. 카드 문구는 `cards/card-data.json`에서 바꾼다.
- 릴스: `1080×1920`, 30~59초 MP4. 중앙 자막은 `production/content.json`의 `video.center_captions`에서 바꾼다.
- 이미지: `images/01-generated.png`부터 `05-generated.png`까지 넣는다. 사진 안에는 글자·로고·워터마크를 넣지 않으며, 세로 크롭 뒤에도 핵심 피사체가 잘리지 않도록 중앙 안전영역을 남긴다.
- 카드 레이아웃과 색·테두리·그림자·폰트는 `pipeline/render_neobrutalism_cards.py`, 릴스 자막 박스·폰트·BGM 볼륨은 `pipeline/render_reel.py`에서 조정한다. 수정 후에는 카드 5장과 영상의 중간 프레임을 모두 미리 확인한다.

### 5. Instagram API 개인 설정 및 게시

Meta API 자동 게시에는 Instagram Professional 계정, `instagram_business_content_publish` 권한, 공개 HTTPS 미디어 호스팅, 아래 환경변수가 필요하다. 실제 토큰은 `.env` 또는 비밀 관리 도구에만 보관하고 Git에 올리지 않는다.

```bash
cp .env.example .env

# .env에만 개인 값을 입력
META_IG_ACCESS_TOKEN='...'
META_IG_USER_ID='...'
META_IG_API_VERSION='v25.0'
```

렌더 결과를 CDN/S3/R2 등 공개 HTTPS 경로에 배포한 뒤, 카드와 릴스를 각각 준비·승인·게시한다.

```bash
ARTICLE='runs/skift/YYYY-MM-DD/YYYY-MM-DD--article-title--urlhash'
MEDIA_URL='https://cdn.example.com/instagram/my-channel/article-2026-07-17'

python3 pipeline/publish_instagram.py prepare "$ARTICLE" \
  --media-base-url "$MEDIA_URL" \
  --reel-source "$ARTICLE/video/reel.mp4"

python3 pipeline/publish_instagram.py approve "$ARTICLE" --kind carousel --confirm-approval
python3 pipeline/publish_instagram.py approve "$ARTICLE" --kind reel --share-to-feed --confirm-approval

python3 pipeline/publish_instagram.py publish-carousel "$ARTICLE" --confirm-publish
python3 pipeline/publish_instagram.py publish-reel "$ARTICLE" --share-to-feed --confirm-publish
```

- AI 생성 이미지·영상이면 기본값인 AI 생성 표시를 유지한다.
- 이 저장소의 API 자동 게시기는 현재 Instagram 캐러셀·릴스를 지원한다. YouTube Shorts 자동 게시기는 별도 YouTube Data API 모듈을 추가한 뒤 사용한다.
- 게시 전에 `--dry-run`과 `status`로 자산·캡션·중복 게시 상태를 확인한다.

### 6. Codex·Claude·Kimi 등 개발 에이전트에 전달할 작업 규칙

다른 개발 에이전트에게 이 저장소를 수정하게 할 때는 아래 조건을 함께 전달한다.

```text
이 프로젝트는 RSS → 자연스러운 한국어 콘텐츠 패키지 → 실사 이미지 5장 →
카드뉴스 5장 + 30~59초 세로 릴스 → API 게시 파이프라인이다.

production/content.json을 모든 문구의 단일 기준으로 유지한다.
영문 기사를 직역하지 말고, 확인된 사실만 자연스러운 한국어로 재서술한다.
영상에는 상단 고정 자막을 쓰지 않고 중앙 훅·포인트 자막만 사용한다.
사진에는 글자·로고·워터마크를 생성하지 않는다.
사용자별 RSS·브랜드·음성·토큰·출처는 코드에 하드코딩하지 않고 설정 또는 비밀 환경변수로 분리한다.
개인 음성 샘플과 API 토큰은 Git에 커밋하지 않는다.
```

## 라이선스

이 템플릿은 [MIT 라이선스](LICENSE)로 제공한다. 단, RSS 원문·브랜드 자산·음성 샘플·게시물에 대한 권리는 각 권리자와 사용자에게 있으며, 공개 저장소에 포함하지 않는다.
