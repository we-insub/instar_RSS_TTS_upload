# Instagram 자동 게시 운영 가이드

이 프로젝트의 Instagram 게시기는 **Instagram 로그인을 통한 Instagram API**를 사용한다. Skift RSS 수집기와는 분리되어 있으며, 검증·자연스러운 한국어 편집·카드 렌더링이 끝난 패키지만 게시한다.

이 모듈은 Meta API 게시와 안전 검증을 담당한다. **S3/R2/CDN으로 파일을 배포하는 작업과 스케줄러 등록은 저장소 업체의 자격 증명이 없으므로 포함하지 않는다.** 대신 게시 직전에 공개 URL의 MIME 타입과 SHA-256을 직접 내려받아 확인한다. 따라서 잘못된 CDN 경로나 이전 카드 파일을 Meta에 보내지 않는다.

공식 기준:

- [Instagram 앱 설정](https://developers.facebook.com/documentation/instagram-platform/create-an-instagram-app)
- [콘텐츠 게시 API](https://developers.facebook.com/documentation/instagram-platform/content-publishing)

## Meta 쪽 사전 조건

1. 업로드 대상 Instagram 계정을 비즈니스 또는 크리에이터 계정으로 전환한다.
2. Meta 개발자 대시보드에서 `Instagram에서 메시지 및 콘텐츠 관리` 이용 사례를 추가한다.
3. `Instagram 로그인이 포함된 API 설정`을 선택한다. 이 프로젝트는 Facebook 페이지가 필수인 Facebook 로그인 방식이 아니라 이 경로를 기준으로 한다.
4. 최소 권한으로 `instagram_business_basic`, `instagram_business_content_publish`를 설정한다.
5. `액세스 토큰 생성 → 계정 추가`로 업로드 대상 계정을 연결한다.

개발 모드에서는 앱 역할을 가진 본인 계정으로 먼저 테스트한다. 다른 계정이나 고객 계정을 연결하는 서비스로 확장할 때는 Meta의 Advanced Access·앱 검수 요구 사항을 별도로 충족해야 한다. 계정 설정에 따라 Page Publishing Authorization(PPA), 연결된 Facebook Page의 2단계 인증 같은 조건이 API 요청을 막을 수 있으므로 실제 계정으로 `content_publishing_limit` 호출부터 확인한다.

## 비밀 값과 토큰 갱신

토큰은 패키지 JSON, SQLite, Git, `list.txt`에 기록하지 않는다. 로컬 셸 또는 비밀 관리 도구에서만 설정한다.

```bash
export META_IG_ACCESS_TOKEN='발급받은_Instagram_사용자_토큰'
export META_IG_USER_ID='Instagram_Professional_Account_ID'
export META_IG_API_VERSION='v25.0'
```

Instagram Login 장기 토큰도 만료된다(통상 60일). 만료 전에 비밀 관리 도구의 갱신 작업으로 `/refresh_access_token`을 호출해 값을 교체해야 한다. 아래 명령은 새 토큰을 패키지에 저장하지 않고, **명시적으로 요청했을 때만** 셸 export 문을 출력한다. 터미널 기록이나 로그에 토큰이 남을 수 있으므로 비밀 관리 작업에서만 사용한다.

```bash
python3 pipeline/publish_instagram.py refresh-token --emit-shell
```

`.env.example`은 키 이름만 보여 주는 예시다. 실제 `.env` 파일은 저장소에 넣지 않는다.

## 미디어 호스팅과 규격

Meta는 로컬 파일을 받을 수 없다. `publish/instagram/` 디렉터리를 S3, Cloudflare R2, CDN, 공개 웹 서버 등 사용 중인 저장소에 배포해야 한다. `--media-base-url`은 배포된 `publish/instagram/` 디렉터리의 URL이다.

예를 들어 아래 URL을 설정했다면 다음 파일이 공개 HTTPS에서 실제로 내려와야 한다.

```text
https://cdn.example.com/instagram/article-2026-07-17/carousel/01.jpg
...
https://cdn.example.com/instagram/article-2026-07-17/carousel/05.jpg
https://cdn.example.com/instagram/article-2026-07-17/reel/reel.mp4
```

게시기는 다음을 검사한다.

- 카드: JPEG, `1080×1350`, RGB/sRGB 호환, 파일당 8 MB 이하
- 릴스: 로컬 MP4/MOV, fast-start(`moov` atom 선행), H.264/HEVC 비디오, AAC 오디오, 23–60 fps, 최대 1920px, 3초–15분, 300 MB 이하
- CDN: HTTPS만 허용하며 리디렉션도 HTTPS여야 한다. 실제 `Content-Type`, HTTP 200, 파일 크기, 다운로드 SHA-256이 `assets.json`과 일치해야 한다.

## 캐러셀 게시 흐름

`rendered/01-neobrutalism-card.png`부터 `05-neobrutalism-card.png`까지 준비된 뒤 실행한다.

```bash
ARTICLE='runs/skift/YYYY-MM-DD/YYYY-MM-DD--article-title--urlhash'

python3 pipeline/publish_instagram.py prepare "$ARTICLE" \
  --media-base-url 'https://cdn.example.com/instagram/article-2026-07-17'
```

`prepare`는 매번 현재 렌더 PNG에서 `publish/instagram/carousel/01.jpg`~`05.jpg`를 새로 만들고 `assets.json`에 원본·JPEG 해시를 저장한다. PNG를 수정한 뒤 이전 JPEG를 재사용하는 경우는 없다.

그 다음 `publish/instagram/` 전체를 선택한 저장소에 배포한다. 배포가 끝나면, 사람이 카드 문구·캡션·해시가 맞는지 검토하고 아래처럼 승인한다.

```bash
python3 pipeline/publish_instagram.py approve "$ARTICLE" \
  --kind carousel \
  --confirm-approval
```

승인은 `production/content.json`의 `content_ready`, 로컬 렌더·JPEG 해시, CDN 공개 파일을 확인하고 `publish/instagram/approval.json`을 쓴다. 캡션, 카드 바이트, 공개 URL, AI 표시 설정이 하나라도 바뀌면 이 승인은 자동으로 무효가 된다.

API 호출 없이 현재 승인 상태를 확인하려면:

```bash
python3 pipeline/publish_instagram.py publish-carousel "$ARTICLE" --dry-run
```

실제 게시에는 명시적 확인이 필요하다.

```bash
python3 pipeline/publish_instagram.py publish-carousel "$ARTICLE" --confirm-publish
```

게시기는 카드 5개를 각각 컨테이너로 만든 뒤 부모 캐러셀을 만들고 `FINISHED` 상태를 확인해 게시한다. AI 생성 카드인 경우 부모 캐러셀에만 `is_ai_generated=true`을 보낸다.

## 릴스 게시 흐름

영상 편집/TTS 단계에서 만든 MP4 또는 MOV를 패키지 안에 준비한다. 실게시·승인을 위해서는 원본 로컬 파일이 필요하다. URL만 있는 릴스는 해시를 보장할 수 없으므로 승인하지 않는다.

```bash
python3 pipeline/publish_instagram.py prepare "$ARTICLE" \
  --media-base-url 'https://cdn.example.com/instagram/article-2026-07-17' \
  --reel-source "$ARTICLE/video/reel.mp4"
```

CDN 배포 후 피드 공유 여부까지 포함해 승인한다. 게시 시에도 같은 옵션을 사용해야 한다.

```bash
python3 pipeline/publish_instagram.py approve "$ARTICLE" \
  --kind reel --share-to-feed --confirm-approval

python3 pipeline/publish_instagram.py publish-reel "$ARTICLE" --dry-run
python3 pipeline/publish_instagram.py publish-reel "$ARTICLE" \
  --share-to-feed --confirm-publish
```

Instagram 로그인 방식에서는 릴스도 공개 HTTPS `video_url`로 전달한다. Facebook 로그인 전용 resumable upload(`rupload.facebook.com`)는 이 흐름에 넣지 않는다.

## 중복·실패·제한 처리

- 권위 있는 상태 저장소: `data/skift/articles.sqlite3`
- 같은 기사와 같은 형식(캐러셀/릴스)은 한 번만 게시할 수 있다.
- `publish/instagram/publish.json`은 사람이 확인하기 위한 미러이며 SQLite가 실제 기준이다.
- 게시 작업은 SQLite 임대 잠금으로 한 프로세스만 Meta 컨테이너를 만들 수 있다. 다른 실행은 기다리거나 실패 상태를 덮어쓰지 않는다.
- 컨테이너 ID는 생성 직후 저장한다. 재실행 시 기존 컨테이너 상태를 우선 확인한다.
- `media_publish` 요청 뒤 네트워크가 끊기면 `publish_uncertain`으로 남기고 자동 재게시하지 않는다.
- 게시 성공 후에는 Meta media ID와 가능한 경우 permalink를 저장한다. permalink 조회가 잠시 실패해도 게시 상태는 `published`로 유지한다.
- `GET /{IG_ID}/content_publishing_limit`를 실제 컨테이너 생성 전에 조회한다. Meta가 돌려주는 현재 24시간 한도(문서상 기본 50)를 사용하며, 고정 숫자로 가정하지 않는다.
- 컨테이너 상태는 1분 간격, 기본 최대 5분 동안 확인한다. `ERROR` 또는 `EXPIRED` 컨테이너는 재사용하지 않는다.

루트 컨테이너가 아직 만들어지지 않은 `error` 작업만 초기화할 수 있다.

```bash
python3 pipeline/publish_instagram.py reset "$ARTICLE" \
  --kind carousel \
  --confirm-reset
```

루트 컨테이너가 있거나 `publish_requested`, `publish_uncertain`, `published`인 상태는 자동 초기화하지 않는다. Meta/Instagram에서 실제 공개 여부를 확인한 뒤 수동으로 해결해야 한다. 이 제한은 같은 콘텐츠가 두 번 게시되는 것을 막기 위한 것이다.

자동 스케줄러를 연결할 때는 `content_ready → 카드 렌더 완료 → prepare → CDN 배포 → approve → publish` 상태를 통과한 패키지만 실행해야 한다. 승인 없이 모든 새 RSS 기사를 바로 공개 게시하도록 연결하지 않는다.
