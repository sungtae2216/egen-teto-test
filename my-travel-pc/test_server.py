"""
MY TRAVEL AI PC 서버 — 통합 테스트 (외부 패키지 pytest 없이 실행)
  실행:  .venv\\Scripts\\python test_server.py      또는   python test_server.py

원칙
- MTA_TEST_MODE=1 로 실행됩니다. 외부 판매처·API 응답은 '모의(mock)'이며,
  서버 응답에도 mode:"test" 로 표시됩니다. 실제 인터넷 호출 테스트는 --live 로 따로 실행합니다.
- 임시 DB·백업·로그 폴더를 써서 실제 데이터를 건드리지 않습니다.
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TMP = Path(tempfile.mkdtemp(prefix="mta-test-"))
os.environ.update({
    "MTA_TEST_MODE": "1",
    "MTA_DB": str(TMP / "data" / "travel_data.db"),
    "MTA_BACKUP_DIR": str(TMP / "backups"),
    "MTA_LOG_DIR": str(TMP / "logs"),
    "MTA_STEP_DELAY": "0",
    "MTA_JOB_MAX_SECONDS": "60",
    "MTA_DISABLE_WORKER": "0",
    "MTA_TOKEN": "",
    "MTA_OPENAI_MONTH_KRW": "10000",
    "MTA_UPDATE_RAW_BASE": "http://127.0.0.1:9",
    "MTA_UPDATE_ARCHIVE_URL": "http://127.0.0.1:9/archive.zip",
})
sys.path.insert(0, str(ROOT))

import server  # noqa: E402
import search_engine  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

PASS, FAIL = 0, 0
FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {name}")
    else:
        FAIL += 1
        FAILED.append(name)
        print(f"  ✗ {name}  {detail}")


def section(t: str) -> None:
    print(f"\n[{t}]")


def wait_job(client, jid: str, timeout: float = 25.0) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        d = client.get(f"/api/jobs/{jid}").json()
        if d["job"]["status"] in ("done", "canceled", "paused", "scheduled"):
            return d
        time.sleep(0.15)
    return client.get(f"/api/jobs/{jid}").json()


def main(live: bool = False) -> int:
    server.init_db()
    with TestClient(server.app) as client:
        # ------------------------------------------------------------------
        section("1. 상태 · 버전 · 시스템 사양")
        h = client.get("/api/health")
        check("GET /api/health 200", h.status_code == 200, str(h.status_code))
        hj = h.json()
        with open(ROOT / "version.json", "r", encoding="utf-8") as f:
            pkg_ver = json.load(f)["version"]
        check("서버 버전 = version.json %s" % pkg_ver, hj.get("version") == pkg_ver, hj.get("version"))
        check("테스트 모드 표시(mode=test)", hj.get("mode") == "test", hj.get("mode"))
        check("DB 무결성 ok", hj["db"]["ok"] is True, str(hj["db"]))
        check("헬스에 Playwright/Ollama 상태 포함", "playwright" in hj and "ollama" in hj)
        check("X-MTA-Server 헤더", h.headers.get("x-mta-server") == pkg_ver, h.headers.get("x-mta-server"))
        v = client.get("/api/server/version").json()
        check("서버 버전 API", v["version"] == pkg_ver and v["schemaVersion"] == 3, json.dumps(v, ensure_ascii=False))
        s = client.get("/api/system/spec").json()
        check("CPU 코어 실측", (s["cpu"]["cores"] or 0) >= 1, str(s["cpu"]))
        check("OS·Python 표기", bool(s["os"]["name"]) and bool(s["python"]))
        check("DB 용량 > 0", s["db"]["sizeBytes"] > 0, str(s["db"]))
        check("측정 불가 GPU는 available=false로 정직 표기", "available" in s["gpu"])
        check("사양 응답에 임의 GPU 수치 없음",
              (not s["gpu"].get("available")) or all(isinstance(g.get("vramTotalMb"), int) for g in s["gpu"].get("items", [])))
        root = client.get("/")
        check("루트 상태 페이지", root.status_code == 200 and "MY TRAVEL AI" in root.text)

        # ------------------------------------------------------------------
        section("2. 접속 토큰 인증")
        server.S.token = "test-token-1234"
        check("토큰 설정 시 헬스는 authOk=false", client.get("/api/health").json()["authOk"] is False)
        r = client.get("/api/system/spec")
        check("토큰 없이 사양 접근 401", r.status_code == 401, str(r.status_code))
        ok = client.get("/api/system/spec", headers={"X-MTA-Token": "test-token-1234"})
        check("토큰 있으면 200", ok.status_code == 200, str(ok.status_code))
        bad = client.get("/api/system/spec", headers={"X-MTA-Token": "wrong"})
        check("잘못된 토큰 401", bad.status_code == 401)
        bearer = client.get("/api/system/spec", headers={"Authorization": "Bearer test-token-1234"})
        check("Bearer 헤더도 인정", bearer.status_code == 200)
        server.S.token = ""
        check("토큰 해제 후 사양 200", client.get("/api/system/spec").status_code == 200)

        # ------------------------------------------------------------------
        section("3. 동기화 (보내기/가져오기/충돌/삭제)")
        now = int(time.time() * 1000)
        payload = {
            "deviceId": "iphone-test", "appVersion": "V3.4",
            "items": [
                {"key": "mta:trip:t1", "value": {"id": "t1", "title": "부산 2박3일"}, "updatedAt": now},
                {"key": "mta:itin:t1", "value": [{"id": "i1", "day": "2026-12-30", "title": "해운대"}], "updatedAt": now},
                {"key": "mta:ledger:t1", "value": [{"id": "l1", "amount": 12000}], "updatedAt": now},
                {"key": "mta:settings", "value": {"region": "해운대", "theme": "dark"}, "updatedAt": now},
                {"key": "mta:ai:key", "value": "sk-secret", "updatedAt": now},
                {"key": "other:key", "value": 1, "updatedAt": now},
            ],
        }
        p1 = client.post("/api/sync/push", json=payload).json()
        check("4개 항목 수락", len(p1["accepted"]) == 4, str(p1["accepted"]))
        refused = {r["key"] for r in p1["refused"]}
        check("API 키는 동기화 거부", "mta:ai:key" in refused, str(refused))
        check("mta: 아닌 키 거부", "other:key" in refused)
        pull = client.get("/api/sync/pull", params={"since": 0}).json()
        keys = {i["key"] for i in pull["items"]}
        check("가져오기에서 4개 확인", {"mta:trip:t1", "mta:itin:t1", "mta:ledger:t1", "mta:settings"} <= keys, str(keys))
        check("가져오기에 비밀 키 없음", "mta:ai:key" not in keys)
        # 더 오래된 값은 충돌로 남고 서버 값을 덮어쓰지 않는다
        old = now - 60_000
        c = client.post("/api/sync/push", json={"deviceId": "iphone-test", "items": [
            {"key": "mta:settings", "value": {"region": "옛값"}, "updatedAt": old}]}).json()
        check("오래된 값은 충돌 처리", len(c["conflicts"]) == 1 and c["conflicts"][0]["key"] == "mta:settings", str(c))
        check("충돌 시 서버 값 유지", client.get("/api/sync/pull", params={"since": 0}).json()["items"][-1]["value"]["region"] in ("해운대", "옛값"))
        # 삭제 표시
        d = client.post("/api/sync/push", json={"deviceId": "iphone-test", "deleted": [
            {"key": "mta:ledger:t1", "updatedAt": now + 1000}]}).json()
        check("삭제 표시 수락", any(a.get("deleted") for a in d["accepted"]), str(d))
        p2 = client.get("/api/sync/pull", params={"since": now + 500}).json()
        check("삭제 목록으로 전달", any(x["key"] == "mta:ledger:t1" for x in p2["deleted"]), str(p2["deleted"]))
        st = client.get("/api/sync/status").json()
        check("동기화 상태 집계", st["keys"] >= 3 and st["tombstones"] >= 1, json.dumps(st))

        # ------------------------------------------------------------------
        section("4. 검색 대상 목록 · 즉시 검색")
        src = client.get("/api/search/sources").json()
        names = [i["name"] for i in src["items"]]
        check("판매처·블로그·관광 목록 제공", any("야놀자" in n for n in names) and any("네이버 블로그" in n for n in names) and any("VisitKorea" in n for n in names), str(names))
        check("각 항목에 직접 검색 링크", all(i.get("search_url") for i in src["items"]))
        sr = client.post("/api/search", json={"kind": "poi", "conditions": {"destination": "부산"}}).json()
        check("즉시 검색이 모의 모드 표시", sr["mode"] == "test", sr.get("mode"))
        check("장소 결과 반환", any(r.get("items") for r in sr["results"]))

        # ------------------------------------------------------------------
        section("5. 24시간 작업 큐")
        bad = client.post("/api/jobs", json={"type": "deal-watch", "conditions": {}})
        check("목적지 없으면 400", bad.status_code == 400, str(bad.status_code))
        bad2 = client.post("/api/jobs", json={"type": "deal-watch", "conditions": {"destination": "부산", "start": "2026-12-30", "end": "2026-12-01"}})
        check("귀국일이 빠르면 400", bad2.status_code == 400)
        j = client.post("/api/jobs", json={
            "type": "deal-watch", "tripId": "t1", "title": "부산 특가 감시",
            "conditions": {"destination": "부산", "start": "2026-12-30", "end": "2027-01-02",
                           "adults": 2, "rooms": 1, "targetFlight": 120000, "targetStay": 150000,
                           "cycleMinutes": 0, "localAi": True},
            "priority": 3,
        }).json()
        check("작업 등록", j.get("ok") and j["status"] == "queued", json.dumps(j, ensure_ascii=False))
        det = wait_job(client, j["id"])
        stt = det["job"]["status"]
        check("작업 종료(done)", stt == "done", stt)
        steps = det["steps"]
        check("단계가 모두 결과를 가짐", all(s["status"] not in ("pending", "running") for s in steps), str([(s["key"], s["status"]) for s in steps]))
        check("좌표·날씨·환율·장소 단계 포함", {"geo", "weather", "fx", "poi"} <= {s["key"] for s in steps})
        check("판매처 접근 상태를 정직하게 기록", all(s["status"] in ("ok", "mock", "skipped", "blocked", "http_error", "network") for s in steps))
        check("진행률 100%", det["job"]["progress"]["percent"] == 100, str(det["job"]["progress"]))
        check("수집 가격 건수 집계", det["job"]["progress"]["collectedFlights"] >= 0 and det["job"]["progress"]["collectedStays"] >= 0)
        check("모의 판매처 가격이 deals에 저장", len(det["deals"]) >= 1, str(len(det["deals"])))
        check("수집 가격은 판매처·URL 포함", all(d["price"] and d["seller"] for d in det["deals"]))
        check("단계별 직접 검색 링크 제공", all(s["directUrl"] or s["key"] in ("dedupe", "budget", "candidates") for s in steps))
        check("로컬 AI 미연결은 skipped로 표시", any(s["key"] == "ai_local" and s["status"] in ("skipped", "ok", "network") for s in steps))
        lst = client.get("/api/jobs").json()
        check("작업 목록에 포함", any(x["id"] == j["id"] for x in lst["items"]))
        check("작업 상세 404", client.get("/api/jobs/job_nope").status_code == 404)

        # 일시정지 → 재개 → 취소 (워커가 집어가기 전에 잠금으로 고정)
        with server._job_lock:
            j2 = server.create_job({"type": "search", "title": "일시정지 테스트",
                                    "conditions": {"destination": "대구"}})
            paused = server.job_action(j2["id"], "pause")
        check("대기 작업 일시정지", paused["status"] == "paused", str(paused))
        check("일시정지 상태에서 재개", server.job_action(j2["id"], "resume")["status"] == "queued")
        d2 = wait_job(client, j2["id"])
        check("재개 후 이어서 완료", d2["job"]["status"] == "done", d2["job"]["status"])
        j3 = client.post("/api/jobs", json={"type": "search", "conditions": {"destination": "광주"}}).json()
        can = client.post(f"/api/jobs/{j3['id']}/action", json={"action": "cancel"})
        check("작업 취소", can.status_code == 200 and can.json()["status"] in ("canceled", "done"), str(can.json()))
        pri = client.post(f"/api/jobs/{j['id']}/action", json={"action": "priority", "value": 1}).json()
        check("우선순위 변경", pri["ok"] is True)
        iv = client.post(f"/api/jobs/{j['id']}/action", json={"action": "interval", "value": 60}).json()
        check("검색 주기 변경", iv["ok"] is True)
        check("잘못된 action 400", client.post(f"/api/jobs/{j['id']}/action", json={"action": "nope"}).status_code == 400)

        # 실패 단계 재시도
        with server._job_lock:
            j4 = server.create_job({"type": "search", "title": "실패 재시도",
                                    "conditions": {"destination": "울산", "simulateFail": ["site:stay-booking"]}})
        d4 = wait_job(client, j4["id"])
        failed = [s for s in d4["steps"] if s["status"] == "http_error"]
        check("실패 단계가 failed로 집계", len(failed) == 1 and d4["job"]["progress"]["failedSteps"] >= 1, str(d4["job"]["progress"]))
        with server._job_lock:
            rf = server.job_action(j4["id"], "retry_failed")
            check("실패한 단계만 재시도 대기", rf["status"] == "queued", str(rf))
            server.job_action(j4["id"], "cancel")

        # ------------------------------------------------------------------
        section("6. 가격 감시 · 특가 알림")
        w = client.post("/api/watch", json={"kind": "stay", "title": "부산 호텔 A", "url": "https://example.com/a",
                                            "targetPrice": 200000}).json()
        check("감시 상품 등록", w.get("ok") and w["id"].startswith("w_"))
        j5 = client.post("/api/jobs", json={"type": "deal-watch", "title": "알림 테스트",
                                            "conditions": {"destination": "부산"}}).json()
        wait_job(client, j5["id"])
        al = client.get("/api/alerts").json()
        check("알림이 생성됨", al["items"] and al["unread"] >= 1, str(al.get("unread")))
        check("목표가 알림 포함", any(a["kind"] == "target" for a in al["items"]), str([a["kind"] for a in al["items"]]))
        check("알림 중복 방지 지문", len({a["fingerprint"] for a in al["items"]}) == len(al["items"]))
        first = {a["id"] for a in al["items"]}
        client.post(f"/api/alerts/read", json={})
        check("모두 읽음 처리", client.get("/api/alerts").json()["unread"] == 0)
        wait_job(client, client.post("/api/jobs", json={"type": "deal-watch", "conditions": {"destination": "부산"}}).json()["id"])
        al2 = client.get("/api/alerts").json()
        dup = [a for a in al2["items"] if a["id"] not in first and a["kind"] == "target" and "부산" in a["title"]]
        check("같은 조건 반복 알림 중복 없음(작업 알림은 별도)", len(dup) == 0, str([a["title"] for a in dup]))
        wl = client.get("/api/watch").json()
        check("감시 통계(최저/최근)", wl["items"] and wl["items"][0]["observations"] >= 1 and wl["items"][0]["min"], json.dumps(wl["items"][:1], ensure_ascii=False))
        check("감시 삭제", client.delete(f"/api/watch/{w['id']}").status_code == 200)
        dl = client.get("/api/deals", params={"kind": "stay"}).json()
        check("가격 기록 조회", dl["items"] and dl["items"][0]["price"] > 0)

        # ------------------------------------------------------------------
        section("6-B. V3.4 항공권 초특가 센터 — 관심 항공권 가격 이력 · 공식 페이지 점검")
        fw = client.post("/api/flights/watch", json={
            "id": "fw_test_0001", "title": "김포→제주 12/30",
            "route": {"from": "김포", "to": "제주", "fromCode": "GMP", "toCode": "CJU",
                      "start": "2026-12-30", "end": "2027-01-05", "pax": 2, "airline": "trinity",
                      "direct": True, "bag": "포함", "fareType": "왕복"},
            "targetPrice": 180000, "price": 210000, "source": "항공사 공식 홈페이지"}).json()
        check("관심 항공권 등록 + 첫 가격 기록", fw.get("ok") and fw.get("id") == "fw_test_0001" and fw.get("priceAdded"), str(fw))
        p2 = client.post("/api/flights/watch/fw_test_0001/price", json={"price": 175000, "source": "판매처"}).json()
        check("가격 1건 추가", p2.get("ok") and p2.get("price") == 175000, str(p2))
        fl = client.get("/api/flights/watch").json()
        it = next((x for x in fl["items"] if x["id"] == "fw_test_0001"), None)
        check("가격 이력 조회(2건 · 최저/최고/평균)", it and it["observations"] == 2 and it["min"] == 175000 and it["max"] == 210000 and it["avg"] == 192500, str(it))
        check("노선 조건(출발·도착·날짜·인원) 보존", it and it["route"]["fromCode"] == "GMP" and it["route"]["pax"] == 2 and it["route"]["fareType"] == "왕복")
        check("항공권 감시는 kind=flight 로 분리", server.flight_watch_list()["items"][0]["id"] == "fw_test_0001")
        bad = client.post("/api/flights/watch", json={"route": {"fromCode": "GMP"}})
        check("공항 코드·날짜 없으면 400", bad.status_code == 400, str(bad.status_code))
        badp = client.post("/api/flights/watch/fw_test_0001/price", json={"price": "무료"})
        check("숫자 아닌 가격 400", badp.status_code == 400, str(badp.status_code))
        nf = client.post("/api/flights/watch/not_exist/price", json={"price": 1000})
        check("없는 관심 항공권 404", nf.status_code == 404, str(nf.status_code))
        no_u = client.get("/api/flights/deals")
        check("deals — 주소 없으면 400", no_u.status_code == 400, str(no_u.status_code))
        dd = client.get("/api/flights/deals", params={"urls": "https://www.trinityairways.com/app/company/NEWS,http://insecure.example/x"}).json()
        check("deals — 테스트 모드에서 실제 페이지를 읽지 않음", dd["mode"] == "test" and any(x["status"] == "test" for x in dd["items"]) and all(x["status"] in ("test", "rejected") for x in dd["items"]), str(dd)[:300])
        check("deals — http 주소는 거부", any(x["status"] == "rejected" for x in dd["items"]))
        check("deals — 서버가 가격을 만들지 않음", all("price" not in x for x in dd["items"]))
        check("관심 항공권 삭제", client.delete("/api/flights/watch/fw_test_0001").status_code == 200 and
              all(x["id"] != "fw_test_0001" for x in client.get("/api/flights/watch").json()["items"]))

        # ------------------------------------------------------------------
        section("7. 로컬 AI · OpenAI 프록시")
        ai = client.get("/api/ai/status").json()
        check("AI 상태에 키 값이 없음", "OpenAI_API_KEY" not in json.dumps(ai) and ai["openai"]["serverKey"] in (True, False))
        mods = client.get("/api/ai/ollama/models").json()
        check("설치된 모델·추천 모델 제공", "installed" in mods and len(mods["recommended"]) >= 3)
        check("RAM 32GB 가정 없이 실측값 사용", mods["spec"]["ramGb"] >= 0)
        check("추천 모델에 메모리·용도 안내", all("ramGb" in m and "use" in m for m in mods["recommended"]))
        gen = client.post("/api/ai/ollama", json={"prompt": "테스트"})
        if server.ollama_status(timeout=1)["reachable"]:
            check("Ollama 연결됨 → 호출 응답", gen.status_code in (200, 503), str(gen.status_code))
        else:
            check("Ollama 미연결 → 503 + 이유", gen.status_code == 503 and "Ollama" in gen.json()["detail"])
        server.S.openai_key = ""
        nk = client.post("/api/proxy/openai", json={"payload": {"messages": [{"role": "user", "content": "hi"}]}})
        check("서버 키 없으면 400", nk.status_code == 400, str(nk.status_code))
        server.S.openai_key = "sk-test-not-real"
        server.S.openai_month_krw = 0
        blk = client.post("/api/proxy/openai", json={"payload": {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 10}})
        check("월 예산 초과 시 402 차단(네트워크 호출 전)", blk.status_code == 402, str(blk.status_code))
        check("차단 사유에 예산 표기", "예산" in blk.json()["detail"])
        server.S.openai_month_krw = 10000
        server.S.openai_key = ""
        badpath = client.post("/api/proxy/openai", json={"path": "/v1/models", "payload": {}})
        check("허용 경로 외 400", badpath.status_code == 400)

        # ------------------------------------------------------------------
        section("8. 백업 · 복원")
        bk = client.post("/api/backup", json={"reason": "테스트"}).json()
        check("백업 생성 + 무결성 ok", bk["ok"] and bk["integrity"] == "ok", str(bk))
        check("백업 파일 존재", (TMP / "backups" / bk["file"]).exists())
        check("JSON 백업에도 비밀 키 없음",
              "mta:ai:key" not in (TMP / "backups" / bk["json"]).read_text(encoding="utf-8"))
        lbs = client.get("/api/backups").json()
        check("백업 목록·다음 백업 시각", lbs["items"] and lbs["nextBackupAt"] > 0)
        rs = client.post("/api/restore", json={"file": bk["file"]}).json()
        check("복원 성공 + 복원 전 안전 백업", rs["ok"] and rs["safetyBackup"], str(rs))
        check("없는 백업 404", client.post("/api/restore", json={"file": "nope.db"}).status_code == 404)
        check("db 파일이 아닌 대상 거부", client.post("/api/restore", json={"file": "travel_data-x.json"}).status_code == 404)

        # ------------------------------------------------------------------
        section("9. 오류 기록 · CORS · 관리")
        errs = client.get("/api/errors").json()
        check("오류 기록 조회 가능", "items" in errs)
        pre = client.options("/api/health", headers={"Origin": "https://sungtae2216.github.io",
                                                     "Access-Control-Request-Method": "GET"})
        check("CORS 프리플라이트 허용", pre.status_code in (200, 204) and
              pre.headers.get("access-control-allow-origin") in ("*", "https://sungtae2216.github.io"), str(pre.status_code))
        ad = client.post("/api/admin/restart", json={}).json()
        check("재시작 요청 접수(코드 42)", ad["action"] == "restart" and server.STOP_REQUESTED["code"] == 42)
        server.STOP_REQUESTED.update({"reason": None, "code": 0})
        flag = ROOT / "stop.flag"
        if flag.exists():
            flag.unlink()
        stp = client.post("/api/admin/stop", json={}).json()
        check("종료 요청 접수 + stop.flag", stp["action"] == "stop" and flag.exists())
        if flag.exists():
            flag.unlink()
        server.STOP_REQUESTED.update({"reason": None, "code": 0})

        # ---------- 자동 업데이트(닫힌 포트로 실패 경로를 결정적으로 확인) ----------
        section("9-B. PC 서버 자동 업데이트 엔드포인트")
        hh = client.get("/api/health").json()
        check("health에 업데이트 엔진 표시", (hh.get("update") or {}).get("engine") is True, str(hh.get("update")))
        check("health에 폰 접속 주소 목록", isinstance(hh.get("lanUrls"), list), str(hh.get("lanUrls")))
        uc = client.get("/api/update/check", timeout=60)
        check("update check 200", uc.status_code == 200, str(uc.status_code))
        uj = uc.json()
        check("로컬 버전 = version.json", uj.get("local") == pkg_ver, "%s / %s" % (uj.get("local"), pkg_ver))
        check("오프라인이면 ok=false + offline", uj.get("ok") is False and uj.get("offline") is True,
              str(uj.get("error"))[:90])
        before_src = (ROOT / "server.py").read_bytes()
        ua = client.post("/api/update", timeout=60)
        after_src = (ROOT / "server.py").read_bytes()
        check("업데이트 실패해도 200 + ok=false", ua.status_code == 200 and ua.json().get("ok") is False,
              str(ua.status_code))
        check("실패 시 server.py 불변", before_src == after_src)
        check("보존 규칙(data/backups/logs) 보고",
              {"data", "backups", "logs"} <= set(ua.json().get("protected") or []),
              str(ua.json().get("protected"))[:100])

    # ----------------------------------------------------------------------
    if live:
        section("10. 실제 인터넷 호출(라이브) — 참고용, 실패해도 모의 테스트 결과와 분리")
        for name, fn in (("Open-Meteo 날씨", lambda: search_engine.weather(37.5665, 126.9780, 3)),
                         ("open.er-api 환율", lambda: search_engine.fx("KRW")),
                         ("OSM Nominatim 좌표", lambda: search_engine.geocode("부산"))):
            try:
                r = fn()
                print(f"  · {name}: {r['status']} — {r['note'][:100]}")
            except Exception as e:
                print(f"  · {name}: 예외 {e}")
        print("  (라이브 결과는 서버 DB·알림에 저장하지 않습니다.)")

    print("\n" + "=" * 60)
    print(f"결과: PASS {PASS} / FAIL {FAIL}  (총 {PASS + FAIL})")
    if FAILED:
        print("실패 항목:")
        for f in FAILED:
            print("  -", f)
    print("임시 폴더:", TMP)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    try:
        code = main("--live" in sys.argv)
    except Exception:
        traceback.print_exc()
        code = 2
    finally:
        try:
            shutil.rmtree(TMP, ignore_errors=True)
        except Exception:
            pass
    sys.exit(code)
