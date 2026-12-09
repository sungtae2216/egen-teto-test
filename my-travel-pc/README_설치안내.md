# MY TRAVEL AI V3.3 — 개인 PC 서버 설치 안내

내 Windows PC를 **24시간 여행 서버**로 만들어, 아이폰의 MY TRAVEL AI 앱과 데이터를 맞추고
특가 검색·가격 추적·로컬 AI를 돌리는 방법입니다. **전부 무료 프로그램**만 씁니다.
서버 임대·유료 API 없이 동작하며, 유료 기능은 직접 켜고 예산을 넣어야만 실행됩니다.

- 서버 버전: **V3.3** (2026-12-08)
- 앱 버전: **V3.3** 이상과 함께 사용
- 운영체제: Windows 10 / 11 (64비트) · Python 3.11 이상
- 권장 사양: RAM 8GB 이상 (사용자 PC 32GB면 충분), 저장 공간 2GB 여유
- 기본 주소: `http://127.0.0.1:8787` (이 PC에서만)

---

## 0. 5분 요약 (처음 한 번만)

1. 이 폴더(`MY_TRAVEL_AI_V3.3_PC서버`)를 PC의 원하는 위치에 **압축 해제**합니다.
   예: `C:\MY_TRAVEL_AI_SERVER` — 경로에 한글이 있어도 되지만 공백은 피하는 편이 안전합니다.
2. `install.bat` 더블클릭 → Python 확인 → 가상환경·패키지 설치 → DB 생성 (1~3분)
3. `start.bat` 더블클릭 → 서버 시작 + 상태 확인
4. 브라우저에서 `http://127.0.0.1:8787` 을 열어 **"실행 중"** 인지 확인
5. 아이폰 MY TRAVEL AI → **설정 → 개인 PC 서버** → 주소 입력 → **연결 테스트**
   (집 안에서 같은 Wi-Fi라면 `http://PC이름:8787` 또는 `http://127.0.0.1:8787`는 아이폰에서는 PC 자신이 아니므로,
   아래 4장의 Tailscale 주소를 쓰는 것이 가장 확실합니다.)

> ⚠️ Python 이 없다면: <https://www.python.org/downloads/windows/> 에서 설치하며
> **"Add python.exe to PATH"** 를 반드시 체크하세요.

---

## 1. 폴더 구성

```
MY_TRAVEL_AI_V3.3_PC서버/
 ├─ install.bat            설치 (한 번만)
 ├─ start.bat              서버 시작 + 상태 표시
 ├─ stop.bat               서버 종료
 ├─ status.bat             상태 확인
 ├─ run_server.bat         자동 실행·자동 복구용 실행기 (작업 스케줄러가 호출)
 ├─ setup_autostart.ps1    Windows 로그인 시 자동 실행 등록
 ├─ remove_autostart.ps1   자동 실행 해제
 ├─ server.py              서버 본체 (FastAPI)
 ├─ search_engine.py       실제 검색 엔진 (공개 API + 허용된 페이지만)
 ├─ requirements.txt       필수 패키지
 ├─ requirements-optional.txt  Playwright (선택)
 ├─ .env.example           설정 예시 → install.bat 이 .env 로 복사
 ├─ test_server.py         통합 테스트 (86개 항목, 모의 모드)
 ├─ README_설치안내.md      이 문서
 ├─ data/travel_data.db    여행 데이터베이스 (자동 생성)
 ├─ backups/               매일 자동 백업 (SQLite + JSON)
 └─ logs/server.log        접속·오류 기록 (1MB 단위 3개 보관)
```

`data/`, `backups/`, `logs/` 는 **지우지 마세요.** 서버를 새 버전으로 바꿀 때도 이 세 폴더는 그대로 두면 데이터가 유지됩니다.

---

## 2. 설치 · 실행 · 종료

| 하고 싶은 일 | 실행 |
|---|---|
| 설치 (처음 한 번) | `install.bat` |
| 서버 시작 | `start.bat` |
| 상태 확인 | `status.bat` |
| 서버 종료 | `stop.bat` |
| 재시작 | `stop.bat` → `start.bat` (앱의 서버 화면에서 [재시작] 버튼도 가능) |
| DB만 초기화 | `.venv\Scripts\python server.py --init-db` |
| 사양만 출력 | `.venv\Scripts\python server.py --check` |

`install.bat` 이 하는 일:
1. Python 3.11+ 확인
2. `.venv` 가상환경 생성 (PC의 다른 Python 환경을 건드리지 않음)
3. `requirements.txt` 설치 (FastAPI·Uvicorn·httpx·psutil)
4. `.env` 생성 (없을 때만)
5. SQLite DB 생성 + 테이블 준비
6. Playwright(선택) 설치 여부 질문 — 동적 페이지 자동화가 필요할 때만 `y`

**Windows 보안 기능은 끄지 않습니다.** 방화벽 설정을 임의로 바꾸지도 않습니다.
처음 실행할 때 Windows 방화벽 창이 뜨면 **개인 네트워크만 허용**을 선택하세요.
(Tailscale로 접속한다면 방화벽 규칙을 추가할 필요가 없습니다.)

---

## 3. 로그인 시 자동 실행 + 오류 자동 복구

PowerShell(관리자 권한 **불필요**)에서 이 폴더로 이동한 뒤:

```powershell
powershell -ExecutionPolicy Bypass -File setup_autostart.ps1
```

- Windows 작업 스케줄러에 **"MY TRAVEL AI PC Server"** 작업을 등록합니다.
- 로그인할 때 `run_server.bat` 이 숨김 창으로 실행됩니다.
- 서버가 비정상 종료하면 **1분 간격으로 자동 재시작**(최대 999회), 실행 시간 제한 없음.
- 묻는 질문에 `y` 하면 **절전 모드 해제**: 전원 연결 시 대기·최대 절전을 끄고 화면만 15분 뒤 꺼집니다.
  (모니터는 꺼져도 서버는 계속 돕니다.)

해제:

```powershell
powershell -ExecutionPolicy Bypass -File remove_autostart.ps1
```

> 노트북이라 덮개를 닫으면 절전이 되는 경우: 제어판 → 전원 옵션 → **덮개를 닫을 때 아무 것도 안 함**으로 바꾸세요.
> 자동 실행이 안 되면: 작업 스케줄러 → `MY TRAVEL AI PC Server` → [실행] 으로 직접 확인할 수 있습니다.

---

## 4. 아이폰에서 밖에서도 접속 — Tailscale (무료)

집 밖에서 아이폰으로 접속하려면 **공유기 포트를 열지 말고** Tailscale을 쓰세요.
기기 사이를 암호화된 사설망으로 연결합니다. 무료 플랜으로 개인 기기 수 대까지 충분합니다.

1. **가입**: <https://tailscale.com/> → `Get started` → Google/Apple/Microsoft 계정으로 로그인 (무료)
2. **Windows 설치**: <https://tailscale.com/download/windows> → 설치 → 작업 표시줄 Tailscale 아이콘 → `Log in` (같은 계정)
3. **아이폰 설치**: App Store에서 **Tailscale** 설치 → 같은 계정으로 로그인 → VPN 허용
4. **주소 확인**: Windows PowerShell에서
   ```powershell
   tailscale ip -4
   ```
   `100.x.y.z` 형태의 주소가 나옵니다. 아이폰 앱의 서버 주소에 `http://100.x.y.z:8787` 입력.
5. **HTTPS 주소(권장)**: 아이폰 PWA는 HTTPS 페이지에서 `http://` 서버를 부르면 **혼합 콘텐츠로 차단**될 수 있습니다.
   Tailscale의 Serve 기능을 쓰면 내 PC를 HTTPS로 감쌀 수 있습니다.
   ```powershell
   tailscale serve --bg 8787
   ```
   출력되는 `https://<PC이름>.<tailnet>.ts.net` 주소를 앱에 넣으세요. 끄려면 `tailscale serve --bg off`.
6. **접속 테스트**: 아이폰 MY TRAVEL AI → 설정 → 개인 PC 서버 → 주소 입력 → **[연결 테스트]**
   - `연결됨 · V3.3` 이 나오면 성공입니다.
   - 실패하면 README 9장 문제 해결을 보세요.

### 반드시 해둘 것 — 접속 토큰

`.env` 파일을 메모장으로 열어 아래처럼 긴 임의 문자열을 넣고 저장한 뒤 서버를 재시작하세요.

```
MTA_TOKEN=여기에-길고-추측하기-어려운-문자열-예: k7Qm2vT9xLp4
```

그리고 앱의 **설정 → 개인 PC 서버 → 접속 토큰**에 같은 값을 넣습니다.
토큰이 비어 있으면 Tailscale로 연결된 누구나 서버에 접근할 수 있으니, 밖에서 접속할 때는 꼭 설정하세요.

> 공유기 포트 포워딩은 하지 마세요. 이 서버는 포트를 외부에 열 필요가 없습니다.

---

## 5. 아이폰·PC 데이터 동기화

앱 → **설정 → 개인 PC 서버** 또는 MY 탭 → **개인 PC 서버 · 동기화**

- **보내기(아이폰 → PC)**: 여행·일정·가계부·즐겨찾기·설정을 PC DB로
- **가져오기(PC → 아이폰)**: PC에 있는 최신 값을 앱으로
- 충돌 규칙: **항목별로 더 최근에 바뀐 값**이 이깁니다. 서버가 더 최신이면 앱이 알려주고, [가져오기]를 누르면 반영됩니다.
- 삭제도 동기화됩니다(삭제 표시를 함께 보내 다른 기기에서 되살아나지 않게 함).
- **동기화하지 않는 것**: OpenAI API 키, 서버 접속 토큰 (비밀값은 어떤 백업·동기화에도 넣지 않습니다).
- 서버가 꺼져 있어도 앱의 기존 기능(일정·가계부·지도·검색 링크)은 그대로 동작합니다. 연결이 필요한 기능만 "서버 미연결"로 표시됩니다.

---

## 6. 24시간 특가 검색 · 가격 추적

앱 → **개인 PC 서버 → 24시간 검색 작업**

- 조건: 출발지/공항, 목적지(또는 목적지 상관없음), 날짜(유동 가능), 인원, 목표 항공가·숙박가, 총예산, 숙박유형, 직항 우선, 검색 주기
- 작업은 **PC에서 계속 실행**됩니다. 아이폰 화면을 닫아도 멈추지 않습니다.
- PC를 재부팅해도 **단계별 진행이 DB에 저장**되어 이어서 실행합니다.
- 진행 화면: 현재 사이트, 대기/완료/실패/**접근 제한** 사이트, 수집 가격 수, 중복 제거, 전체 진행률, 소요시간
- 지원: 시작·일시정지·재개·취소·재시도·**실패한 사이트만 재검색**·우선순위·주기 변경

### 정직하게 알아두실 점 — 실제로 무엇이 되고, 무엇이 안 되나

| 구분 | 내용 |
|---|---|
| **실제로 됨** | Open-Meteo 날씨 예보 · open.er-api 환율 · 위키백과 요약/주변 명소 · OSM/OSRM 지도·경로(앱) · robots.txt가 허용한 판매처 페이지의 **노출 가격 읽기** |
| **자주 막힘** | 네이버 항공권(robots 차단), 스카이스캐너·아고다·부킹 등 자동 접근 제한. 이때는 **"접근 제한 + 이유 + 직접 검색 링크"** 로 표시하며, **검색 완료로 표시하지 않습니다.** |
| **조건 미적용** | 판매처 첫 화면에서 읽은 가격은 입력한 날짜·인원·노선이 적용된 값이 **아닙니다.** 앱과 알림에도 그렇게 표시됩니다. 실제 예약가는 판매처에서 직접 확인해야 합니다. |
| **자동 예약·결제** | **하지 않습니다.** (설계상 지원하지 않음) |
| **항공권 실시간 최저가 API** | 무료 공개 API가 없습니다. 제휴(Amadeus 등)나 판매처 허용이 필요합니다. |

CAPTCHA 우회, 비공식 인증, 로그인 자동화, 요청 제한 우회는 **구현하지 않았습니다.**

---

## 7. 로컬 AI(Ollama, 선택) — 무료

PC가 24시간 켜져 있으니 로컬 AI로 요약·분류를 시킬 수 있습니다. 인터넷 검색은 하지 못합니다.

1. 설치: <https://ollama.com/download/windows> → 설치 (무료)
2. 모델 받기 (PowerShell):
   ```powershell
   ollama pull qwen2.5:7b
   ```
3. 서버 `.env` 에 모델 지정(선택):
   ```
   OLLAMA_MODEL=qwen2.5:7b
   ```
4. 앱 → 설정 → 개인 PC 서버 → **로컬 AI** 에서 연결 테스트, 모델 선택
5. 앱 → **멀티 AI 협업** 에서 '로컬 AI' 역할로 자동 호출 (서버 연결 + Ollama 실행 중일 때만)

### PC 사양별 모델 추천 (4비트 양자화 기준 **추정**)

| 모델 | 대략 메모리 | 저장 공간 | CPU 속도 | 적합한 일 |
|---|---|---|---|---|
| `qwen2.5:3b` / `llama3.2:3b` | 3GB | 2GB | 빠름 | 분류·한 줄 요약 |
| `qwen2.5:7b` | 6GB | 4.7GB | 보통 | 후기 요약·비교 정리 |
| `gemma2:9b` | 7.5GB | 5.5GB | 보통 | 긴 후기 요약 |
| `qwen2.5:14b` | 11GB | 9GB | 느림 | 긴 문서 분석 |
| `qwen2.5:32b` | 22GB | 20GB | 매우 느림 | 정밀 분석(권장하지 않음) |

> RAM 32GB라도 **CPU 추론은 느립니다.** GPU(NVIDIA)가 있으면 훨씬 빠릅니다.
> 서버는 `nvidia-smi` 로 GPU/VRAM을 **실측**하고, 측정하지 못하면 "미확인"으로 표시합니다(임의 수치 없음).

---

## 8. 자동 백업 · 복원

- 매일 **새벽 4시**(`.env` 의 `MTA_BACKUP_HOUR`)에 `backups/` 에 SQLite + JSON 백업
- 보관 개수 기본 **14개** (`MTA_BACKUP_KEEP`)
- 백업마다 `PRAGMA integrity_check` 무결성 검사 + SHA-256 기록
- 복원: 앱 → 서버 → 백업 목록 → 복원. 복원 전 **자동으로 현재 상태를 먼저 백업**하고,
  복원 대상이 손상됐으면 **복원하지 않고 기존 데이터를 유지**합니다.
- 백업 폴더를 OneDrive·외장하드로 복사해 두면 PC 고장에도 대비할 수 있습니다.
- **API 키·토큰은 백업 파일에 포함되지 않습니다.**

---

## 9. 문제 해결

| 증상 | 확인 |
|---|---|
| `start.bat` 창이 바로 닫힘 | `install.bat` 을 먼저 실행했는지 확인. `.venv\Scripts\python.exe` 가 있는지 보세요. |
| `status.bat` 이 "응답하지 않습니다" | 서버가 안 떠 있음 → `start.bat`. 포트 충돌이면 `.env` 의 `MTA_PORT=8788` 로 바꾸고 앱 주소도 바꾸세요. |
| 아이폰에서 연결 실패(집) | PC와 아이폰이 같은 Wi-Fi인지, Windows 방화벽에서 **개인 네트워크 허용**했는지 확인. `http://PC이름:8787` 또는 Tailscale 주소 사용. |
| 아이폰에서 연결 실패(밖) | Tailscale이 **양쪽 모두 연결됨**인지 확인. `tailscale ip -4` 주소 + `:8787`. HTTPS는 `tailscale serve --bg 8787`. |
| "혼합 콘텐츠 차단" | HTTPS 앱에서 `http://` 서버를 부른 경우입니다. `tailscale serve` 의 **https://…ts.net** 주소를 쓰세요. |
| 401 인증 오류 | `.env` 의 `MTA_TOKEN` 과 앱의 접속 토큰이 같은지 확인(공백·줄바꿈 주의). |
| 24시간 검색이 계속 "접근 제한" | 정상 동작입니다. 그 사이트가 자동 접근을 막은 것이며, 앱이 직접 검색 링크를 제공합니다. |
| Ollama "미연결" | `ollama list` 로 모델 확인, Ollama 앱이 실행 중인지 확인. `OLLAMA_URL` 기본 `http://127.0.0.1:11434`. |
| 로그를 보고 싶다 | `logs/server.log` (최근 1MB × 3). 앱 → 서버 → 최근 오류에도 표시됩니다. |
| 자동 실행이 안 됨 | `setup_autostart.ps1` 다시 실행. 작업 스케줄러에서 작업 상태가 "준비"인지 확인. |

---

## 10. 보안 · 개인정보

- 서버는 기본적으로 **이 PC(127.0.0.1)에서만** 접속을 받습니다. 밖에서 쓰려면 Tailscale + 토큰.
- API 키는 **서버의 `.env`**(또는 앱이 보낸 헤더)에만 있고, 앱 화면·응답·백업에 **값을 돌려주지 않습니다.**
- 접속 기록(IP·경로·응답시간)은 `logs/server.log` 에 남고, 인증 실패도 기록합니다.
- 외부 AI·검색 서비스에는 **필요한 최소 정보**(목적지·날짜·인원)만 보냅니다. 이름·전화번호는 보내지 않습니다.
- 예약·결제는 사용자 승인 없이 진행하지 않습니다.
- Windows Defender·방화벽을 임의로 끄지 않습니다.

---

## 11. 서버 업데이트

1. 새 버전 zip을 받아 **다른 폴더**에 압축 해제
2. `stop.bat` 으로 기존 서버 종료
3. 새 폴더의 `install.bat` 실행(패키지 갱신)
4. 기존 폴더의 `data/`, `backups/`, `logs/`, `.env` 를 새 폴더로 **복사**
5. 새 폴더에서 `start.bat`
6. 앱 → 설정 → 서버 → 버전 확인 (앱 V3.3 ↔ 서버 V3.3 호환)

앱은 서버 버전이 앱과 다르면 화면에 표시합니다. 데이터 구조(스키마)는 자동으로 유지됩니다.

---

## 12. 서버 API 요약 (앱 연동용)

| 기능 | 메서드 · 경로 |
|---|---|
| 상태 | `GET /api/health` |
| PC 사양(CPU/RAM/디스크/GPU/DB) | `GET /api/system/spec` |
| 서버 버전 | `GET /api/server/version` |
| 동기화 보내기 | `POST /api/sync/push` |
| 동기화 가져오기 | `GET /api/sync/pull?since=밀리초` |
| 동기화 현황 | `GET /api/sync/status` |
| 작업 등록 | `POST /api/jobs` |
| 작업 목록/상세 | `GET /api/jobs`, `GET /api/jobs/{id}` |
| 작업 제어 | `POST /api/jobs/{id}/action` (`pause`/`resume`/`cancel`/`retry`/`retry_failed`/`priority`/`interval`) |
| 알림 | `GET /api/alerts`, `POST /api/alerts/read` |
| 가격 감시 | `POST /api/watch`, `GET /api/watch`, `DELETE /api/watch/{id}` |
| 관심 항공권(V3.4) | `POST /api/flights/watch`, `GET /api/flights/watch`, `POST /api/flights/watch/{id}/price`, `DELETE /api/flights/watch/{id}` |
| 공식 특가 페이지(V3.4) | `GET /api/flights/deals?urls=…` — robots.txt 허용 페이지만 읽고 제목·문구만 반환(가격 생성 없음) |
| 수집 가격 | `GET /api/deals` |
| 검색 대상 목록 / 즉시 검색 | `GET /api/search/sources`, `POST /api/search` |
| 로컬 AI | `POST /api/ai/ollama`, `GET /api/ai/ollama/models`, `GET /api/ai/status` |
| OpenAI 프록시 | `POST /api/proxy/openai` (`payload` 에 chat/completions 본문) |
| 백업/복원 | `POST /api/backup`, `GET /api/backups`, `POST /api/restore` |
| 종료/재시작 | `POST /api/admin/stop`, `POST /api/admin/restart` |
| 오류 기록 | `GET /api/errors` |
| API 문서 | 브라우저에서 `http://127.0.0.1:8787/api/docs` |

인증이 필요한 경로에는 `X-MTA-Token: <토큰>` (또는 `Authorization: Bearer <토큰>`) 헤더를 붙입니다.
`/api/health` 와 `/` 는 토큰 없이도 열려 있습니다(연결 테스트용).

---

## 13. 예상 비용

| 항목 | 비용 |
|---|---|
| Windows·Python·FastAPI·SQLite·Tailscale·Ollama | **0원** (무료) |
| 날씨·환율·지도·경로·위키백과 | **0원** (무료 공개 API) |
| 전기요금 | PC 상시 가동에 따름 (일반 데스크톱 월 5,000~15,000원 수준, 사용 환경에 따라 다름) |
| ChatGPT·Grok 구독 | **이미 쓰는 구독 그대로** — 앱은 공식 페이지를 열고 프롬프트를 복사해 줍니다(자동 로그인·자동 호출 안 함) |
| OpenAI API(선택) | 기본 **꺼짐**. 켜면 앱·서버의 월 예산(기본 10,000원) 안에서만 호출, 초과 시 서버가 402로 차단 |

---

## 14. 검증 결과 확인

`.venv\Scripts\python test_server.py` 로 언제든 다시 검사할 수 있습니다(모의 모드 86개 항목).
`검증결과.txt` 에 이번 빌드의 테스트 결과와 실제 인터넷 호출 점검 결과를 적어 두었습니다.
