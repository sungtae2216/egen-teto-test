# 리뷰노트 PRO V1.0 — 체험단 현장 리뷰노트 (사파리 독립 PWA)

- 라이브: https://sungtae2216.github.io/egen-teto-test/review-note/
- 체험단 매장 방문 현장에서 **가게 등록·메뉴·사진·맛 평가·메모**를 실시간으로 적고, 그대로 복사해 ChatGPT에 붙여넣는 노트 앱. 외부 유료 API 0원 · AI 이미지 0회 · 순수 브라우저 기술(localStorage, IndexedDB, Service Worker) + 기존 `travel-naver-proxy` 재사용 + 무료 Tesseract.js(CDN).
- 아이폰 사파리에서 열고 **공유 → 홈 화면에 추가**하면 전체 화면 앱처럼 쓸 수 있어요. 헤더의 **📷 리뷰캠** 버튼으로 `../review-cam/`(리뷰캠 PRO)과 바로 오갑니다.

## 기능

1. **가게 등록 & 네이버 연동** (`travel-naver-proxy`의 `/api/place-info` 그대로 재사용)
   - 상호명 검색 → **상호명·카테고리(kind)·대표 메뉴 후보(highlights)·요약(tagline/summary)·썸네일·네이버 지도 링크** 자동 채움.
   - 실제 프록시 응답에는 주소·전화번호 필드가 없어서(소스 확인: `naver_image·encyc·webkr·blog`만 조회, 로컬 검색 없음) **주소·전화는 「네이버 지도에서 주소·전화 보기」 링크로 확인 후 붙여넣기** — 검색 실패·오프라인일 때도 수동 입력 100% 동작.
   - 가게 리스트(방문 기록): 방문 일시 역순 정렬, 검색(상호·주소·메모·메뉴), 상태 필터·배지 **작성중 / ChatGPT 복사완료 / 발행완료** (배지를 누르면 바로 다음 상태로 순환).
2. **메뉴 입력 (수동 + 사진 OCR)**
   - 수동: 메뉴명 · 가격 · 인원/수량 · 메뉴 별점(1~5) · 한줄평, 수정/삭제, 총 금액 자동 계산.
   - 사진(메뉴판·영수증) `capture="environment"` 촬영 또는 앨범 선택 → 무료 **Tesseract.js**(CDN `tesseract.js@5`, SRI 고정) → **가격이 붙은 줄/메뉴 후보 칩** 체크 → 한 번에 추가. 사업자번호·승인번호·카드번호·전화번호·날짜·시간·합계·부가세 줄은 자동 제외. 엔진 로드 실패(오프라인) 시 수동 입력으로 안내.
3. **현장 사진 저장 (IndexedDB `reviewnote-pro-v1` / store `photos`)**
   - 태그(외관·내부·메뉴·음식·영수증) 선택 후 촬영/앨범 → 긴 변 1600px JPEG + 썸네일로 저장 → 새로고침해도 유지.
   - 썸네일 그리드, 탭하면 확대 보기(이전/다음·태그), **개별 저장**·**삭제**·**전체 사진 ZIP 저장**(무압축 store ZIP 자체 구현).
4. **실시간 맛 평가 & 메모**
   - 전체 별점(1~5 원탭) + 원탭 칩: 맛 `존맛/맛있음/무난/아쉬움`, 간 `딱좋음/짭짤/싱거움/달달`, 양 `푸짐/적당/아쉬움`, 태그(친절·분위기·재방문·주차·혼밥 가능·웨이팅·가성비·뷰 좋음·조용함·포장 가능, 복수 선택).
   - **자유 메모** textarea: 입력하는 즉시 `localStorage`(`rnpro_v1_places`)에 자동 저장(320ms 디바운스 + blur/pagehide flush, `✓ 자동 저장됨 HH:MM:SS` 표시).
   - **체험단 토글**: 켜면 협찬·제공 내역 입력란이 나타나고, 복사문에 공정위 문구 안내가 포함됩니다.
5. **`📋 ChatGPT용 1탭 복사`**
   - 상세 하단 고정 바의 **1탭 복사** → 클릭 한 번에 클립보드로 복사(+토스트), 상태가 작성중이면 `ChatGPT 복사완료`로 자동 변경.
   - 옆 **👁 미리보기** 버튼 → 미리보기/수정 시트에서 **3개 모드** 선택: `체험단 후기용` / `돈읽는곰 스타일` / `메모 원문만`. 내용을 고치면 고친 그대로 복사됩니다.
   - 복사문 구조: 상호·주소·전화·카테고리·네이버 지도·방문 일시 → 체험단 여부·제공 내역 → 주문 메뉴·가격·개별 별점·한줄평·총 금액 → 원탭 평가 요약 → 자유 메모 원문 → ChatGPT 지시문 2줄(공정위 문구 포함).
   - `navigator.clipboard.writeText` + iOS 폴백(textarea `execCommand('copy')`).
6. **모바일 UX**
   - 따뜻한 종이/다이어리 라이트 UI, 44px 이상 터치 영역, `max-width:560px` 중앙 정렬, `viewport-fit=cover` + `env(safe-area-inset-*)`.
   - **iOS 키보드**: 시트는 `flex` 열 배치(본문 스크롤 + 하단 버튼은 흐름 배치라 인풋을 덮지 않음), `visualViewport`로 시트 높이를 가시 영역에 맞춤(`--vvh`), 포커스된 입력칸을 가운데로 스크롤. 390×480 낮은 뷰포트에서 저장/복사 버튼과 인풋 비겹침 검증.

## 파일

    review-note/
      index.html · styles.css · app.js
      manifest.webmanifest · sw.js (캐시 reviewnote-v1.0.0) · version.json
      icons/icon-192.png · icons/icon-512.png (PIL 제작)
      README.md

## 데이터 저장 위치

- 가게·메뉴·메모·평가: `localStorage` `rnpro_v1_places` (JSON 배열)
- 사진: IndexedDB `reviewnote-pro-v1` → `photos` (placeId 인덱스)
- 외부 전송 없음 · 서버 없음 · 이 기기에만 저장.
