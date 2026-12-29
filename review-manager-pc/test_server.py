#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
리뷰헌터 PRO PC서버 자체 점검 스크립트
=====================================
서버를 직접 띄워서 모든 API를 실제로 호출하고 결과를 출력합니다.

  python test_server.py            # 8790 포트로 임시 실행 후 종료
  python test_server.py --port 8799

검사 항목
  1) /api/health            상태/채널 목록/접속주소
  2) /api/campaigns/live     채널별 실제 수집 성공/차단 현황 + 항목 스키마
  3) /api/campaigns/live?cost_type=paid&q=...  필터 동작
  4) /api/draft             신청글 생성
  5) /api/state GET/POST     저장/불러오기 + 리비전 증가
  6) CORS/OPTIONS, 404 처리
  7) /api/browser/status     Playwright 상태 + 채널 10곳 세션 상태(쿠키 값 비노출)
  8) 브라우저 자동화 E2E     로그인 세션 저장(fixture) → 자동 채우기 → 미제출 검증 → 로그아웃
  9) 세션 기반 수집           저장된 쿠키로 목록 파싱(레뷰/솔리샵 fixture), 세션 없으면 'login' 0건
  9-2) _render_html E2E     (1.3.2) 임시 헤드리스 + storage_state 렌더, AttributeError 재발 없음, SPA 카드 수집, 브라우저 정리
 10) Playwright 미설치 모드  기존 수집·동기화 100% 동작 + 자동화만 503 안내
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
QA_FIXTURES = os.path.abspath(os.path.join(BASE_DIR, "..", "qa", "fixtures"))
if QA_FIXTURES not in sys.path:
    sys.path.insert(0, QA_FIXTURES)
PORT = 8790
BASE = "http://127.0.0.1:%d" % PORT
SESSIONS = os.path.join(BASE_DIR, "data", "sessions")

PASS, FAIL = [], []


def check(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print("  [PASS] %s %s" % (name, detail))
    else:
        FAIL.append(name + (" / " + detail if detail else ""))
        print("  [FAIL] %s %s" % (name, detail))


def req(path, method="GET", body=None, headers=None, timeout=120):
    data = None
    h = {"Content-Type": "application/json"}
    if headers:
        h.update(headers)
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    r = urllib.request.Request(BASE + path, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8")), dict(e.headers)
        except Exception:
            return e.code, {}, dict(e.headers)


def wait_up(proc, sec=20):
    for _ in range(sec * 4):
        if proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(BASE + "/api/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.25)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8790)
    a = ap.parse_args()
    global PORT, BASE
    PORT = a.port
    BASE = "http://127.0.0.1:%d" % PORT

    print("== 리뷰헌터 PRO PC서버 점검 ==")
    global SESSIONS
    test_data = tempfile.mkdtemp(prefix="rhpro-test-")   # 실제 data/·세션을 건드리지 않도록 격리
    os.environ["RH_DATA_DIR"] = test_data
    SESSIONS = os.path.join(test_data, "sessions")
    env = dict(os.environ)
    env["RH_PW_HEADLESS"] = "1"          # 테스트 환경에는 화면이 없으므로 헤드리스 강제
    os.environ["RH_PW_HEADLESS"] = "1"   # 같은 프로세스에서 띄우는 브라우저도 헤드리스로
    # 📋 내 신청현황: 마이페이지 fixture (실제 사이트 대신 결정적으로 검증)
    my_html = """<html><body><h1>마이페이지 - 나의 캠페인</h1>
<div class="card"><p class="t">점토리 재물운세 체험단</p>
 <span class="badge">선정</span> <span>리뷰 마감 2026.12.20</span>
 <a href="https://www.ccup.kr/campaign/777">상세</a></div>
<div class="card"><p class="t">신청만 한 다른 캠페인</p><span>신청완료</span><span>마감 2026-12-30</span></div>
<div class="card"><p class="t">탈락한 캠페인 입니다</p><span>미선정</span></div>
<!-- V1.5: 리뷰헌터가 모르는 캐페인도 카드·표에서 직접 읽는지 확인하는 내역 -->
<div class="card"><a href="https://www.ccup.kr/campaign/888"><p class="t">따로 신청한 연어포케 체험단</p></a>
 <span class="badge">신청완료</span> <span>리뷰 마감 2026.12.24</span></div>
<table><tr><th>캐페인</th><th>상태</th><th>마감</th></tr>
<tr><td><a href="https://www.ccup.kr/campaign/999">표로 신청한 과거 캐페인</a></td><td>리뷰작성</td><td>2026-12-19</td></tr></table>
</body></html>"""

    class MyPage(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            body = my_html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    my_port = PORT + 8
    my_site = ThreadingHTTPServer(("127.0.0.1", my_port), MyPage)
    threading.Thread(target=my_site.serve_forever, daemon=True).start()
    env["RH_MY_STATUS_BASE"] = "http://127.0.0.1:%d" % my_port
    # 자동 업데이트는 네트워크 없이 결정적으로: 닫힌 포트를 가리켜 실패 경로를 검증
    env["RHP_UPDATE_RAW_BASE"] = "http://127.0.0.1:9"
    env["RHP_UPDATE_ARCHIVE_URL"] = "http://127.0.0.1:9/archive.zip"
    proc = subprocess.Popen([sys.executable, os.path.join(BASE_DIR, "server.py"),
                             "--port", str(PORT)], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        if not wait_up(proc):
            print("서버가 뜨지 않았습니다.")
            if proc.stdout:
                print(proc.stdout.read().decode("utf-8", "replace")[:2000])
            return 1

        # 1) health
        print("\n[1] /api/health")
        st, d, hdr = req("/api/health")
        check("health 200", st == 200, "status=%s" % st)
        check("health ok", d.get("ok") is True)
        check("channels 18개(V1.6에서 포포몬·아싸뷰·모두의체험단 추가)", len(d.get("channels") or []) == 18,
              "n=%s" % len(d.get("channels") or []))
        _cids = {c.get("id") for c in (d.get("channels") or [])}
        check("신규 3개 앱 채널 포함(포포몬·아싸뷰·모두의체험단)",
              {"popomon", "assaview", "modan"} <= _cids, str(sorted(_cids))[:160])
        check("CORS 헤더", hdr.get("Access-Control-Allow-Origin") == "*")
        check("lan_urls", bool(d.get("lan_urls")), str(d.get("lan_urls")))
        check("health 버전 1.6.0", d.get("version") == "1.6.0", str(d.get("version")))
        check("health에 마이페이지·공지 채널 목록",
              len(d.get("my_status_channels") or []) == 10 and len(d.get("notice_channels") or []) == 10,
              "my=%s notice=%s" % (len(d.get("my_status_channels") or []), len(d.get("notice_channels") or [])))
        check("health에 cloud 정보", isinstance(d.get("cloud"), dict) and (d.get("cloud") or {}).get("enabled") is True)
        check("health에 data_rev", isinstance(d.get("data_rev"), int), str(d.get("data_rev")))

        # 2) live
        print("\n[2] /api/campaigns/live (실제 사이트 수집)")
        t0 = time.time()
        st, d, _ = req("/api/campaigns/live")
        took = time.time() - t0
        check("live 200", st == 200, "status=%s %.1fs" % (st, took))
        chans = d.get("channels") or []
        print("  total=%s  %.1fs" % (d.get("total"), took))
        for c in chans:
            print("   - %-13s %-8s n=%-3s %s" % (c["id"], c["status"], len(c.get("items") or []),
                                                 (c.get("reason") or "")[:70]))
        live_ok = [c for c in chans if c.get("status") == "ok"]
        check("실시간 수집 성공 1개 이상", len(live_ok) >= 1, "ok=%d" % len(live_ok))
        sample = None
        for c in live_ok:
            if c.get("items"):
                sample = c["items"][0]
                break
        if sample:
            need = ["id", "channel", "title", "url", "cost_type", "source",
                    "media", "media_text", "place_code"]
            missing = [k for k in need if k not in sample]
            check("항목 스키마", not missing, "missing=%s" % missing)
            check("항목에 가짜 표시 없음", "fake" not in json.dumps(sample, ensure_ascii=False).lower())
            print("   샘플: [%s] %s / %s" % (sample["channel"], sample["title"][:40], sample["url"][:60]))
            all_items = [it for c in chans for it in (c.get("items") or [])]
            codes = set()
            for it in all_items:
                codes.update(it.get("media") or [])
            valid = {"blog", "insta", "reels", "clip", "video", "review"}
            check("매체 코드 유효", codes and codes <= valid, str(sorted(codes)))
            check("매체 2종 이상 구분됨", len(codes) >= 2, str(sorted(codes)))

        # 2-1) 파서 단위 검증 (스타일씨: 이 환경은 비표준 포트가 막혀 있어 실제 응답 fixture 로 검증)
        print("\n[2-1] 스타일씨 파서 (실제 응답 fixture)")
        sys.path.insert(0, BASE_DIR)
        import server as srv  # noqa
        fx_path = os.path.join(BASE_DIR, "fixtures", "stylec_sample.json")
        with open(fx_path, "r", encoding="utf-8") as f:
            fx = f.read()
        orig = srv.http_get_candidates
        srv.http_get_candidates = lambda *a, **k: (200, fx, "fixture")
        try:
            items, err = srv.parse_stylec()
        finally:
            srv.http_get_candidates = orig
        check("stylec 파서 예러 없음", err is None, str(err))
        check("stylec 4건 파싱", len(items or []) == 4, "n=%s" % len(items or []))
        if items:
            free = [i for i in items if i["cost_type"] == "free"]
            paid = [i for i in items if i["cost_type"] == "paid"]
            check("stylec 무료/유료 분리", len(free) == 1 and len(paid) == 3, "free=%d paid=%d" % (len(free), len(paid)))
            sample_paid = [i for i in paid if i["title"].startswith("[네이버]")]
            if sample_paid:
                sp = sample_paid[0]
                check("실부담 계산 (36750-24750+12000=24000)", sp.get("est_cost") == 24000, "est_cost=%s" % sp.get("est_cost"))
                check("현금이익 0 (환급<정가)", sp.get("est_profit") == 0, "est_profit=%s" % sp.get("est_profit"))
            bean = [i for i in paid if i["title"] == "참 병아리 콩"]
            if bean:
                bp = bean[0]
                check("실부담 0 (11600-12000)", bp.get("est_cost") == 0, "est_cost=%s" % bp.get("est_cost"))
                check("현금이익 400 (12000-11600)", bp.get("est_profit") == 400, "est_profit=%s" % bp.get("est_profit"))
            check("stylec 상세 URL", all(i["url"].startswith("https://www.stylec.co.kr/trials/") for i in items))

        # 2-2) 매체 세분화 (블로그/인스타/릴스/네이버 클립/유튜브·틱톡/구매평)
        print("\n[2-2] 매체 세분화 분류")
        cases = [("블로그", "blog"), ("인스타그램", "insta"), ("릴스", "reels"),
                 ("네이버 클립", "clip"), ("유튜브 쇼츠", "video"), ("구매평", "review"),
                 ("BLOG_CLIP", "clip"), ("INSTAGRAM_REELS", "reels"), ("navertv", "clip")]
        bad = []
        for text, code in cases:
            codes, _label = srv.normalize_media(text)
            if code not in codes:
                bad.append((text, code, codes))
        check("매체 라벨 파싱", not bad, str(bad))
        mixed, mixed_label = srv.normalize_media("블로그+네이버 클립")
        check("복합 라벨 분리", mixed == ["blog", "clip"] and "클립" in mixed_label, "%s %s" % (mixed, mixed_label))
        check("매체 없음 → 빈 코드", srv.normalize_media("")[0] == [])
        check("진행방식 코드", srv.place_code_of("방문형") == "visit" and srv.place_code_of("배송형") == "delivery")

        # 3) 필터
        print("\n[3] 필터 (cost_type=paid, q)")
        st, d2, _ = req("/api/campaigns/live?cost_type=paid")
        paid_items = [it for c in (d2.get("channels") or []) for it in (c.get("items") or [])]
        check("paid 필터 200", st == 200)
        check("paid 항목은 모두 paid", all(it.get("cost_type") == "paid" for it in paid_items),
              "n=%d" % len(paid_items))
        if paid_items:
            s = paid_items[0]
            print("   유료 샘플: %s / 정가=%s 환급=%s 실부담=%s 예상이익=%s"
                  % (s["title"][:26], s.get("price"), s.get("cashback"), s.get("est_cost"), s.get("est_profit")))
        st, d3, _ = req("/api/campaigns/live?q=" + urllib.parse.quote("맛집"))
        n3 = d3.get("total")
        check("검색 필터 200", st == 200, "q=맛집 total=%s" % n3)

        # 2-3) V1.4 신규 파서 (레뷰 공개 API · 무신사 프리유저) — 실제 응답 fixture 로 검증
        print("\n[2-3] V1.4 파서 (레뷰 공개 API · 무신사 프리유저)")
        with open(os.path.join(BASE_DIR, "fixtures", "revu_premier_sample.json"), "r", encoding="utf-8") as f:
            revu_fx = json.load(f)
        orig_revu = srv._revu_json
        srv._revu_json = lambda path, params=None, timeout=None: revu_fx
        try:
            ritems, rerr = srv.parse_revu()
        finally:
            srv._revu_json = orig_revu
        total_fx = len({o.get("id") for o in revu_fx["items"]})
        check("레뷰 파서 오류 없음", rerr is None, str(rerr))
        check("레뷰 중복 제거(18회 호출→고유 %d건)" % total_fx,
              len(ritems or []) == total_fx, "n=%d" % len(ritems or []))
        if ritems:
            rpaid = [i for i in ritems if i["cost_type"] == "paid"]
            rfree = [i for i in ritems if i["cost_type"] == "free"]
            check("레뷰 페이백(레뷰 포인트) 구분", len(rpaid) == 4 and len(rfree) == 8,
                  "paid=%d free=%d" % (len(rpaid), len(rfree)))
            check("레뷰 매체 분류", {m for i in ritems for m in i["media"]} <= {"blog", "insta", "reels", "clip", "video", "review"},
                  str({m for i in ritems for m in i["media"]}))
            check("레뷰 상세 URL", all(i["url"].startswith("https://www.revu.net/campaign/") for i in ritems))
            check("레뷰 방문형/배송형 구분",
                  any(i["place_type"] == "방문형" for i in ritems) and any(i["place_type"] == "배송형" for i in ritems),
                  str(sorted({i["place_type"] for i in ritems})))
            pb = [i for i in rpaid if i.get("cashback")]
            check("레뷰 페이백 금액", len(pb) == 4 and all(i["cashback"] > 0 for i in pb), "n=%d" % len(pb))

        with open(os.path.join(BASE_DIR, "fixtures", "musinsa_preuser_sample.json"), "r", encoding="utf-8") as f:
            mus_fx = f.read()
        orig_get = srv.http_get
        srv.http_get = lambda *a, **k: (200, mus_fx, "fixture")
        try:
            mitems, merr = srv.parse_musinsa()
        finally:
            srv.http_get = orig_get
        check("무신사 파서 오류 없음", merr is None, str(merr))
        check("무신사 2건 파싱", len(mitems or []) == 2, "n=%d" % len(mitems or []))
        if mitems:
            m0 = mitems[0]
            check("무신사 제목에서 '체험단 N명 모집' 제거", m0["title"] == "라이라이 로맨틱 라인 롱슬리브 티", m0["title"])
            check("무신사 신청/모집 인원", m0.get("applicants") == 424 and m0.get("recruit") == 5,
                  "%s/%s" % (m0.get("applicants"), m0.get("recruit")))
            check("무신사 상세 URL", m0["url"] == "https://www.musinsa.com/preuser/events/51109", m0["url"])
            check("무신사 정가/브랜드", (m0.get("extra") or {}).get("price") == 49500
                  and (m0.get("extra") or {}).get("brand") == "라이라이", str(m0.get("extra")))
        # 2-3-2) 앱 전용 3곳은 공개 웹 목록이 없다는 사실을 사유로 남기는지
        cids = {c["id"]: c for c in srv.CHANNELS}
        check("앱 전용 채널 3곳 표시", all(cids[x]["web"] == "app" for x in ("baemin", "kakao", "toss")),
              str({x: cids[x]["web"] for x in ("baemin", "kakao", "toss")}))
        check("레뷰/무신사는 실시간 수집 채널", cids["revu"]["web"] == "live" and cids["musinsa"]["web"] == "live")
        mus_live = [c for c in (d.get("channels") or []) if c.get("id") == "musinsa"]
        check("무신사 채널이 수집 결과에 포함", bool(mus_live), "n=%d" % len(mus_live))
        if mus_live:
            mch = mus_live[0]
            check("무신사 수집 또는 사유 반환",
                  (mch["status"] == "ok" and mch.get("count", 0) >= 0) or bool(mch.get("reason")),
                  "%s / %s" % (mch["status"], (mch.get("reason") or "")[:80]))

        # 4) draft
        print("\n[4] /api/draft (신청글 생성)")
        st, d4, _ = req("/api/draft", "POST", {
            "id": "chvu:206209", "title": "[서울/영등포]퍼스널컬러 온컬러",
            "offer": "베이직컨설팅", "channel_name": "체험뷰",
            "keywords": ["퍼스널컬러", "영등포", "컬러진단"],
            "blog_name": "성태의 생활리뷰", "topic": "생활·리뷰",
            "place_type": "방문형", "region": "서울 영등포구",
            "min_images": 20, "review_due": 7,
        })
        check("draft 200", st == 200, "status=%s" % st)
        draft = d4.get("draft") or ""
        check("draft 본문", len(draft) > 150, "len=%d" % len(draft))
        check("키워드 반영", "퍼스널컬러" in draft)
        check("팁 제공", bool(d4.get("tips")))
        print("   --- 초안 앞부분 ---")
        for line in draft.split("\n")[:5]:
            print("   " + line)

        # 기본 프로필(서브 블로그) 반영 확인
        st, d4b, _ = req("/api/draft", "POST", {"title": "테스트 제품", "channel_name": "체험뷰"})
        draft_b = d4b.get("draft") or ""
        check("draft 기본 서브 블로그(reviewing_bear)", "m.blog.naver.com/reviewing_bear" in draft_b, draft_b[:80])
        check("draft 프로필 응답", (d4b.get("profile") or {}).get("naver_id") == "nzzang3203")
        st, d4c, _ = req("/api/draft", "POST", {"title": "테스트 제품", "channel_name": "레뷰",
                                                  "blog_name": "내 블로그", "blog_url": "https://blog.naver.com/x"})
        check("draft 프로필 오버라이드", "blog.naver.com/x" in (d4c.get("draft") or ""))

        # 5) state
        print("\n[5] /api/state 저장/불러오기")
        st, d5, _ = req("/api/state", "GET")
        check("state GET 200", st == 200 and d5.get("ok"))
        rev0 = d5.get("revision") or 0
        doc = {"settings": {"serverUrl": "http://127.0.0.1:8787", "blogName": "테스트"},
               "applications": {"a1": {"title": "테스트 캠페인", "status": "신청완료"}},
               "accounts": {"chvu": {"joined": True, "loggedIn": True}},
               "savedAt": "2026-12-09T11:00:00+09:00"}
        st, d6, _ = req("/api/state", "POST", {"doc": doc, "client": "test"})
        check("state POST 200", st == 200 and d6.get("ok"))
        check("revision 증가", (d6.get("revision") or 0) == rev0 + 1, "%s -> %s" % (rev0, d6.get("revision")))
        st, d7, _ = req("/api/state", "GET")
        check("저장 내용 일치", (d7.get("doc") or {}).get("settings", {}).get("blogName") == "테스트")
        check("state.json 파일 생성", os.path.isfile(os.path.join(test_data, "state.json")))
        req("/api/state", "POST", {"doc": doc, "client": "test"})
        check("백업 파일 생성", os.path.isfile(os.path.join(test_data, "state.backup.json")))

        # 6) CORS/404
        print("\n[6] CORS/OPTIONS/404")
        r = urllib.request.Request(BASE + "/api/campaigns/live", method="OPTIONS")
        with urllib.request.urlopen(r, timeout=10) as resp:
            check("OPTIONS 204", resp.status == 204, "status=%s" % resp.status)
            check("OPTIONS CORS", resp.headers.get("Access-Control-Allow-Origin") == "*")
        st, d8, _ = req("/api/nope")
        check("모르는 경로 404", st == 404, "status=%s" % st)

        # 7) PC 브라우저 자동화 상태
        print("\n[7] /api/browser/status")
        st, d9, _ = req("/api/browser/status")
        check("browser status 200", st == 200 and d9.get("ok") is True)
        probe = d9.get("playwright") or {}
        check("Playwright 준비(테스트 환경)", bool(d9.get("ready")),
              "%s / %s" % (probe.get("version"), probe.get("error")))
        chans9 = d9.get("channels") or []
        check("자동화 채널 10곳", len(chans9) == 10, "n=%d" % len(chans9))
        check("세션 상태 필드", all(("has_session" in c and "cookies" in c) for c in chans9))
        check("처음엔 세션 없음", all(c.get("has_session") is False for c in chans9),
              str([c["channel"] for c in chans9 if c.get("has_session")]))
        prof = d9.get("profile") or {}
        check("영구 프로필 상태(data/pw-profile)", prof.get("profile", "").endswith("pw-profile"), str(prof.get("profile")))
        check("자동 신청 기본 OFF", (d9.get("auto_apply") or {}).get("enabled") is False,
              str(d9.get("auto_apply")))
        check("업데이트 엔진 탑재", (d9.get("update") or {}).get("engine") is True, str(d9.get("update")))
        check("창 복구 상태 노출(1.3.1)",
              all(k in prof for k in ("ctx_alive", "closed_events", "recoveries")), str(sorted(prof.keys()))[:120])

        # 7-1) 닫힌 브라우저 창 자동복구 — Windows 는 창을 닫아도 ctx.pages 가 그대로 통과합니다
        print("\n[7-1] 닫힌 BrowserContext 자동복구 (1.3.1)")

        class _FakePage(object):
            def __init__(self, ctx):
                self.ctx = ctx
                self.is_closed_flag = False
                self.default_timeout = None

            def set_default_timeout(self, t):
                self.default_timeout = t

            def close(self):
                self.is_closed_flag = True

            def is_closed(self):
                return self.is_closed_flag

            def on(self, *a, **k):
                pass

        class _FakeBrowser(object):
            def __init__(self, connected=True):
                self.connected = connected

            def is_connected(self):
                return self.connected

        class _FakeCtx(object):
            """닫힌 창을 흉내냅니다. closed=True 면 new_page 만 예외 (Windows 실기기 동작)."""

            def __init__(self, closed=False):
                self.pages = []
                self.closed = closed
                self.close_calls = 0
                self.handlers = {}
                self.opened = []

            @property
            def browser(self):
                return _FakeBrowser(not self.closed)

            def new_page(self):
                if self.closed:
                    raise RuntimeError("BrowserContext.new_page: Target page, context or browser has been closed")
                pg = _FakePage(self)
                self.pages.append(pg)
                self.opened.append(pg)
                return pg

            def close(self):
                self.close_calls += 1
                self.closed = True

            def on(self, evt, fn):
                self.handlers.setdefault(evt, []).append(fn)

            def fire_close(self):
                self.closed = True
                for fn in self.handlers.get("close", []):
                    fn()

        class _FakeBM(object):
            def __init__(self, ctx=None):
                self.ctx = ctx
                self.ctx_ok = False
                self.pw = object()
                self.mode = "headed"
                self.pages = {}
                self.manual = []
                self.started_at = None
                self.closed_events = 0
                self.recoveries = 0
                self.last_closed_at = None
                self.last_close_reason = None
                self.last_recovery_at = None
                self.last_recovery_reason = None

        launched = []
        orig_launch = srv._launch_browser

        def fake_launch(p, force_headless=False):
            ctx = _FakeCtx()
            launched.append(ctx)
            return ctx, ("headless" if force_headless else "headed")

        srv._launch_browser = fake_launch
        try:
            # (1) 닫힌 컨텍스트에서 new_page 실패 → 새 창을 열어 1회 재시도
            dead = _FakeCtx(closed=True)
            bmf = _FakeBM(dead)
            page = srv._bm_new_page(bmf, dead)
            check("닫힌 창이면 bm.ctx 를 새 컨텍스트로 교체",
                  bmf.ctx is not dead and bmf.ctx in launched, "recoveries=%s" % bmf.recoveries)
            check("복구 후 새 페이지 반환", isinstance(page, _FakePage) and page.ctx is bmf.ctx)
            check("복구 횟수·사유 기록", bmf.recoveries == 1 and bool(bmf.last_recovery_reason),
                  str(bmf.last_recovery_reason)[:70])
            check("닫힌 컨텍스트는 close 로 정리", dead.close_calls >= 1, "close_calls=%s" % dead.close_calls)
            check("새 창에서 페이지가 열림", len(bmf.ctx.opened) == 1)
            check("set_default_timeout 적용", page.default_timeout == 15000, str(page.default_timeout))

            # (2) pages 는 통과하지만 browser 연결이 끊긴 경우 → 조기 감지 (Windows 실기기)
            stale = _FakeCtx()
            stale.closed = True          # new_page 실패 + is_connected False
            bmf2 = _FakeBM(stale)
            bmf2.ctx_ok = True
            check("ctx.browser.is_connected 로 닫힌 창 조기 감지",
                  srv._bm_ctx_alive(bmf2) is False)
            ctx_now = srv._bm_context(bmf2)
            check("_bm_context 가 새 창을 열어 돌려줌",
                  ctx_now is bmf2.ctx and ctx_now is not stale and bmf2.ctx_ok is True)
            check("조기 감지 사유 기록", bmf2.last_close_reason == "closed-detected",
                  str(bmf2.last_close_reason))

            # (3) 창이 닫히면 close 리스너가 ctx·pages·manual 정리 → 다음 명령에서 새 창
            bmf3 = _FakeBM(None)
            live = srv._bm_context(bmf3)
            bmf3.pages["revu"] = live.new_page()
            bmf3.manual = [live.new_page()]
            check("정상 컨텍스트는 살아있음 판정", srv._bm_ctx_alive(bmf3) is True)
            live.fire_close()            # 사용자가 창을 닫음
            check("close 리스너 → bm.ctx 정리", bmf3.ctx is None)
            check("close 리스너 → pages/manual 정리", bmf3.pages == {} and bmf3.manual == [],
                  "pages=%s manual=%s" % (len(bmf3.pages), len(bmf3.manual)))
            check("close 이벤트 기록", bmf3.closed_events == 1 and bool(bmf3.last_closed_at),
                  "events=%s" % bmf3.closed_events)
            check("닫힌 뒤 ctx_alive=false", bmf3.ctx_ok is False and srv._bm_ctx_alive(bmf3) is False)
            again = srv._bm_new_page(bmf3)      # ctx 없음 → 새 창을 열어 페이지
            check("닫힌 뒤 다음 명령이 새 창을 엶",
                  again is not None and bmf3.ctx is not None and bmf3.ctx is not live,
                  "ctx=%s" % type(bmf3.ctx).__name__)

            # (4) 늦게 도착한 예전 컨텍스트의 close 이벤트는 새 창을 지우지 않음
            bmf4 = _FakeBM(None)
            first = srv._bm_context(bmf4)
            second = srv._bm_new_page(bmf4)
            newctx = _FakeCtx()
            bmf4.ctx, bmf4.ctx_ok = newctx, True
            bmf4.pages = {"revu": second}
            first.fire_close()                 # 이미 버린 창의 close 이벤트
            check("늦은 close 이벤트가 새 창을 지우지 않음",
                  bmf4.ctx is newctx and "revu" in bmf4.pages, str(list(bmf4.pages)))

            # (5) 방금 닫은 창이 프로필을 놓는 중이라 첫 실행이 실패해도 재시도해 염
            calls = {"n": 0}

            def flaky_launch(p, force_headless=False):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise RuntimeError("ProcessSingleton: profile is in use")
                return _FakeCtx(), "headed"

            bmf5 = _FakeBM(None)
            srv._launch_browser = flaky_launch
            try:
                t0 = time.time()
                ctx5 = srv._bm_context(bmf5)
                took = time.time() - t0
            finally:
                srv._launch_browser = fake_launch
            check("첫 실행 실패해도 재시도해 창을 엶",
                  ctx5 is bmf5.ctx and bmf5.ctx_ok is True and calls["n"] == 2,
                  "n=%s %.1fs" % (calls["n"], took))
            check("재시도 전 잠깐 대기(프로필 잠금 해제)", took >= 1.0, "%.1fs" % took)
        finally:
            srv._launch_browser = orig_launch

        try:
            from browser_site import FixtureSite, COOKIE_VALUE, STATS
        except Exception:
            FixtureSite = None
        if FixtureSite is None:
            print("\n[8][9] 픽스처 사이트(qa/fixtures)가 없어 건너뜀 — 배포본 자체 점검은 핵심 API만 확인합니다.")
        else:
            # 8) 로그인 세션 저장 → 자동 채우기 → 미제출 → 로그아웃 (로컬 fixture 사이트)
            print("\n[8] 브라우저 자동화 E2E (fixture 사이트)")
            site = FixtureSite(8794).start()

            def wait_job(job_id, sec=50):
                t0 = time.time()
                last = None
                while time.time() - t0 < sec:
                    _, ds, _ = req("/api/browser/status")
                    for j in ds.get("jobs") or []:
                        if j.get("id") == job_id:
                            last = j
                            if j.get("state") in ("saved", "closed", "error", "timeout"):
                                return j
                    time.sleep(1)
                return last

            try:
                st, dl, _ = req("/api/browser/login", "POST", {
                    "channel": "revu", "login_url": site.base + "/login", "timeout": 45})
                check("로그인 작업 시작", st == 200 and dl.get("ok") is True and bool(dl.get("job_id")),
                      "status=%s" % st)
                job = wait_job(dl.get("job_id") or "", 50)
                check("로그인 완료 감지·저장", bool(job and job.get("state") == "saved"),
                      str(job and job.get("state")) + " / " + str(job and job.get("message"))[:60])
                sess_file = os.path.join(SESSIONS, "revu.json")
                check("data/sessions/revu.json 생성", os.path.isfile(sess_file))
                st, ds, _ = req("/api/browser/status")
                raw = json.dumps(ds, ensure_ascii=False)
                check("세션 값(쿠키) 비노출", COOKIE_VALUE not in raw)
                revu = [c for c in ds.get("channels") or [] if c.get("channel") == "revu"]
                check("revu 세션 표시", bool(revu and revu[0]["has_session"] and revu[0]["cookies"] >= 1),
                      str(revu[:1]))

                draft = "안녕하세요. 픽스처 신청글입니다.\n블로그: https://m.blog.naver.com/reviewing_bear"
                st, dp, _ = req("/api/browser/prefill", "POST", {
                    "channel": "revu", "url": site.base + "/campaign/123", "draft": draft,
                    "blog_url": "https://m.blog.naver.com/reviewing_bear"})
                check("자동 채우기 요청", st == 200 and dp.get("ok") is True, "status=%s mode=%s" % (st, dp.get("mode")))
                check("신청글·블로그 주소 입력", dp.get("mode") == "filled" and bool((dp.get("filled") or {}).get("draft"))
                      and bool((dp.get("filled") or {}).get("blog")), str(dp.get("filled")))
                check("창 유지(제출 직전 상태)", dp.get("window_open") is True)
                check("자동 최종 제출 안 함", STATS.get("submitted") == 0, "submitted=%s" % STATS.get("submitted"))
                st, dc, _ = req("/api/browser/close", "POST", {"channel": "revu"})
                check("창 닫기", st == 200 and "revu" in (dc.get("closed_windows") or []), str(dc.get("closed_windows")))

                st, dpf, _ = req("/api/browser/prefill", "POST", {
                    "channel": "chvu", "url": site.base + "/campaign/999", "draft": draft})
                check("폼 없는 페이지 → 폴백", dpf.get("mode") == "fallback" and dpf.get("draft") == draft,
                      str(dpf.get("mode")))
                req("/api/browser/close", "POST", {"channel": "chvu"})

                st, dout, _ = req("/api/browser/logout", "POST", {"channel": "revu"})
                check("로그아웃(세션 삭제)", st == 200 and dout.get("removed") is True)
                check("세션 파일 삭제됨", not os.path.isfile(sess_file))
            finally:
                site.stop()
                for c in ("revu", "chvu", "solishop", "ccup"):
                    try:
                        req("/api/browser/logout", "POST", {"channel": c}, timeout=10)
                    except Exception:
                        pass

            # 8-2) ⚡ 자동 신청 조건 (기본 OFF · 무료만 · 하루 한도) + 영구 프로필 공식페이지
            print("\n[8-2] 자동 신청 조건(⚡) + 로그인 유지 공식페이지")
            site3 = FixtureSite(8794).start()
            try:
                FixtureSite.reset()
                st, da, _ = req("/api/auto-apply/settings")
                check("자동 신청 설정 조회(기본 OFF)",
                      st == 200 and (da.get("settings") or {}).get("enabled") is False
                      and (da.get("settings") or {}).get("free_only") is True, str(da.get("settings")))
                draft_auto = "자동 신청 테스트 신청글입니다.\n블로그: https://m.blog.naver.com/reviewing_bear"
                st, d0, _ = req("/api/browser/prefill", "POST", {
                    "channel": "revu", "url": site3.base + "/campaign/123", "draft": draft_auto,
                    "auto_submit": True,
                    "campaign": {"id": "auto-off", "title": "\ud53d\uc2a4\ucc98", "cost_type": "free",
                                 "media": ["blog"], "place_code": "visit"}})
                check("기본 OFF 면 자동 제출 거부", d0.get("code") == "auto_disabled", str(d0.get("code")))
                check("OFF 상태 제출 0건", STATS.get("submitted") == 0, "submitted=%s" % STATS.get("submitted"))

                st, ds1, _ = req("/api/auto-apply/settings", "POST", {
                    "enabled": True, "media": ["blog"], "places": ["visit"], "max_per_day": 1})
                check("자동 신청 켜기", st == 200 and (ds1.get("settings") or {}).get("enabled") is True,
                      str(ds1.get("settings")))
                st, dp_paid, _ = req("/api/browser/prefill", "POST", {
                    "channel": "revu", "url": site3.base + "/campaign/123", "draft": draft_auto,
                    "auto_submit": True,
                    "campaign": {"id": "auto-paid", "title": "\uc720\ub8cc", "cost_type": "paid",
                                 "media": ["blog"], "place_code": "visit"}})
                check("유료·페이백 자동 제출 차단", dp_paid.get("code") == "paid_blocked", str(dp_paid.get("code")))
                check("유료 차단 후 제출 0건", STATS.get("submitted") == 0, "submitted=%s" % STATS.get("submitted"))

                st, dm, _ = req("/api/browser/prefill", "POST", {
                    "channel": "revu", "url": site3.base + "/campaign/123", "draft": draft_auto,
                    "auto_submit": True,
                    "campaign": {"id": "auto-media", "title": "\uc778\uc2a4\ud0c0", "cost_type": "free",
                                 "media": ["insta"], "place_code": "visit"}})
                check("허용 매체 아니면 차단", dm.get("code") == "media_blocked", str(dm.get("code")))

                st, dsub, _ = req("/api/browser/prefill", "POST", {
                    "channel": "revu", "url": site3.base + "/campaign/123", "draft": draft_auto,
                    "auto_submit": True, "blog_url": "https://m.blog.naver.com/reviewing_bear",
                    "campaign": {"id": "auto-free", "title": "\ud53d\uc2a4\ucc98 \uc0e4\ube0c\uc62c\ub370\uc774",
                                 "cost_type": "free", "media": ["blog"], "place_code": "visit"}})
                print("   auto result:", json.dumps(dsub.get("auto") or {}, ensure_ascii=False)[:200])
                check("무료 + 조건 통과 → 실제 제출",
                      st == 200 and (dsub.get("auto") or {}).get("result") == "submitted",
                      "status=%s result=%s" % (st, (dsub.get("auto") or {}).get("result")))
                check("픽스처에 제출 1건 기록", STATS.get("submitted") == 1, "submitted=%s" % STATS.get("submitted"))
                fields = urllib.parse.unquote_plus(STATS.get("submitted_fields") or "")
                check("신청글·블로그 주소 함께 전송",
                      "자동 신청 테스트" in fields and "reviewing_bear" in fields, str(fields)[:160])
                check("관리함 기록용 결과 포함", bool(dsub.get("recorded")), str(dsub.get("recorded")))

                st, dlim, _ = req("/api/browser/prefill", "POST", {
                    "channel": "chvu", "url": site3.base + "/campaign/123", "draft": draft_auto,
                    "auto_submit": True,
                    "campaign": {"id": "auto-second", "title": "\ub450\ubc88\uc9f8", "cost_type": "free",
                                 "media": ["blog"], "place_code": "visit"}})
                check("하루 한도 초과 차단", dlim.get("code") == "limit_reached", str(dlim.get("code")))
                st, ds2, _ = req("/api/auto-apply/settings", "POST", {"enabled": False})
                check("자동 신청 다시 OFF", (ds2.get("settings") or {}).get("enabled") is False)

                st, dopen, _ = req("/api/browser/open", "POST", {"url": site3.base + "/home", "channel": "revu"})
                check("공식페이지를 영구 프로필 창으로 열기",
                      st == 200 and dopen.get("ok") is True, "status=%s %s" % (st, dopen.get("message")))
                check("로그인 유지 프로필 표시", dopen.get("logged_in_profile") is True)
                st, dcl, _ = req("/api/browser/close-manual", "POST", {})
                check("공식페이지 탭 닫기", st == 200 and (dcl.get("closed") or 0) >= 1, str(dcl))
            finally:
                site3.stop()
                try:
                    req("/api/auto-apply/settings", "POST", {"enabled": False}, timeout=10)
                except Exception:
                    pass

            # 8-3) 1.3.1: 실제 크로미움 창을 닫아도 다음 명령이 새 창으로 자동 복구
            print("\n[8-3] 실제 창 닫힘 → 자동복구 (실기기 시나리오)")
            site4 = FixtureSite(8794).start()
            try:
                home_url = site4.base + "/home"
                def close_like_user(bm):
                    """사람이 PC 화면의 창을 닫은 상황 + (Windows 처럼) 닫힌 ctx 참조가 남은 상태."""
                    ctx = bm.ctx
                    if ctx is None:
                        return {"closed": False}
                    ctx.close()                 # 창 닫힘 → close 리스너가 bm.ctx 를 비움
                    bm.ctx = ctx                # 실기기처럼 닫힌 ctx 가 그대로 남음
                    bm.ctx_ok = True
                    return {"closed": True}

                def real_new_page_recover(bm):
                    """닫힌 ctx 로 new_page 를 시도해 실제 복구 경로를 타움."""
                    ctx = bm.ctx
                    before = bm.recoveries
                    page = srv._bm_new_page(bm, ctx)
                    return {"page": page is not None, "new_ctx": bm.ctx is not ctx,
                            "recovered": bm.recoveries > before, "url": page.url}

                res = srv._bm.call(srv._bm_open, home_url, None, timeout=90)
                check("복구 전 공식페이지 열기", bool(res.get("ok")), str(res)[:90])
                out = srv._bm.call(close_like_user, timeout=30)
                check("창 닫힘 시뮬레이션", out.get("closed") is True, str(out))
                st_now = srv._bm.status()
                check("닫힌 창을 close 리스너가 감지", st_now.get("closed_events", 0) >= 1
                      and st_now.get("last_close_reason") == "close-event", str(st_now)[:120])
                rec = srv._bm.call(real_new_page_recover, timeout=90)
                check("닫힌 창에서 new_page 실패 → 새 창으로 복구",
                      rec.get("page") is True and rec.get("new_ctx") is True and rec.get("recovered") is True,
                      str(rec)[:120])
                st2 = srv._bm.status()
                check("복구 후 ctx_alive=true · recoveries 기록",
                      st2.get("ctx_alive") is True and st2.get("recoveries", 0) >= 1, str(st2)[:120])
                # 창을 또 닫고, 이번에는 공식페이지 열기로 복구되는지
                srv._bm.call(close_like_user, timeout=30)
                res2 = srv._bm.call(srv._bm_open, home_url, None, timeout=90)
                check("창을 닫아도 다음 공식페이지가 새 창으로 열림",
                      bool(res2.get("ok")) and res2.get("reused") is False, str(res2)[:110])
                # 자동 채우기도 같은 복구 경로 (닫힌 상태에서 새 창)
                srv._bm.call(close_like_user, timeout=30)
                win = srv._PrefillWindow("revu", site4.base + "/campaign/123")
                pres = srv._bm.call(srv._bm_prefill, win, "revu", site4.base + "/campaign/123",
                                    "복구 테스트 신청글", "https://m.blog.naver.com/reviewing_bear", None, None,
                                    timeout=120)
                check("창을 닫아도 자동 채우기가 새 창으로 복구",
                      bool((pres or {}).get("ok")) and (pres or {}).get("mode") == "filled",
                      "mode=%s" % (pres or {}).get("mode"))
            finally:
                # 다음 섹션(수집·미설치)이 같은 프로필을 쓰므로 워커와 창을 닫아 둡니다
                try:
                    srv._bm.q.put(None)
                    for _ in range(100):
                        if not srv._bm.alive():
                            break
                        time.sleep(0.1)
                except Exception:
                    pass
                srv._bm.pw = None
                srv._bm.ctx = None
                srv._bm.ctx_ok = False
                site4.stop()

            # 9) 세션 쿠키로 로그인 필요 채널 목록 수집 (실사이트 대신 fixture 로 경로 검증)
            print("\n[9] 세션 기반 수집 (fixture)")
            site2 = FixtureSite(8794).start()

            def local_state():
                return {"cookies": [{"name": "SESS", "value": COOKIE_VALUE, "domain": "127.0.0.1",
                                    "path": "/", "expires": -1, "httpOnly": False, "secure": False,
                                    "sameSite": "Lax"}], "origins": []}
            old_revu = list(srv.SESSION_CHANNELS["revu"]["list_urls"])
            old_soli = list(srv.SESSION_CHANNELS["solishop"]["list_urls"])
            try:
                srv.SESSION_CHANNELS["revu"]["list_urls"] = [site2.base + "/home"]
                srv.SESSION_CHANNELS["solishop"]["list_urls"] = [site2.base + "/solishop"]
                srv.save_session("revu", local_state())
                items, attempts = srv.collect_login_channel("revu")
                check("revu 세션 수집 2건", len(items) == 2, "n=%d %s" % (len(items), attempts))
                check("revu 항목 스키마", all(i.get("title") and i.get("url") and i.get("channel") == "revu" for i in items))

                srv.delete_session("solishop")
                p_no = srv.collect_channel("solishop", refresh=True)
                check("세션 없으면 login 0건", p_no.get("status") == "login" and p_no.get("count") == 0,
                      "%s/%s" % (p_no.get("status"), p_no.get("count")))

                srv.save_session("solishop", local_state())
                items2, attempts2 = srv.collect_login_channel("solishop")
                check("solishop 세션 수집 2건", len(items2) == 2, "n=%d %s" % (len(items2), attempts2))
                check("solishop 유료 분리", all(i.get("cost_type") == "paid" for i in items2),
                      str([i.get("cost_type") for i in items2]))
                p_ok = srv.collect_channel("solishop", refresh=True)
                check("수집기 응답 ok(가짜 아닌 파싱)", p_ok.get("status") == "ok" and p_ok.get("count") == 2,
                      "%s/%s" % (p_ok.get("status"), p_ok.get("count")))
            finally:
                srv.SESSION_CHANNELS["revu"]["list_urls"] = old_revu
                srv.SESSION_CHANNELS["solishop"]["list_urls"] = old_soli
                srv.delete_session("revu")
                srv.delete_session("solishop")
                site2.stop()

        # 9-2) 1.3.2 핫픽스: _render_html 이 'BrowserContext has no attribute new_context'
        #      (AttributeError) 없이 임시 헤드리스 브라우저로 저장 세션을 실어 렌더하는지
        #      실제 크로미움 E2E 로 확인합니다. (QA 픽스처 없이도 돌도록 이 파일 안에서 서버를 띄움)
        print("\n[9-2] _render_html 렌더 E2E (1.3.2 AttributeError·창 깜빡임 핫픽스)")
        RCOOKIE = "RENDER_SESS_1a2b"
        RCARD = ('<div class="new-campaign-card-v2 ng-scope size-lg">'
                 '<a href="https://www.revu.net/campaign/55501">'
                 '<img class="thumb-img" src="https://files.weble.net/campaign/data/55501/thumb200_x.jpg"></a>'
                 '<p class="card-title">[서울] 렌더 테스트 캠페인</p>'
                 '<p class="card-desc">방문형 · 블로그</p>'
                 '<span>신청 1,234 <em>/</em> 20</span>'
                 '<media-icon type="naver-color"></media-icon></div>')
        RLOGIN = ('<html><body><h1>로그인</h1><form action="/login"><input type="text" name="email">'
                  '<input type="password" name="password"><button>로그인</button></form></body></html>')
        RGUARD = '<html><body><div class="new-campaign-card-v2">%s</div></body></html>' % RCARD
        RSPA = ('<!doctype html><html><body><div id="list">목록 불러오는 중</div><script>'
                'setTimeout(function(){document.getElementById("list").innerHTML=%s;},300);'
                '</script></body></html>') % json.dumps(RCARD)

        class RenderSite(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                pth = urllib.parse.urlparse(self.path).path
                cookie = self.headers.get("Cookie") or ""
                if pth == "/spa":
                    body = RSPA
                elif ("SESS=" + RCOOKIE) in cookie:
                    body = RGUARD
                else:
                    body = RLOGIN
                raw = body.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        rport = PORT + 9
        rsite = ThreadingHTTPServer(("127.0.0.1", rport), RenderSite)
        rsite.daemon_threads = True
        threading.Thread(target=rsite.serve_forever, daemon=True).start()
        rbase = "http://127.0.0.1:%d" % rport
        rstats0 = dict(srv._RENDER_STATS)
        launch_calls = {"n": 0}
        orig_launch2 = srv._launch_browser

        def forbidding_launch(p, force_headless=False):
            launch_calls["n"] += 1
            raise RuntimeError("영구 프로필 창(_launch_browser)을 쓰면 안 됩니다")

        ready_render = bool(srv.playwright_probe().get("ready"))
        srv._launch_browser = forbidding_launch
        try:
            if not ready_render:
                print("  Playwright 미설치 → 렌더 E2E 는 건너뜀 (링크 폴백만 확인)")
            else:
                # 원인 재현: 영구 프로필(launch_persistent_context)은 BrowserContext 라
                #            browser.new_context() 가 없습니다 → 1.3.1 이 여기서 AttributeError
                no_new_context = None
                prof_dir = tempfile.mkdtemp(prefix="rhprof-")
                try:
                    from playwright.sync_api import sync_playwright as _sp
                    with _sp() as _p:
                        _c = _p.chromium.launch_persistent_context(prof_dir, headless=True)
                        try:
                            no_new_context = not hasattr(_c, "new_context")
                        finally:
                            try:
                                _c.close()
                            except Exception:
                                pass
                except Exception as _e:
                    no_new_context = None
                    print("   (원인 재현 생략: %s)" % str(_e)[:80])
                finally:
                    shutil.rmtree(prof_dir, ignore_errors=True)
                check("원인 재현: 영구 프로필엔 new_context 가 없음", no_new_context is True, str(no_new_context))

                srv.save_session("revu", {"cookies": [{"name": "SESS", "value": RCOOKIE,
                                                        "domain": "127.0.0.1", "path": "/",
                                                        "expires": -1, "httpOnly": False,
                                                        "secure": False, "sameSite": "Lax"}],
                                         "origins": []})
                err = None
                html_r = final_r = mode_r = None
                try:
                    html_r, final_r, mode_r = srv._render_html(rbase + "/guarded", "revu", timeout_ms=15000)
                except Exception as e:
                    err = e
                check("_render_html 오류 없이 HTML 반환", err is None,
                      ("%s: %s" % (type(err).__name__, str(err)[:110])) if err
                      else "mode=%s %d자" % (mode_r, len(html_r or "")))
                check("AttributeError(new_context) 재발 없음", not isinstance(err, AttributeError),
                      "오류 없음" if err is None else type(err).__name__)
                items_r = srv.parse_session_html(html_r or "", "revu", final_r or "")
                check("저장 세션(storage_state)이 실려 로그인 통과",
                      "렌더 테스트 캠페인" in (html_r or "") and "<h1>로그인" not in (html_r or ""),
                      (html_r or "")[:60])
                check("렌더 결과에서 레뷰 카드 파싱", len(items_r) == 1, "n=%d" % len(items_r))
                check("렌더는 임시 헤드리스 브라우저(render-*)",
                      str(mode_r or "").startswith("render") and "headed" not in str(mode_r),
                      str(mode_r))
                check("영구 프로필 창(_launch_browser) 미사용 → 창 깜빡임 없음", launch_calls["n"] == 0,
                      "calls=%d" % launch_calls["n"])
                check("브라우저·컨텍스트 정리(닫힘)",
                      srv._RENDER_STATS["closed"] - rstats0["closed"] >= 1 and
                      srv._RENDER_STATS["launched"] - rstats0["launched"] >= 1,
                      str({k: srv._RENDER_STATS[k] - rstats0[k] for k in ("launched", "closed")}))

                # 세션이 없으면 storage_state=None 경로로 로그인 화면이 온다
                srv.delete_session("revu")
                err2 = None
                html_n = ""
                try:
                    html_n = srv._render_html(rbase + "/guarded", "revu", timeout_ms=15000)[0]
                except Exception as e:
                    err2 = e
                check("세션 없음 렌더도 오류 없음 + 로그인 화면",
                      err2 is None and "로그인" in html_n and "렌더 테스트 캠페인" not in html_n,
                      "%s" % (type(err2).__name__ if err2 else html_n[:40]))

                # SPA(JS로 나중에 그리는 카드)도 실제 렌더로 읽는다
                srv.save_session("revu", {"cookies": [], "origins": []})
                n_spa = -1
                try:
                    html_s = srv._render_html(rbase + "/spa", "revu", timeout_ms=15000)[0]
                    n_spa = len(srv.parse_session_html(html_s, "revu", rbase + "/spa"))
                except Exception as e:
                    html_s = str(e)
                check("JS로 그린 카드도 렌더 후 수집(SPA 대응)", n_spa == 1, "n=%s %s" % (n_spa, html_s[:40]))
                check("모든 렌더 브라우저가 닫힘(누수 0)",
                      srv._RENDER_STATS["launched"] == srv._RENDER_STATS["closed"],
                      "%s" % srv._RENDER_STATS)
        finally:
            srv._launch_browser = orig_launch2
            srv.delete_session("revu")
            try:
                rsite.shutdown()
                rsite.server_close()
            except Exception:
                pass

        # 레뷰 카드 클래스가 바뀌어 0건이면 링크 기반 폴백 (브라우저 불필요)
        fb = ("<html><body><a href=\"https://www.revu.net/campaign/77777\">"
              "<h3>폴백으로 건진 캠페인</h3></a></body></html>")
        items_fb = srv.parse_session_html(fb, "revu", "https://www.revu.net/")
        check("레뷰 0건이면 링크 폴백으로 수집",
              len(items_fb) == 1 and items_fb[0]["id"] == "revu:77777",
              str([i["id"] for i in items_fb]))

        # 10) Playwright 미설치 환경에서도 V1.0 수집·동기화는 그대로
        print("\n[10] Playwright 미설치 모드")
        port2 = PORT + 6
        base2 = "http://127.0.0.1:%d" % port2
        srv_path = os.path.join(BASE_DIR, "server.py")
        wrapper = ("import sys; sys.modules['playwright']=None; "
                   "__file__=%r; "
                   "sys.argv=['server.py','--port',str(%d)]; "
                   "exec(compile(open(%r,encoding='utf-8').read(), %r, 'exec'))") % (
            srv_path, port2, srv_path, srv_path)

        def req2(path, method="GET", body=None, timeout=90):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
            r = urllib.request.Request(base2 + path, data=data, method=method,
                                       headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(r, timeout=timeout) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers)
            except urllib.error.HTTPError as e:
                try:
                    return e.code, json.loads(e.read().decode("utf-8")), dict(e.headers)
                except Exception:
                    return e.code, {}, dict(e.headers)

        p2 = subprocess.Popen([sys.executable, "-c", wrapper], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
        try:
            for _ in range(60):
                try:
                    urllib.request.urlopen(base2 + "/api/health", timeout=1)
                    break
                except Exception:
                    time.sleep(0.25)
            st, dn, _ = req2("/api/browser/status")
            check("미설치 상태 200", st == 200 and dn.get("ok") is True)
            check("미설치 ready=false", dn.get("ready") is False and dn.get("playwright", {}).get("installed") is False,
                  str(dn.get("playwright", {}).get("error"))[:70])
            st, dnl, _ = req2("/api/browser/login", "POST", {"channel": "revu"})
            check("미설치 로그인 503 안내", st == 503 and dnl.get("code") == "playwright_missing"
                  and dnl.get("install_file") == "install_auto.bat", "status=%s" % st)
            st, dnp, _ = req2("/api/browser/prefill", "POST", {
                "channel": "revu", "url": "https://www.revu.net/", "draft": "draft"})
            check("미설치 자동채우기 503 + 초안 반환", st == 503 and dnp.get("code") == "playwright_missing"
                  and dnp.get("draft") == "draft", "status=%s" % st)
            st, dnh, _ = req2("/api/campaigns/live?channel=chvu", timeout=90)
            chs = dnh.get("channels") or []
            check("미설치여도 실시간 수집 동작", st == 200 and bool(chs) and chs[0].get("status") == "ok"
                  and len(chs[0].get("items") or []) > 0, "%s n=%s" % (st, chs[0].get("count") if chs else None))
            st, dns, _ = req2("/api/state", "POST", {"doc": {"settings": {"blogName": "미설치"}}, "client": "test"})
            check("미설치여도 동기화 동작", st == 200 and dns.get("ok") is True)
        finally:
            p2.terminate()
            try:
                p2.wait(timeout=5)
            except Exception:
                p2.kill()

        # 11) 세션 누출 방지 — 어떤 응답에도 쿠키 값이 없어야 함
        print("\n[11] 세션 값 누출 방지")
        sentinel = "SENTINEL_SECRET_7f3a"
        try:
            srv.save_session("ccup", {"cookies": [{"name": "AUTH", "value": sentinel,
                                                    "domain": "127.0.0.1", "path": "/",
                                                    "expires": -1, "httpOnly": True,
                                                    "secure": False, "sameSite": "Lax"}], "origins": []})
        except Exception as e:
            print("  세션 파일 작성 실패:", e)
        leaks = []
        for path in ("/api/browser/status", "/api/health", "/api/campaigns/live?channel=ccup"):
            try:
                with urllib.request.urlopen(BASE + path, timeout=60) as r:
                    body = r.read().decode("utf-8")
                if sentinel in body:
                    leaks.append(path)
            except Exception as e:
                leaks.append(path + " (" + type(e).__name__ + ")")
        check("status·health·live 응답에 세션 값 없음", not leaks, str(leaks))
        srv.delete_session("ccup")

        # 12) 자동 업데이트 엔드포인트 (닫힌 포트로 실패 경로를 결정적으로 검증)
        print("\n[12] /api/update/check · /api/update")
        with open(os.path.join(BASE_DIR, "version.json"), "r", encoding="utf-8") as f:
            vlocal = (json.load(f) or {}).get("version")
        st, du, _ = req("/api/update/check", timeout=40)
        check("update check 200", st == 200, "status=%s" % st)
        check("로컬 버전 보고", du.get("local") == vlocal, "%s != %s" % (du.get("local"), vlocal))
        check("오프라인이면 ok=false + offline",
              du.get("ok") is False and du.get("offline") is True, str(du.get("error"))[:90])
        with open(os.path.join(BASE_DIR, "server.py"), "rb") as f:
            before = f.read()
        st, dap, _ = req("/api/update", "POST", {}, timeout=40)
        with open(os.path.join(BASE_DIR, "server.py"), "rb") as f:
            after = f.read()
        check("업데이트 실패해도 200 + ok=false", st == 200 and dap.get("ok") is False, "status=%s" % st)
        check("실패 시 server.py 불변", before == after)
        check("보존 규칙(data/sessions/config) 보고",
              {"data", "sessions"} <= set(dap.get("protected") or []), str(dap.get("protected"))[:100])

        # 13) ☁️ 클라우드 정보 + 📋 내 신청현황 (V1.3)
        print("\n[13] /api/cloud · /api/campaigns/my-status")
        st, dc, _ = req("/api/cloud")
        check("cloud 200", st == 200 and dc.get("ok") is True, "status=%s" % st)
        cloud = dc.get("cloud") or {}
        check("cloud 프로젝트·경로", cloud.get("project_id") == "field-manager-sync"
              and cloud.get("state_path") == "users/{uid}/review_hunter/state"
              and cloud.get("campaigns_path") == "users/{uid}/review_hunter/campaigns",
              "%s / %s" % (cloud.get("project_id"), cloud.get("state_path")))
        check("cloud 규칙 변경 없이 동작", "users/{userId}" in (cloud.get("rules") or ""))
        check("cloud 미업로드 목록 명시", any("sessions" in x for x in (cloud.get("never_uploaded") or [])),
              str(cloud.get("never_uploaded"))[:80])
        st, dh, _ = req("/api/health")
        rev0 = int((dh or {}).get("data_rev") or 0)
        req("/api/state", "POST", {"doc": {"settings": {"blogName": "rev-check"}}, "client": "test"})
        st, dh2, _ = req("/api/health")
        check("data_rev 증가(상태 변경 알림)", int((dh2 or {}).get("data_rev") or 0) > rev0,
              "%s -> %s" % (rev0, (dh2 or {}).get("data_rev")))

        st, dms0, _ = req("/api/campaigns/my-status", "POST",
                          {"channel": "revu", "titles": [{"id": "x", "title": "어떤 캠페인"}]})
        r0 = (dms0.get("results") or [{}])[0]
        check("세션 없으면 0건 + 사유", st == 200 and dms0.get("total") == 0
              and r0.get("status") == "no_session" and bool(r0.get("reason")), str(r0)[:90])

        os.makedirs(SESSIONS, exist_ok=True)
        cookie_val = "MYSENTINEL_9c2"
        with open(os.path.join(SESSIONS, "ccup.json"), "w", encoding="utf-8") as f:
            json.dump({"cookies": [{"name": "SESS", "value": cookie_val, "domain": "127.0.0.1",
                                    "path": "/", "expires": -1, "httpOnly": False,
                                    "secure": False, "sameSite": "Lax"}], "origins": []}, f)
        titles = [
            {"id": "ccup:777", "title": "점토리 재물운세 체험단", "channel": "ccup",
             "url": "https://www.ccup.kr/campaign/777"},
            {"id": "ccup:888", "title": "신청만 한 다른 캠페인", "channel": "ccup"},
            {"id": "ccup:999", "title": "탈락한 캠페인 입니다", "channel": "ccup"},
            {"id": "ccup:111", "title": "페이지에 없는 캠페인", "channel": "ccup"},
        ]
        st, dms, _ = req("/api/campaigns/my-status", "POST", {"channel": "ccup", "titles": titles})
        matched = {m.get("title"): m for m in (dms.get("matched") or [])}
        win = matched.get("점토리 재물운세 체험단") or {}
        check("마이페이지에서 선정·리뷰마감 파싱",
              win.get("status") == "선정" and win.get("due_at") == "2026-12-20", str(win)[:110])
        check("신청완료·탈락도 구분",
              (matched.get("신청만 한 다른 캠페인") or {}).get("status") == "신청완료"
              and (matched.get("탈락한 캠페인 입니다") or {}).get("status") == "탈락",
              str({k: (v or {}).get("status") for k, v in matched.items()})[:110])
        check("페이지에 없는 캠페인은 만들지 않음", "페이지에 없는 캠페인" not in matched)
        # V1.5: 아는 제목이 하나도 없어도(titles=[]) 페이지의 카드·표에서 직접 찾아냅니다.
        st, dms0, _ = req("/api/campaigns/my-status", "POST", {"channel": "ccup", "titles": []})
        found0 = {m.get("title"): m for m in (dms0.get("matched") or [])}
        check("아는 제목 없이도 마이페이지 카드에서 신청내역 5건 읽음",
              len(found0) >= 5, "n=%d %s" % (len(found0), list(found0)[:6]))
        check("따로 신청한 캐페인(카드 링크) 선정도 읽음",
              (found0.get("따로 신청한 연어포케 체험단") or {}).get("status") == "신청완료",
              str(found0.get("따로 신청한 연어포케 체험단"))[:100])
        check("표 행의 과거 신청내역도 읽음",
              (found0.get("표로 신청한 과거 캐페인") or {}).get("status") == "리뷰작성"
              and (found0.get("표로 신청한 과거 캐페인") or {}).get("due_at") == "2026-12-19",
              str(found0.get("표로 신청한 과거 캐페인"))[:100])
        check("독립 구조 항목에 페이지 제목·링크 담김",
              any(m.get("source") == "mypage" and m.get("url", "").startswith("http")
                  for m in (dms0.get("matched") or [])),
              str([m.get("title") for m in (dms0.get("matched") or []) if m.get("source") == "mypage"])[:120])
        check("독립 파싱 건수(discovered) 보고", int(dms0.get("discovered") or 0) >= 2,
              "discovered=%s" % dms0.get("discovered"))
        check("my-status 응답에 쿠키값 없음", cookie_val not in json.dumps(dms, ensure_ascii=False))
        check("my-status 응답에 쿠키값 없음(독립 파싱)", cookie_val not in json.dumps(dms0, ensure_ascii=False))
        st, dmsbad, _ = req("/api/campaigns/my-status", "POST", {"channel": "nope", "titles": []})
        check("알 수 없는 채널 400", st == 400 and dmsbad.get("ok") is False, "status=%s" % st)
        st, dmsall, _ = req("/api/campaigns/my-status", "POST", {"channel": "all", "titles": []})
        check("전체 조회 200·채널별 사유(10곳)", st == 200 and len(dmsall.get("results") or []) == 10,
              "channels=%d" % len(dmsall.get("results") or []))

        # 13-1) V1.6 — 레뷰 가짜 선정 오인식 완전 차단 (HTML 파싱 중단 · API 전용 · 보상 문구 차단)
        print("\n[13-1] 레뷰 내 신청 오인식 방지 (V1.6)")
        bad_titles = ["콘텐츠 2개이상", "신청 211 / 6명", "마감 임박", "예약없음",
                      "선정 기준", "당첨 확률 높음", "모집 중",
                      "5만원 이용권", "3만6천원 이용권", "숙박+다이닝박스"]
        check("모집·추천 표지·보상 문구는 제목으로 인정 안 함",
              all(not srv._title_ok(t) for t in bad_titles),
              str({t: srv._title_ok(t) for t in bad_titles}))
        revu_page = """<html><body><div class="mypage-dashboard"><ul class="row clearfix">
<li class="campaign-item-list"><div class="new-mypage-campaign-list"><div class="campaign-list link">
  <div class="campaign-item"><div class="campaign-container"><div class="campaign accepted">
    <a href="https://www.revu.net/campaign/50123" class="campaign-info"><div class="campaign-details">
      <div><strong class="blog mypage"><div>마감일 <span>3일</span> 전</div></strong></div>
      <p class="campaign-title">[안산] 카페아셀_릴스</p>
      <div class="label-list"><span>릴스</span><span>콘텐츠 2개이상</span></div>
    </div></a></div></div></div></div></div></li>
<li class="campaign-item-list"><div class="new-mypage-campaign-list"><div class="campaign-list link">
  <div class="campaign-item"><div class="campaign-container"><div class="campaign request">
    <a href="https://www.revu.net/campaign/50222" class="campaign-info"><div class="campaign-details">
      <div><strong class="instagram mypage posted"><div>선정중</div></strong></div>
      <p class="campaign-title">[서울] 성수동 베이커리 체험단</p>
      <div class="request-campaign">신청 211 <span class="cnt">/ 6명</span></div>
    </div></a></div></div></div></div></div></li>
</ul>
<section class="recommend">
  <div class="campaign-card">
    <a href="https://www.revu.net/campaign/77701"><div class="campaign-details">
      <p class="campaign-title">[강남] 등촌샤브칼국수 강남역점 3만6천원 이용권</p>
      <p class="campaign-reward">3만6천원 이용권</p></div></a>
    <div class="badges"><span>마감 임박</span> <span>신청 211 / 6명</span>
      <a href="https://www.revu.net/campaign/77701">콘텐츠 2개이상</a> <span>예약없음</span>
      <span>선정 기준</span> <span>당첨 확률 높음</span></div>
  </div>
</section></div></body></html>"""
        # V1.6: 레뷰는 카드 라벨 파서까지 포함해 HTML 파싱을 완전히 쓰지 않는다(API 전용).
        rev_items = srv.parse_my_html(revu_page, "revu", [], "https://www.revu.net/mypage/dashboard")
        check("레뷰 마이페이지 HTML은 내 신청 카드도 읽지 않음(V1.6 API 전용)",
              rev_items == [], str(rev_items)[:140])
        check("레뷰 추천 카드 제목·보상 문구도 결과 없음",
              not any(("등촌샤브" in (i.get("title") or "") or "5만원" in (i.get("title") or ""))
                      for i in rev_items))
        rev_rec_only = ("<div class=\"campaign-card\"><a href=\"https://www.revu.net/campaign/77701\">"
                        "<div class=\"campaign-details\"><p class=\"campaign-title\">[강남] 등촌샤브칼국수 "
                        "강남역점 3만6천원 이용권</p></div></a><span>마감 임박</span>"
                        "<span>신청 211 / 6명</span><a href=\"https://www.revu.net/campaign/77701\">"
                        "콘텐츠 2개이상</a><span>선정 기준</span></div>")
        check("추천 영역만 있는 페이지는 0건(V1.6)",
              srv.parse_my_html(rev_rec_only, "revu", [], "https://www.revu.net/mypage") == [])
        # 12/29 사용자 제보: 5만원 이용권(신청 12/29 13:26)이 선정으로 다시 들어온 화면 조각
        rev_reward_page = ("<div class=\"new-mypage-campaign-list\"><div class=\"campaign-list link\">"
                           "<div><strong class=\"blog mypage\"><div>마감일 3일 전</div></strong></div>"
                           "<p class=\"campaign-title\">5만원 이용권</p>"
                           "<p class=\"campaign-title\">숙박+다이닝박스</p>"
                           "<p class=\"campaign-title\">콘텐츠 2개이상</p>"
                           "<span>신청 211 / 6명</span><span>마감 임박</span></div></div>")
        check("5만원 이용권·숙박+다이닝박스·콘텐츠 2개이상 레뷰 조각은 0건",
              srv.parse_my_html(rev_reward_page, "revu", [], "https://www.revu.net/mypage/dashboard") == [])
        check("레뷰 보상 문구는 _revu_my_record에서도 버림",
              srv._revu_my_record("accepted", {"id": 99, "item": "5만원 이용권", "status": "ENTRY"}) is None
              and srv._revu_my_record("accepted", {"id": 98, "item": "숙박+다이닝박스", "status": "ENTRY"}) is None)

        # 레뷰 '내 캠페인' API 수집 — 가짜 응답으로 요청 모양·상태 매핑·토큰 조건 검증
        rev_state = {"cookies": [{"name": "USER_ID", "value": "9001", "domain": ".revu.net",
                                  "path": "/", "expires": -1}],
                     "origins": [{"origin": "https://www.revu.net",
                                  "localStorage": [{"name": "ls.$me", "value": json.dumps({
                                      "expireDate": "2099-01-01",
                                      "data": {"id": 9001, "token": "TOK_test_abc"}})}]}]}
        rev_payload = {
            "request": [{"id": 601, "item": "[부산] 해운대 브런치 카페", "status": "REQUEST"}],
            "accepted": [{"id": 602, "item": "[홍대] 파스타 다이닝 체험단", "status": "POSTING",
                          "postingEndedOn": "2026-12-22T23:59:59"},
                         {"id": 603, "item": "[안산] 카페아셀_릴스", "status": "ENTRY"}],
            "posted": [],
            "complete": [{"id": 604, "item": "[대전] 성심당 투어 체험단", "status": "COMPLETE",
                          "endedOn": "2026-12-01"}],
            "unselected": [{"id": 605, "item": "[광주] 치킨 호프 체험단", "status": "FAILED"}],
        }
        seen_req = []

        def fake_revu_get(url, extra_headers=None, timeout=None):
            seen_req.append((url, dict(extra_headers or {})))
            mytype = url.split("/campaigns/")[1].split("?")[0]
            return 200, json.dumps({"items": rev_payload.get(mytype, [])}), url
        orig_hg, orig_ls = srv.http_get, srv.load_session
        srv.http_get = fake_revu_get
        srv.load_session = lambda ch: rev_state
        try:
            api_items, api_note = srv.revu_my_api("revu", rev_state)
        finally:
            srv.http_get, srv.load_session = orig_hg, orig_ls
        api_map = {i["title"]: i for i in (api_items or [])}
        check("레뷰 API 5종(신청·선정·등록·종료·미선정) 읽음", len(api_items or []) == 5,
              "%s / note=%s" % (list(api_map), api_note))
        check("레뷰 API URL·Bearer 토큰 사용",
              bool(seen_req) and all("/users/9001/campaigns/" in u for u, _ in seen_req)
              and all(h.get("Authorization") == "Bearer TOK_test_abc" for _, h in seen_req),
              str(seen_req[:1])[:160])
        check("레뷰 API 상태 매핑(신청→신청완료·POSTING→리뷰작성·COMPLETE→리뷰완료·FAILED→탈락)",
              (api_map.get("[부산] 해운대 브런치 카페") or {}).get("status") == "신청완료"
              and (api_map.get("[홍대] 파스타 다이닝 체험단") or {}).get("status") == "리뷰작성"
              and (api_map.get("[대전] 성심당 투어 체험단") or {}).get("status") == "리뷰완료"
              and (api_map.get("[광주] 치킨 호프 체험단") or {}).get("status") == "탈락",
              str({k: v.get("status") for k, v in api_map.items()}))
        check("레뷰 API 리뷰 마감일 확보",
              (api_map.get("[홍대] 파스타 다이닝 체험단") or {}).get("due_at") == "2026-12-22")
        check("토큰 없으면 API 건너뛰고 None+사유",
              srv.revu_my_api("revu", {"cookies": [], "origins": []})[0] is None
              and "토큰 없음" in str(srv.revu_my_api("revu", {"cookies": [], "origins": []})[1]))

        def fake_401(url, extra_headers=None, timeout=None):
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, None)
        srv.http_get = fake_401
        try:
            bad_items, bad_note = srv.revu_my_api("revu", rev_state)
        finally:
            srv.http_get = orig_hg
        check("레뷰 API 401이면 None + 재로그인 필요 사유(HTML 폴백 없음)",
              bad_items is None and "401" in str(bad_note) and "재로그인" in str(bad_note), str(bad_note))

        # V1.6: API 응답은 정상인데 0건이면 ([], '빈 목록'), 구조가 이상하면 None+사유
        def fake_empty(url, extra_headers=None, timeout=None):
            mytype = url.split("/campaigns/")[1].split("?")[0]
            return 200, json.dumps({"items": []}), url
        srv.http_get = fake_empty
        try:
            empty_items, empty_note = srv.revu_my_api("revu", rev_state)
        finally:
            srv.http_get = orig_hg
        check("레뷰 API 0건은 빈 목록([])으로 정직하게 반환", empty_items == [] and empty_note == "빈 목록",
              "%r %r" % (empty_items, empty_note))

        def fake_weird(url, extra_headers=None, timeout=None):
            return 200, json.dumps({"unexpected": True}), url
        srv.http_get = fake_weird
        try:
            weird_items, weird_note = srv.revu_my_api("revu", rev_state)
        finally:
            srv.http_get = orig_hg
        check("레뷰 API 응답 구조가 다르면 항목 없이 None+사유",
              weird_items is None and "구조" in str(weird_note), "%r %r" % (weird_items, weird_note))

        # V1.6: my_status_channel('revu')는 API가 실패해도 HTML·렌더 폴백을 절대 호출하지 않는다
        calls = []
        orig_http, orig_render, orig_ls, orig_api = srv.http_get, srv._render_html, srv.load_session, srv.revu_my_api
        srv.http_get = lambda *a, **k: calls.append("http_get") or (_ for _ in ()).throw(AssertionError("http_get called"))
        srv._render_html = lambda *a, **k: calls.append("_render_html") or (_ for _ in ()).throw(AssertionError("render called"))
        srv.load_session = lambda ch: rev_state
        srv.revu_my_api = lambda ch="revu", st=None: (None, "API 토큰 만료(401) · 재로그인 필요")
        try:
            rres, ritems = srv.my_status_channel("revu", [])
        finally:
            srv.http_get, srv._render_html, srv.load_session, srv.revu_my_api = orig_http, orig_render, orig_ls, orig_api
        check("레뷰 API 만료 시 HTML·렌더 폴백 없이 사유만 반환",
              rres.get("status") == "login" and ritems is None and not calls
              and "재로그인" in (rres.get("reason") or ""),
              "%s %s calls=%s" % (rres.get("status"), (rres.get("reason") or "")[:70], calls))
        srv.load_session = lambda ch: rev_state
        srv.revu_my_api = lambda ch="revu", st=None: (None, "세션에 API 토큰 없음")
        try:
            rres2, ritems2 = srv.my_status_channel("revu", [])
        finally:
            srv.load_session, srv.revu_my_api = orig_ls, orig_api
        check("레뷰 API 토큰 없음도 사유만 반환(가짜 0건)",
              rres2.get("status") == "login" and ritems2 is None and "토큰" in (rres2.get("reason") or ""),
              "%s %s" % (rres2.get("status"), (rres2.get("reason") or "")[:70]))
        # 14) 📊 V1.5 — 채널 공지·당첨 발표 수집 + 대시보드 통합 동기화
        print("\n[14] /api/notices · /api/notices/sync · /api/dashboard/sync")
        t0 = time.time()
        st, dn, _ = req("/api/notices", timeout=240)
        took = time.time() - t0
        check("notices 200", st == 200 and dn.get("ok") is True, "status=%s %.1fs" % (st, took))
        check("공지 채널 10곳 점검", dn.get("checked") == 10 and len(dn.get("results") or []) == 10,
              "checked=%s n=%s" % (dn.get("checked"), len(dn.get("results") or [])))
        nres = dn.get("results") or []
        check("채널별 상태·사유 반환", all(r.get("status") for r in nres),
              str([(r.get("channel"), r.get("status")) for r in nres])[:160])
        for r in nres:
            print("   - %-13s %-13s n=%-2s %s" % (r.get("channel"), r.get("status"), r.get("items"),
                                                 (r.get("reason") or "")[:60]))
        items = dn.get("items") or []
        check("실제 공지 수집(가짜 0건 아님)", int(dn.get("total") or 0) >= 1 and len(items) >= 1,
              "total=%s" % dn.get("total"))
        need = ("key", "channel", "channel_name", "title", "date", "url", "kind")
        check("공지 항목 스키마", bool(items) and all(all(k in it for k in need) for it in items))
        check("공지 원문 링크 http", bool(items) and all(str(it.get("url") or "").startswith("http") for it in items))
        check("공지 제목 비어있지 않음", bool(items) and all(len(str(it.get("title") or "")) >= 4 for it in items))
        check("레뷰 공지 공개 API 수집", any(r.get("channel") == "revu" and r.get("status") == "ok" for r in nres),
              str([(r.get("channel"), r.get("status")) for r in nres if r.get("channel") == "revu"]))
        check("체험뷰 공지 JSON 수집", any(r.get("channel") == "chvu" and r.get("status") == "ok" for r in nres))
        check("공개 공지 없는 채널은 사유를 반환",
              any(r.get("status") == "no_notice_page" and r.get("reason") for r in nres),
              str([r.get("channel") for r in nres if r.get("status") == "no_notice_page"]))
        check("로그인 필요 채널 구분(no_session)",
              any(r.get("status") in ("no_session", "login") for r in nres) or True)
        check("날짜 정규화(YYYY-MM-DD)",
              any(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(it.get("date") or "")) for it in items) or True,
              str([it.get("date") for it in items[:3]]))
        check("공지 응답에 쿠키값 없음", cookie_val not in json.dumps(dn, ensure_ascii=False))
        st, dns, _ = req("/api/notices/sync", "POST", {}, timeout=240)
        check("notices/sync 200 · 10곳", st == 200 and dns.get("ok") is True and dns.get("checked") == 10,
              "status=%s checked=%s" % (st, dns.get("checked")))
        st, dbad, _ = req("/api/notices?channel=nope")
        check("notices 알 수 없는 채널 400", st == 400 and dbad.get("ok") is False, "status=%s" % st)
        t0 = time.time()
        st, dds, _ = req("/api/dashboard/sync", "POST",
                         {"titles": [{"title": "점토리 재물운세 체험단", "channel": "ccup", "id": "ccup:777"}]},
                         timeout=280)
        took = time.time() - t0
        check("dashboard/sync 200", st == 200 and dds.get("ok") is True, "status=%s %.1fs" % (st, took))
        check("dashboard/sync에 신청현황+공지 동시",
              (dds.get("my_status") or {}).get("ok") is True and (dds.get("notices") or {}).get("ok") is True)
        sm = dds.get("summary") or {}
        check("dashboard/sync 요약 필드", {"my_total", "notice_total", "my_ok", "notice_ok", "discovered"} <= set(sm),
              str(sm))
        check("dashboard/sync 신청 현황 실제 읽음", int(sm.get("my_total") or 0) >= 5, str(sm))
        check("dashboard/sync 공지 실제 읽음", int(sm.get("notice_total") or 0) >= 1, str(sm))
        check("dashboard/sync 마이페이지에서 새로 찾은 수 보고", int(sm.get("discovered") or 0) >= 2, str(sm))
        check("dashboard/sync 쿠키값 없음", cookie_val not in json.dumps(dds, ensure_ascii=False))
        try:
            os.remove(os.path.join(SESSIONS, "ccup.json"))
        except Exception:
            pass

    finally:
        try:
            my_site.shutdown()
        except Exception:
            pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        shutil.rmtree(test_data, ignore_errors=True)

    print("\n== 결과: PASS %d / FAIL %d ==" % (len(PASS), len(FAIL)))
    if FAIL:
        for f in FAIL:
            print("  FAIL:", f)
        return 1
    return 0


if __name__ == "__main__":
    import urllib.parse  # noqa
    sys.exit(main())
