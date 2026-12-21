# travel-prep-sample

휴대폰용 여행 일정 앱(정적 페이지 한 장)입니다. 기본 샘플 없이 **빈 내 여행**으로 시작하고, 표지에서 `여행 시작`을 누르면 [여행 일정 · 가는 곳 · 여행 스케줄 등록] 창이 바로 열립니다.

- 라이브: https://sungtae2216.github.io/egen-teto-test/travel-prep-sample/
- **표지(처음 접속)**: 배지 `NEW TRIP`, 제목 `나만의 여행 플래너 · 어디로 떠나시나요?`, 도트 캐릭터 선택 패널(`남성/여성`, `어린이/20대/30·40대/50대+`, `랜덤 뽑기`), `여행 시작 →`. 여행을 등록하면 배지가 `D-day`로, 기간·제목·지역·스테이지/일정 수가 그 여행 정보로 바뀌고 버튼은 `이어서 하기 →`가 됩니다.
- **여행 일정 · 가는 곳 · 여행 스케줄 등록 창**: `여행 시작`을 누르면 바로 열리고, 여행을 등록한 뒤에도 상단 파란 `+` 버튼으로 언제든 다시 열 수 있습니다.
  1. **여행 일정**: 여행 제목, 출발일·귀국일(`date`)을 고르면 날짜에 맞춰 `DAY 1, DAY 2…` 탭이 자동으로 만들어집니다(최대 31일, 기존 DAY의 스케줄은 유지). 아래 **여행 인원수 · 유형**(`혼자` 1명 / `커플/둘` 2명 / `가족` 4명 / `친구` 3명 / `단체` 10명 기본, `-`/`+`·숫자 직접 입력 1~99명)을 고르면 표지 요약 배지와 상단 헤더(`제주도 2박 3일 · 제주도 · 가족 4명`)에 표시되고 저장됩니다.
  2. **가는 곳(여행지)**: 여행지 검색(OpenStreetMap Nominatim, 예: `제주`, `부산`, `도쿄`), 빠른 선택 칩(`제주도/부산/서울/강원도/도쿄/오사카/다낭/파리`), 직접 입력(이름·중심 위경도). 고르면 여행 지역명과 중심 좌표가 저장되고 지도 중심이 그 곳으로 바로 이동합니다.
  3. **여행 스케줄 등록**: DAY 선택 + 카테고리 칩(`숙소/맛집/명소/일정/항공/쇼핑/교통`) + 장소 검색(Nominatim) 또는 직접 입력 + 시간·메모 → 스케줄 목록에 바로 추가. 창 안 목록에서 `위로/아래로/삭제`로 정리하고, `지도에서 일정 보기`를 누르면 등록한 여행지 지도와 핀·도트 캐릭터·일정 카드(네이버 정보·네이버 지도·카카오맵·구글 지도 링크)가 바로 나타납니다.
     - **📷 계획표 사진으로 자동 입력 (v6)**: 이 창 안 버튼, 메인 화면 빠른 등록 영역, `일정 추가` 편집 창에서 열 수 있습니다. `<input type="file" accept="image/*">`로 사진·스크린샷을 고르면 **Tesseract.js 5(kor+eng)**가 브라우저 안에서만 무료로 글자를 읽고(`사진에서 글자 읽는 중… 62%` 진행률 막대), 줄마다 `DAY 1`/`Day2`/`1일차`/`12/26`/`12월 26일`/`2026-12-26`/`2026.12.26` 날짜 패턴으로 DAY를 나눠 시간(`09:00`, `오후 2시 30분` 등)·장소·카테고리(숙소/식당/공항/쇼핑/교통 등)를 분류합니다. 결과는 날짜별 카드 미리보기로 보여 주며 DAY·시간·이름·카테고리 수정, 위로/아래로/삭제, 체크 선택이 되고, `인식 결과 텍스트 수정` 접기 칸에서 OCR 원문을 고쳐 `이 텍스트로 다시 정리`할 수 있습니다. `장소 좌표 자동 찾기`는 Nominatim으로 한 번에 최대 8곳씩 1.1초 간격으로 찾고, 못 찾은 곳은 좌표 없이도 저장됩니다. `선택 일정 일괄 등록`을 누르면 날짜에 맞춰 DAY 탭(날짜 포함)과 일정이 순서대로 등록되고 제목이 비어 있으면 자동으로 채워집니다.
- **캐릭터 이름/아이디 지우기 (v6)**: 캐릭터 설정 모달과 지도 위 `닉네임 · ○○○` 편집 창 양쪽에서 이름을 저장·`비워 두기`(빈 이름을 ‘이름 없음’으로 유지)·`이름 지우기`(`localStorage`의 `live-nick` 키 제거)할 수 있고, 캐릭터 모달에는 `캐릭터 초기화`(성별·나이대·도트 기본값으로 되돌리고 `character` 키 제거) 버튼이 있습니다. 이름이 비어 있어도 더 이상 `여행자####`을 강제로 만들지 않으며, 실시간 위치 공유 시 Firebase 규칙(`nick` 문자열 필수)을 통과하도록 내부 전송값만 `익명`으로 보냅니다.
- **기존 기능 유지**
  - **내 도트 캐릭터**: 표지·상단 캐릭터 버튼에서 성별·나이대·랜덤 뽑기 → 20×20 도트(픽셀) 사람 캐릭터(머리·안경·수염·볼터치·상의·하의·신발·배낭/캐리어)가 새로 만들어져 표지·상단 아바타·지도 위 이동 캐릭터에 똑같이 반영됩니다. (`shape-rendering="crispEdges"`, 자체 SVG)
  - **검색해서 바로 등록**: 상단 `+ 여행지·숙소·맛집·명소 검색 등록`과 카테고리 칩으로 지금 DAY 일정 끝에 바로 추가. 검색이 안 되면 `직접 입력해서 등록`.
  - **일정 정리**: 각 DAY 아래 `+ 일정 추가`·`편집`(위로/아래로/수정/삭제)·`DAY 설정`, 맨 아래 `+ DAY 추가`. 오른쪽 위 ⚙ `여행 설정`에서 제목·부제·지역·기간 수정, `새 여행으로 비우기`.
  - **예약 체크리스트**(오른쪽 위 `예약 n/n`): 체크, 예약 추가·수정·삭제.
  - 지도(Leaflet 1.9.4 + OpenStreetMap): 핀·이동 선·거리 라벨·캐릭터 이동·전체 화면, 스테이지 진행(‹ / 다음 / ▶ 자동 재생).
  - **지도 링크**: 일정 상세 카드에 `네이버 정보`(`https://search.naver.com/search.naver?query=…`), `네이버 지도`(`https://map.naver.com/p/search/…`), `카카오맵`(`https://map.kakao.com/link/search/…`), 보조로 `구글 지도`(`target="_blank" rel="noopener noreferrer"`). 검색어는 `장소 제목 + 지역`.
- **같은 지역 실시간 위치 공유 (Firebase Realtime Database)**: 지도 왼쪽 위 `📍 위치 공유` 버튼으로 내 위치 공유를 켜고 끌 수 있습니다. 같은 지역 배지(`같은 지역 2명`)와 닉네임(탭해서 수정, 비워 두면 `이름 없음` 표시·전송값은 `익명`)이 함께 표시됩니다.
  - `ON`: `navigator.geolocation.watchPosition`으로 위치를 받아 Firebase RTDB `/travel-prep-live/{지역키}/{세션}.json`에 `nick, lat, lng, gender, age, seed, updatedAt`을 저장합니다(이동 시·5초마다). 지역키는 여행지 이름을 정규화합니다(`제주특별자치도·제주도·제주시·서귀포시 → 제주`). 여행지가 없으면 GPS 역지오코딩(Nominatim)으로 정하고, 그것도 안 되면 `전체`로 묶습니다.
  - 같은 지역에서 5분 이내에 갱신된 다른 사용자는 지도 위에 **도트 캐릭터(DotChar SVG) + 닉네임 말풍선**으로 표시되고, 내 위치는 **파란 펄스 점 + `내 위치`**로 표시됩니다. SSE(EventSource)로 바로 갱신하고 3초 폴링을 함께 둡니다.
  - `OFF`를 누르거나 창을 닫으면(`pagehide`/`beforeunload`) RTDB의 내 세션을 삭제하고, 5분 이상 갱신이 없는 세션은 표시하지 않습니다. 위치 권한이 거부되면 `위치 권한을 허용해 주세요` 안내를 띄웁니다.
  - RTDB 보안 규칙: 루트 읽기/쓰기 차단, `travel-prep-live/` 하위만 공개 읽기/쓰기(형식 검증). 기존 운동장 앱의 Firestore 데이터(`users/...`)와 경로가 겹치지 않습니다.
- **사파리 홈 화면 추가(PWA)**: `manifest.webmanifest`(`여행 플래너` / `여행플래너`, `display: standalone`, `start_url: ./`, 테마 `#eef5fd`)와 `apple-touch-icon.png`(180×180), `icon-512.png`(512×512)를 두었고, `<head>`에 `apple-mobile-web-app-capable`, `apple-mobile-web-app-status-bar-style`, `apple-mobile-web-app-title`, `apple-touch-icon`, `manifest` 링크를 넣었습니다. 아이콘은 `work/travel-prep-build/make_icons.py`로 다시 만들 수 있습니다.
- **저장**: 새 저장소 키 `travel-prep:my-trip:*`에만 저장합니다(`trip`, `progress`, `quest:*`, `choice:*`, `character`, `live-nick`). 이전 버전의 샘플 저장값(`travel-prep:fukuoka-sample:*`)은 읽지 않아, 예전에 접속했던 브라우저도 빈 내 여행으로 깨끗하게 시작합니다. 새로 등록한 일정·여행지는 새로고침·재접속 후에도 유지됩니다.
- 디자인·캐릭터: Pretendard 기반 UI, 자체 20×20 도트 사람 캐릭터 생성기, 기차·종이비행기·숙소 핀 SVG. 하단 외부 프로모 링크는 두지 않았습니다.
- CSP: `<meta http-equiv="Content-Security-Policy">`에 인라인 스크립트 sha256 해시, `script-src https://cdn.jsdelivr.net 'wasm-unsafe-eval'`(Tesseract.js 5.1.1 고정 버전 + tesseract.js-core WASM, SRI 해시 포함), `worker-src blob:`, `child-src blob:`, `connect-src https://nominatim.openstreetmap.org https://field-manager-sync-default-rtdb.asia-southeast1.firebasedatabase.app https://cdn.jsdelivr.net https://tessdata.projectnaptha.com`, `manifest-src 'self'`, `img-src 'self' https://tile.openstreetmap.org ... data:`를 넣었습니다. 인라인 스크립트를 고치면 `work/travel-prep-build/build.py`로 다시 빌드해 해시를 갱신해야 합니다.
- 검증: `work/travel-prep-build/test_v6.py`(Playwright 390×844)가 계획표 PNG(`make_test_plan.py`로 생성한 `test-plan.png`) 업로드 → OCR → 미리보기 → 일괄 등록, 인원수/유형, 이름 지우기/비우기/초기화, 빈 이름 `익명` 전송, 같은 지역 2명 위치 공유, 콘솔/CSP 에러 0건을 확인합니다. v4·v5 회귀 테스트도 그대로 통과합니다.
