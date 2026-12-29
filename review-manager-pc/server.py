#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
리뷰헌터 PRO - PC 서버 (Review Hunter PRO local server)
=====================================================
표준 라이브러리만으로 동작합니다. (pip install 필요 없음)

  python server.py                  # 기본: 0.0.0.0:8787
  python server.py --port 8787
  python start.bat                  # 윈도우에서 더블클릭

제공 API
  GET  /api/health                 서버 상태 + 지원 채널 목록 + 접속 주소
  GET  /api/campaigns/live         실시간 캠페인 수집 (channel, cost_type, q, refresh)
  POST /api/draft                  신청글 초안 생성
  GET  /api/state  POST /api/state PC/모바일 동기화 저장소 (data/state.json)
  GET  /api/cloud                  ☁️ 클라우드 동기화 정보 (올리는 것/절대 안 올리는 것)
  GET  /app/                       웹앱(리뷰헌터 PRO) 서빙 - 폰에서 이 주소로 접속

원칙
  * 파싱이 막히거나 실패한 채널은 '가짜 데이터'를 절대 만들지 않습니다.
    상태(status)와 사유(reason)만 정직하게 돌려줍니다.
  * 모든 응답은 CORS 전체 허용 (로컬/깃허브 페이지즈 어디서든 접근 가능)
"""

import argparse
import gzip
import io
import json
import os
import queue
import re
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_NAME = "리뷰헌터 PRO PC서버"
APP_VERSION = "1.6.0"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.abspath(os.environ.get("RH_DATA_DIR") or os.path.join(BASE_DIR, "data"))
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
PROFILE_DIR = os.path.join(DATA_DIR, "pw-profile")   # 영구 브라우저 프로필 (업데이트 보존)
WEB_DIR = os.path.join(BASE_DIR, "web")
STATE_PATH = os.path.join(DATA_DIR, "state.json")
AUTO_STATE_PATH = os.path.join(DATA_DIR, "auto_apply.json")
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
SERVER_ARGS = [sys.executable, os.path.abspath(__file__)]

# 자동 업데이트 엔진 (표준 라이브러리 전용)
try:
    import update as updater
except Exception as _upd_err:  # update.py 가 지워졌어도 수집·동기화는 계속 동작
    updater = None
    _UPD_IMPORT_ERROR = _upd_err
else:
    _UPD_IMPORT_ERROR = None

KST = timezone(timedelta(hours=9))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
BASE_HEADERS = {
    "User-Agent": UA,
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
}

CACHE_TTL = 180          # 초
FETCH_TIMEOUT = 15       # 초
MAX_ITEMS_PER_CHANNEL = 60

# 체험단 전용 서브 블로그 (경제 블로그 dailyinsight_lab / nzzang2211 과 분리)
DEFAULT_PROFILE = {
    "id": "nzzang3203",
    "handle": "reviewing_bear",
    "name": "리뷰베어",
    "url": "https://m.blog.naver.com/reviewing_bear",
}

_lock = threading.Lock()
_cache = {}              # channel_id -> {"at": epoch, "payload": {...}}
_cache_lock = threading.Lock()

# ----------------------------------------------------------------------------
# ☁️ 클라우드 동기화 (V1.3) — 실제 통신은 브라우저 앱이 Firebase SDK로 직접 한다.
#   서버는 "어디에 무엇을 올리는지"와 "데이터가 바뀌었다"는 사실만 알려 준다.
#   로그인 세션·토큰·PC 아이피는 서버도 내보내지 않고 앱도 올리지 않는다.
# ----------------------------------------------------------------------------
CLOUD_INFO = {
    "enabled": True,
    "provider": "firebase",
    "project_id": "field-manager-sync",    # 운동장 종합관리(V13.18)와 같은 프로젝트
    "region": "asia-northeast3",
    "auth": "Google 또는 이메일/비밀번호 (운동장 종합관리 앱과 같은 계정)",
    "rules": "users/{userId}/{document=**} — 본인 uid만 허용 (운동장 앱과 동일, 규칙 변경 없음)",
    "state_path": "users/{uid}/review_hunter/state",
    "campaigns_path": "users/{uid}/review_hunter/campaigns",
    "client": "웹앱(app/index.html)이 Firebase SDK(10.14.1)로 직접 읽기/쓰기",
    "server_role": "상태가 바뀌면 data_rev를 올려 앱이 즉시 클라우드로 올리게 한다",
    "uploaded": ["캠페인 목록(공개 정보)", "관리함", "채널 체크·메모", "내 블로그 정보", "필터", "자동신청 조건"],
    "never_uploaded": ["data/sessions 로그인 쿠키", "data/pw-profile 브라우저 프로필",
                       "config.json 접속 토큰", "PC 아이피·서버 주소", "비밀번호"],
}

data_rev_lock = threading.Lock()
_data_rev = [0]


def bump_data_rev(n=1):
    """수집·자동신청·상태 저장처럼 다른 기기에 바로 반영해야 할 변경."""
    with data_rev_lock:
        _data_rev[0] += int(n)
        return _data_rev[0]


def data_rev():
    with data_rev_lock:
        return _data_rev[0]

LOG_LOCK = threading.Lock()


def log(msg):
    line = "[%s] %s" % (datetime.now(KST).strftime("%H:%M:%S"), msg)
    with LOG_LOCK:
        try:
            print(line, flush=True)
        except Exception:
            try:
                print(line.encode("ascii", "replace").decode("ascii"), flush=True)
            except Exception:
                pass


# ----------------------------------------------------------------------------
# 공통 유틸
# ----------------------------------------------------------------------------

def http_get(url, extra_headers=None, timeout=FETCH_TIMEOUT):
    """GET 요청 후 (status, text, final_url) 반환. gzip/deflate 자동 해제."""
    headers = dict(BASE_HEADERS)
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        raw = r.read()
        enc = (r.headers.get("Content-Encoding") or "").lower()
        if enc == "gzip":
            try:
                raw = gzip.decompress(raw)
            except Exception:
                pass
        elif enc == "deflate":
            try:
                raw = raw.decode("zlib") if False else raw
            except Exception:
                pass
        charset = "utf-8"
        ct = r.headers.get("Content-Type") or ""
        m = re.search(r"charset=([\w\-]+)", ct, re.I)
        if m:
            charset = m.group(1)
        try:
            text = raw.decode(charset, "replace")
        except Exception:
            text = raw.decode("utf-8", "replace")
        return r.status, text, r.geturl()


def http_get_candidates(urls, extra_headers=None, timeout=FETCH_TIMEOUT):
    """여러 후보 주소를 차례로 시도. 첫 성공 결과 반환."""
    last_err = None
    for u in urls:
        try:
            return http_get(u, extra_headers=extra_headers, timeout=timeout)
        except Exception as e:
            last_err = e
    if last_err:
        raise last_err
    raise RuntimeError("no url")


def strip_tags(s):
    if not s:
        return ""
    s = re.sub(r"<script[\s\S]*?</script>", " ", s, flags=re.I)
    s = re.sub(r"<style[\s\S]*?</style>", " ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    s = s.replace("&quot;", '"').replace("&#39;", "'")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def norm_space(s):
    return re.sub(r"\s+", " ", (s or "")).strip()


def to_int(v, default=0):
    if v is None:
        return default
    if isinstance(v, (int, float)):
        try:
            return int(v)
        except Exception:
            return default
    m = re.search(r"([\d,]+)", str(v))
    if not m:
        return default
    try:
        return int(m.group(1).replace(",", ""))
    except Exception:
        return default


def iso_kst(dt):
    if not dt:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=KST)
    return dt.astimezone(KST).isoformat(timespec="seconds")


def epoch_ms_to_iso(ms):
    try:
        return iso_kst(datetime.fromtimestamp(float(ms) / 1000.0, tz=KST))
    except Exception:
        return None


def dday_from_iso(iso):
    if not iso:
        return None
    try:
        d = datetime.fromisoformat(iso)
        now = datetime.now(KST)
        return max(0, (d.date() - now.date()).days)
    except Exception:
        return None


# 체험 매체 분류 (V1.1) — 낱개로 쪼개서 파싱·필터링
MEDIA_ORDER = ["blog", "insta", "reels", "clip", "video", "review"]
MEDIA_LABELS = {
    "blog": "블로그", "insta": "인스타", "reels": "릴스",
    "clip": "네이버 클립", "video": "유튜브·틱톡", "review": "구매평",
}
MEDIA_PATTERNS = [
    ("clip", r"(네이버\s*클립|naver\s*tv|navertv|\bclip\b|클립)"),
    ("reels", r"(릴스|reels?|\breel\b)"),
    ("insta", r"(인스타(그램)?|instagram|\binsta\b|\big\b)"),
    ("video", r"(유튜브|youtube|틱톡|tiktok|쇼츠|shorts|숏폼)"),
    ("review", r"(구매평|구매\s*후기|포토\s*리뷰)"),
    ("blog", r"(블로그|naver\s*blog|naverblog|\bblog\b)"),
]
PLACE_CODE = {
    "방문형": "visit", "방문": "visit", "배송형": "delivery", "배송": "delivery",
    "포장형": "takeout", "포장": "takeout", "테이크아웃": "takeout",
    "재택": "online", "온라인": "online",
    "기자단": "reporter", "구매평": "review",
}


def normalize_media(value):
    """'블로그+클립', ['instagram-color'] 등에서 매체 코드와 라벨을 뽑습니다."""
    if isinstance(value, (list, tuple, set)):
        text = " ".join(str(v) for v in value)
    else:
        text = str(value or "")
    text = text.replace("_", " ").replace("-", " ")
    found = []
    for code, pat in MEDIA_PATTERNS:
        if code in found:
            continue
        if re.search(pat, text, re.I):
            found.append(code)
    codes = [c for c in MEDIA_ORDER if c in found]
    labels = [MEDIA_LABELS[c] for c in codes]
    return codes, "+".join(labels)


def place_code_of(place_type):
    p = norm_space(place_type)
    if p in PLACE_CODE:
        return PLACE_CODE[p]
    for k, v in PLACE_CODE.items():
        if k and k in p:
            return v
    return ""


def make_item(**kw):
    """표준 캠페인 항목. 모든 채널이 같은 모양으로 돌려줍니다."""
    item = {
        "id": "",
        "channel": "",
        "channel_name": "",
        "title": "",
        "offer": "",
        "cost_type": "free",          # free | paid
        "pay_type": None,             # 선구매 | 페이백 | 일부부담 | 포인트
        "price": None,                # 정가(구매 필요 금액)
        "cashback": None,             # 환급/지원금
        "user_charge": None,          # 추가 본인부담
        "est_cost": None,             # 실부담 = price - cashback + user_charge
        "est_profit": None,           # 예상 순이익 = cashback - user_charge
        "sns": "",                    # 블로그/인스타/릴스/클립/유튜브
        "place_type": "",             # 배송형 / 방문형 / 기자단 / 온라인
        "region": "",
        "applicants": None,
        "recruit": None,
        "dday": None,
        "close_at": None,
        "image": "",
        "url": "",
        "keywords": [],
        "extra": {},
        "source": "",
    }
    item.update(kw)
    media_codes, media_label = normalize_media(item.get("media") or item.get("sns") or "")
    item["media"] = media_codes
    item["media_text"] = media_label
    if not item.get("sns"):
        item["sns"] = media_label
    item["place_code"] = place_code_of(item.get("place_type") or "")
    return item


def compute_paid(item):
    """유료 항목의 실부담/현금이익을 계산합니다.

    실부담   = 정가 - 환급 + 추가본인부담   (실제로 주머니에서 나가는 돈)
    현금이익 = 환급 - 정가 - 추가본인부담   (구매금액을 넘겨 돌려받는 돈)
    """
    price = item.get("price")
    cashback = item.get("cashback")
    charge = item.get("user_charge")
    if price is not None:
        if cashback is not None:
            item["est_cost"] = max(0, to_int(price) - to_int(cashback) + to_int(charge))
            item["est_profit"] = max(0, to_int(cashback) - to_int(price) - to_int(charge))
        else:
            item["est_cost"] = to_int(price) + to_int(charge)
            item["est_profit"] = 0
    return item


# ----------------------------------------------------------------------------
# 채널 정의
# ----------------------------------------------------------------------------
# web 단계
#   live    : PC서버가 실제로 수집 (검증됨)
#   attempt : 수집 시도 (환경에 따라 차단될 수 있음 -> 사유 반환)
#   login   : 웹은 있으나 로그인 후에만 캠페인 확인 가능
#   app     : 모바일 앱 전용
CHANNELS = [
    {
        "id": "reviewnote", "name": "리뷰노트", "url": "https://www.reviewnote.co.kr/campaigns",
        "home": "https://www.reviewnote.co.kr/", "web": "live",
        "login": ["네이버", "카카오", "구글"], "paid": True,
        "note": "국내 최대 규모. 블로그/릴스/클립 캠페인과 페이백 상품이 함께 있습니다.",
    },
    {
        "id": "chvu", "name": "체험뷰", "url": "https://chvu.co.kr/campaign",
        "home": "https://chvu.co.kr/", "web": "live",
        "login": ["네이버", "카카오", "휴대폰"], "paid": False,
        "note": "모집중 캠페인 수가 많고 방문형/기자단이 강합니다.",
    },
    {
        "id": "stylec", "name": "스타일씨", "url": "https://www.stylec.co.kr/trials/",
        "home": "https://www.stylec.co.kr/", "web": "attempt",
        "login": ["네이버", "카카오", "자체ID"], "paid": True,
        "note": "제공형·구매평·페이백 캠페인. 구매평은 정가/환급액이 공개돼 계산에 좋습니다.",
    },
    {
        "id": "reviewplace", "name": "리뷰플레이스", "url": "https://reviewplace.co.kr/pr/",
        "home": "https://www.reviewplace.co.kr/", "web": "live",
        "login": ["자체ID", "네이버"], "paid": True,
        "note": "블로그/인스타/구매평 캠페인. 구매평은 유료 탭에 분리됩니다.",
    },
    {
        "id": "dinnerqueen", "name": "디너의여왕", "url": "https://dinnerqueen.net/taste",
        "home": "https://dinnerqueen.net/", "web": "live",
        "login": ["네이버", "카카오", "자체ID"], "paid": False,
        "note": "맛집·카페 방문형 중심. 프리미엄 캠페인은 포인트가 붙습니다.",
    },
    {
        "id": "ccup", "name": "캐치업", "url": "https://www.ccup.kr/campaigns",
        "home": "https://www.ccup.kr/", "web": "live",
        "login": ["카카오", "네이버"], "paid": False,
        "note": "선정 없는 블로그 체험단. 모집중 캠페인 수는 적지만 미션/키워드가 자세합니다.",
    },
    {
        "id": "revu", "name": "레뷰", "url": "https://www.revu.net/",
        "home": "https://www.revu.net/", "web": "live",
        "login": ["네이버", "카카오", "자체ID"], "paid": True,
        "note": "V1.4: 홈 공개 API로 카테고리까지 모아 150건 안팎(중복 제거). 내 신청 현황은 V1.6부터 레뷰 '내 캠페인' API로만 읽습니다.",
    },
    {
        "id": "popomon", "name": "포포몬", "url": "https://popomon.com/",
        "home": "https://popomon.com/", "web": "login",
        "login": ["네이버", "카카오", "구글", "애플"], "paid": True,
        "note": "V1.6 추가. PC 웹 로그인 후 마이페이지(https://popomon.com/next/mypage)에서 내 신청·선정 현황을 확인합니다. 자동 읽기는 미검증이라 직접 확인용입니다.",
    },
    {
        "id": "assaview", "name": "아싸뷰", "url": "https://assaview.co.kr/campaign_list.php",
        "home": "https://assaview.co.kr/", "web": "login",
        "login": ["네이버", "카카오", "애플"], "paid": True,
        "note": "V1.6 추가. PC 웹 로그인 후 마이페이지(https://assaview.co.kr/mypage.php)·내 캠페인(my_campaign.php)에서 확인합니다. 자동 읽기는 미검증이라 직접 확인용입니다.",
    },
    {
        "id": "modan", "name": "모두의체험단", "url": "https://modan.kr/campaigns",
        "home": "https://modan.kr/", "web": "login",
        "login": ["이메일", "카카오"], "paid": False,
        "note": "V1.6 추가. PC 웹 로그인 후 마이페이지(https://modan.kr/mypage)에서 신청·선정·리뷰 제출 현황을 확인합니다. 자동 읽기는 미검증이라 직접 확인용입니다.",
    },
    {
        "id": "musinsa", "name": "무신사 체험단", "url": "https://www.musinsa.com/preuser/main",
        "home": "https://www.musinsa.com/", "web": "live",
        "login": ["무신사" ], "paid": False,
        "note": "무신사 프리유저(체험단). 로그인 없이 공개 목록을 PC 브라우저로 읽습니다.",
    },
    {
        "id": "supermembers", "name": "슈퍼멤버스", "url": "https://www.supermembers.co.kr/",
        "home": "https://www.supermembers.co.kr/", "web": "login",
        "login": ["네이버", "자체ID"], "paid": False,
        "note": "음식점·카페 블로그 체험단. 캠페인은 로그인 후 열람.",
    },
    {
        "id": "solishop", "name": "솔리샵", "url": "https://www.solishop.kr/",
        "home": "https://www.solishop.kr/", "web": "login",
        "login": ["카카오", "네이버"], "paid": True,
        "note": "웹은 로그인 화면으로 넘어갑니다. 앱 위주 운영.",
    },
    {
        "id": "reviewnomad", "name": "리뷰노마드", "url": "",
        "home": "", "web": "app",
        "login": ["앱 계정"], "paid": False,
        "note": "모바일 앱 전용. 웹 목록이 없어 앱에서 직접 확인해야 합니다.",
    },
    {
        "id": "challengers", "name": "챌린저스", "url": "https://challengers.app/",
        "home": "https://challengers.app/", "web": "app",
        "login": ["앱 계정", "카카오"], "paid": True,
        "note": "만보기·미션 앱. 앱 안에서만 참여 가능.",
    },
    {
        "id": "baemin", "name": "배민", "url": "https://www.baemin.com/",
        "home": "https://www.baemin.com/", "web": "app",
        "login": ["배민 계정", "카카오", "네이버"], "paid": False,
        "note": "배민 앱 안의 리뷰/체험 이벤트. 웹에 공개 캠페인 목록이 없습니다.",
    },
    {
        "id": "kakao", "name": "카카오", "url": "https://www.kakao.com/",
        "home": "https://www.kakao.com/", "web": "app",
        "login": ["카카오 계정"], "paid": False,
        "note": "카카오톡 채널/선물하기 이벤트. 앱·채널에서 직접 확인.",
    },
    {
        "id": "toss", "name": "토스", "url": "https://toss.im/",
        "home": "https://toss.im/", "web": "app",
        "login": ["토스 계정"], "paid": False,
        "note": "토스 앱 안의 쇼핑/리뷰 이벤트. 앱 전용.",
    },
]
CHANNEL_MAP = {c["id"]: c for c in CHANNELS}


def channel_public_meta(c, status=None, reason=None, count=None):
    d = {
        "id": c["id"], "name": c["name"], "home": c.get("home") or c.get("url"),
        "list_url": c.get("url") or c.get("home"),
        "web": c["web"], "login": c.get("login", []), "paid": c.get("paid", False),
        "note": c.get("note", ""),
    }
    if status:
        d["status"] = status
    if reason:
        d["reason"] = reason
    if count is not None:
        d["count"] = count
    return d


# ----------------------------------------------------------------------------
# 파서: 리뷰노트 (Next.js __NEXT_DATA__)
# ----------------------------------------------------------------------------

RN_SORT_LABEL = {
    "VISIT": "방문형", "DELIVERY": "배송형", "TAKEOUT": "포장형",
    "ETC": "기타", "PAYBACK": "페이백", "REPORTER": "기자단",
}
RN_CH_LABEL = {
    "BLOG": "블로그", "BLOG_CLIP": "블로그+클립", "REELS": "릴스",
    "INSTAGRAM": "인스타", "INSTAGRAM_REELS": "인스타+릴스", "YOUTUBE": "유튜브",
    "SHORTS": "유튜브 쇼츠", "CLIP": "네이버 클립", "NAVER_TV": "네이버 클립",
    "NAVERTV": "네이버 클립", "TIKTOK": "틱톡", "BLOG_REELS": "블로그+릴스",
    "BLOG_INSTAGRAM": "블로그+인스타",
}


def parse_reviewnote():
    status, text, url = http_get("https://www.reviewnote.co.kr/campaigns")
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">([\s\S]*?)</script>', text)
    if not m:
        return None, "페이지 구조를 읽지 못했습니다 (NEXT_DATA 없음)"
    data = json.loads(m.group(1))
    objs = (((data.get("props") or {}).get("pageProps") or {}).get("data") or {}).get("objects") or []
    if not objs:
        return None, "캠페인 목록이 비어 있습니다"
    items = []
    for o in objs[:MAX_ITEMS_PER_CHANNEL * 2]:
        cid = o.get("id")
        title = norm_space(o.get("title"))
        offer = norm_space(o.get("offer"))
        sort = (o.get("sort") or "").upper()
        pp = o.get("productPurchasePoint") or 0
        inf = o.get("infPoint") or 0
        payback = o.get("paybackPlatform")
        paid = bool(pp) or sort == "PAYBACK" or bool(payback)
        it = make_item(
            id="reviewnote:%s" % cid, channel="reviewnote", channel_name="리뷰노트",
            title=title, offer=offer,
            cost_type="paid" if paid else "free",
            pay_type=("페이백" if sort == "PAYBACK" or payback else ("선구매" if pp else None)) if paid else None,
            sns=RN_CH_LABEL.get((o.get("channel") or "").upper(), o.get("channel") or ""),
            place_type=RN_SORT_LABEL.get(sort, sort),
            region=(o.get("city") or ((o.get("sido") or {}).get("name") or "")),
            applicants=o.get("applicantCount"),
            recruit=o.get("infNum"),
            close_at=o.get("applyEndAt"),
            image=(("https://img.reviewnote.cloud/" + o["imageKey"]) if o.get("imageKey") else ""),
            url="https://www.reviewnote.co.kr/campaigns/%s" % cid,
            source="https://www.reviewnote.co.kr/campaigns",
            extra={"status": o.get("status")},
        )
        if paid:
            it["price"] = to_int(pp) or None
            it["cashback"] = to_int(inf) or None
            it["user_charge"] = 0
            compute_paid(it)
        it["dday"] = dday_from_iso(it["close_at"])
        items.append(it)
    return items, None


# ----------------------------------------------------------------------------
# 파서: 체험뷰 (JSON API)
# ----------------------------------------------------------------------------
CHVU_CH = {"blog": "블로그", "reels": "릴스", "clip": "클립", "instagram": "인스타",
           "youtube": "유튜브", "shorts": "유튜브 쇼츠", "tiktok": "틱톡"}
CHVU_ACT = {"visit": "방문형", "report": "기자단", "delivery": "배송형", "online": "온라인"}


def parse_chvu():
    items = []
    base = ("https://chvu.co.kr/v2/campaigns?category=search&searchQuery=&recruitingOnly=true"
            "&sort=%2Bclose&page=")
    total = None
    for page in (1, 2):
        st, text, _ = http_get(base + str(page) + "&count=40", {"Accept": "application/json",
                                             "Referer": "https://chvu.co.kr/campaign"})
        d = json.loads(text)
        meta = d.get("meta") or {}
        if total is None:
            total = meta.get("totalCount")
        rows = d.get("data") or []
        if not rows:
            break
        for o in rows:
            cid = o.get("campaignId")
            reward = to_int(o.get("rewardPoint"))
            region = ""
            if o.get("region"):
                region = " ".join([x for x in (o["region"].get("sido"), o["region"].get("sigungu")) if x])
            it = make_item(
                id="chvu:%s" % cid, channel="chvu", channel_name="체험뷰",
                title=norm_space(o.get("title")),
                offer=norm_space(o.get("subtitle")) or ("%sP 지급" % reward if reward else ""),
                cost_type="paid" if reward else "free",
                pay_type="포인트" if reward else None,
                sns=CHVU_CH.get((o.get("channel") or "").lower(), o.get("channel") or ""),
                place_type=CHVU_ACT.get((o.get("activity") or "").lower(), o.get("activity") or ""),
                region=region,
                applicants=o.get("currentApplicants"),
                recruit=o.get("reviewerLimit"),
                close_at=epoch_ms_to_iso(o.get("closeAt")),
                image=o.get("mainImg") or "",
                url="https://chvu.co.kr/campaign/%s" % cid,
                source="https://chvu.co.kr/campaign",
                extra={"rewardPoint": reward},
            )
            if reward:
                it["cost_type"] = "free"  # 제품은 무료 제공 + 포인트 지급
                it["extra"]["reward_point"] = reward
            it["dday"] = dday_from_iso(it["close_at"])
            items.append(it)
        if len(items) >= MAX_ITEMS_PER_CHANNEL:
            break
    return items, None


# ----------------------------------------------------------------------------
# 파서: 스타일씨 (api2.stylec.co.kr:6439 JSON)
# ----------------------------------------------------------------------------
STYLEC_SNS = {"naverblog": "블로그", "instagram": "인스타", "instagramreels": "인스타+릴스",
              "youtube": "유튜브", "navertv": "네이버 클립", "tiktok": "틱톡", "": ""}
STYLEC_TYPE = {"제공": "free", "구매평": "paid", "페이백": "paid", "바로당첨": "free",
               "페이백+구매평": "paid", "방문형": "free", "배송형": "free"}


def parse_stylec():
    urls = [
        "https://api2.stylec.co.kr:6439/v1/trial?order=default&page=1&count=60&include_finish=false",
        "https://api2.stylec.co.kr/v1/trial?order=default&page=1&count=60&include_finish=false",
    ]
    status, text, _ = http_get_candidates(urls, {"Accept": "application/json",
                                                 "Referer": "https://www.stylec.co.kr/"})
    d = json.loads(text)
    if not d.get("success", True):
        return None, "스타일씨 API 응답 오류: %s" % (d.get("message") or "unknown")
    rows = ((d.get("data") or {}).get("data")) or []
    if not rows:
        return None, "캠페인 목록이 비어 있습니다"
    items = []
    for o in rows[:MAX_ITEMS_PER_CHANNEL]:
        wtype = norm_space(o.get("wr_type_label") or o.get("wr_type"))
        cashback = to_int(o.get("tr_cashback_amt"))
        price = to_int(o.get("it_price"))
        charge = to_int(o.get("it_user_charge"))
        paid = wtype in ("구매평", "페이백", "페이백+구매평") or cashback > 0
        wid = o.get("wr_id")
        it = make_item(
            id="stylec:%s" % wid, channel="stylec", channel_name="스타일씨",
            title=norm_space(o.get("wr_subject")),
            offer=norm_space(o.get("ca_name")) or wtype,
            cost_type="paid" if paid else "free",
            pay_type=("페이백" if cashback else None) if paid else None,
            sns=STYLEC_SNS.get((o.get("sns_type") or "").lower(), o.get("sns_type") or ""),
            place_type=("구매평" if paid else "제공형"),
            applicants=o.get("tr_enroll_cnt"),
            recruit=o.get("tr_recruit_max"),
            close_at=norm_space(o.get("tr_recruit_finish")),
            image=o.get("img") or "",
            url="https://www.stylec.co.kr/trials/%s" % wid,
            source="https://www.stylec.co.kr/trials/",
            extra={"cashback_type": o.get("tr_cashback_curr")},
        )
        if paid:
            it["price"] = price or None
            it["cashback"] = cashback or None
            it["user_charge"] = charge or 0
            compute_paid(it)
        it["dday"] = o.get("diffdays") if isinstance(o.get("diffdays"), int) else dday_from_iso(it["close_at"])
        items.append(it)
    return items, None


# ----------------------------------------------------------------------------
# 파서: 리뷰플레이스 (HTML)
# ----------------------------------------------------------------------------
RP_ITEM_RE = re.compile(r"<div class='item'>(.*?)</div></a></div>", re.S)


def _rp_parse(html, paid_tab=False):
    out = []
    for block in RP_ITEM_RE.findall(html):
        m = re.search(r"<a href='(/pr/\?id=(\d+)[^']*)'", block)
        if not m:
            continue
        cid = m.group(2)
        t = re.search(r"<p class='tit'>(.*?)</p>", block, re.S)
        o = re.search(r"<p class='txt'>(.*?)</p>", block, re.S)
        img = re.search(r'<img src="([^"]+)"', block)
        dd = re.search(r"<p class='date'>.*?-\s*(\d+)", block, re.S)
        ap = re.search(r"신청\s*(\d+)\s*<span>\s*/\s*(\d+)", block, re.S)
        sns = []
        if "blog_icon" in block:
            sns.append("블로그")
        if re.search(r'insta_icon|instagram', block):
            sns.append("인스타")
        if re.search(r'릴스|reels', block, re.I):
            sns.append("릴스")
        if re.search(r'클립|naver\s*tv|clip_icon', block, re.I):
            sns.append("네이버 클립")
        if re.search(r'유튜브|youtube|틱톡|tiktok', block, re.I):
            sns.append("유튜브·틱톡")
        if "구매평" in block or "rv_icon" in block:
            sns.append("구매평")
        paid = paid_tab or ("구매평" in sns)
        it = make_item(
            id="reviewplace:%s" % cid, channel="reviewplace", channel_name="리뷰플레이스",
            title=strip_tags(t.group(1)) if t else "",
            offer=strip_tags(o.group(1)) if o else "",
            cost_type="paid" if paid else "free",
            pay_type="구매평" if paid else None,
            sns="+".join(dict.fromkeys(sns)) or "블로그",
            place_type="구매평" if paid else ("방문형" if "방문" in (o.group(1) if o else "") else "제공형"),
            applicants=to_int(ap.group(1)) if ap else None,
            recruit=to_int(ap.group(2)) if ap else None,
            dday=to_int(dd.group(1)) if dd else None,
            image=(img.group(1) if img else ""),
            url="https://reviewplace.co.kr/pr/?id=%s" % cid,
            source="https://reviewplace.co.kr/pr/",
        )
        out.append(it)
    return out


def parse_reviewplace():
    st, html, _ = http_get("https://reviewplace.co.kr/pr/")
    free = _rp_parse(html, paid_tab=False)
    paid = []
    try:
        st2, html2, _ = http_get("https://reviewplace.co.kr/pr/?ct1=%EA%B5%AC%EB%A7%A4%ED%8F%89")
        paid = _rp_parse(html2, paid_tab=True)
    except Exception:
        paid = []
    # 중복 제거
    seen = set()
    items = []
    for it in free + paid:
        if it["id"] in seen:
            continue
        seen.add(it["id"])
        items.append(it)
    if not items:
        return None, "목록 HTML 구조를 읽지 못했습니다"
    return items[:MAX_ITEMS_PER_CHANNEL], None


# ----------------------------------------------------------------------------
# 파서: 디너의여왕 (HTML)
# ----------------------------------------------------------------------------
DQ_CARD_RE = re.compile(
    r'<a class="qz-dq-card__link[^"]*"\s+href="(/taste/(\d+))"\s+title="([^"]*)"(.*?)(?=<div class="qz-dq-card campaign|<div class="qz-dq-card__text|</section>)',
    re.S)


def parse_dinnerqueen():
    st, html, _ = http_get("https://dinnerqueen.net/taste")
    blocks = re.findall(r'<div class="qz-dq-card campaign[\s\S]*?(?=<div class="qz-dq-card campaign|<div class="paging|</section>|$)', html)
    items = []
    for b in blocks[:MAX_ITEMS_PER_CHANNEL]:
        m = re.search(r'href="/taste/(\d+)"\s+title="([^"]*)"', b)
        if not m:
            continue
        cid, title_attr = m.group(1), m.group(2)
        img = re.search(r'<img[^>]+src="([^"]+)"', b)
        sub = re.search(r'qz-caption-kr color-placeholder ellipsis w-500">([^<]*)<', b)
        dday = re.search(r'<span class="color-primary-dq1">(\d+)</span>일 남음', b)
        if not dday:
            if "오늘마감" in b:
                dday_n = 0
            else:
                dday_n = None
        else:
            dday_n = int(dday.group(1))
        ap = re.search(r'<strong class="color-title">신청\s*(\d+)</strong><span class="color-subtitle">/</span><span class="color-subtitle">(\d+)</span>', b)
        point = re.search(r'\+([\d,]+)P', b)
        is_premium = "프리미엄 캠페인" in b or "프리미엄" in title_attr
        place = "방문형"
        if ">배송<" in b or ">배송<" in b.replace(" ", ""):
            place = "배송형"
        sns = "블로그"
        _, sns_label = normalize_media(strip_tags(b))
        if sns_label:
            sns = sns_label
        title = re.sub(r"\s*신청하기$", "", title_attr).strip()
        items.append(make_item(
            id="dinnerqueen:%s" % cid, channel="dinnerqueen", channel_name="디너의여왕",
            title=title,
            offer=strip_tags(sub.group(1)) if sub else ("프리미엄 +%sP" % point.group(1) if point else ""),
            cost_type="free", pay_type=None,
            sns=sns, place_type=place,
            applicants=to_int(ap.group(1)) if ap else None,
            recruit=to_int(ap.group(2)) if ap else None,
            dday=dday_n,
            image=(img.group(1) if img else ""),
            url="https://dinnerqueen.net/taste/%s" % cid,
            source="https://dinnerqueen.net/taste",
            extra={"premium": is_premium, "point": to_int(point.group(1)) if point else 0},
        ))
    if not items:
        return None, "목록 HTML 구조를 읽지 못했습니다"
    return items, None


# ----------------------------------------------------------------------------
# 파서: 캐치업 (JSON API)
# ----------------------------------------------------------------------------
CCUP_CH = {"blog": "블로그", "reels": "릴스", "clip": "네이버 클립", "instagram": "인스타",
           "youtube": "유튜브", "shorts": "유튜브 쇼츠", "tiktok": "틱톡"}


def parse_ccup():
    st, text, _ = http_get("https://www.ccup.kr/api/campaigns?page=1&size=50",
                           {"Accept": "application/json", "Referer": "https://www.ccup.kr/campaigns"})
    d = json.loads(text)
    rows = d.get("items") or []
    if not rows:
        return None, "캠페인 목록이 비어 있습니다"
    items = []
    for o in rows[:MAX_ITEMS_PER_CHANNEL]:
        status_label = o.get("status")
        if status_label and status_label not in ("recruiting", "open"):
            continue
        cid = o.get("id")
        region = o.get("regionLabel") or ""
        guide = o.get("reviewGuide") or {}
        items.append(make_item(
            id="ccup:%s" % cid, channel="ccup", channel_name="캐치업",
            title=norm_space(o.get("title")),
            offer=norm_space(o.get("reward")) or "",
            cost_type="free", pay_type=None,
            sns=CCUP_CH.get((o.get("channel") or "").lower(), o.get("channel") or ""),
            place_type={"visit": "방문형", "product": "배송형", "online": "온라인"}.get(o.get("type"), o.get("type") or ""),
            region=region,
            applicants=o.get("joinedCount"),
            recruit=o.get("recruitCount"),
            close_at=None,
            image=o.get("thumbnailUrl") or "",
            url="https://www.ccup.kr/campaigns/%s" % cid,
            keywords=o.get("requiredKeywords") or [],
            source="https://www.ccup.kr/campaigns",
            extra={"mission": (o.get("mission") or "")[:400],
                   "reward_price": o.get("rewardPrice"),
                   "review_due_days": guide.get("reviewDueDays"),
                   "min_text": guide.get("minTextLength"),
                   "min_images": guide.get("minImageCount"),
                   "address": o.get("address") or ""},
        ))
    if not items:
        return None, "모집중인 캠페인이 없습니다"
    return items, None


# ----------------------------------------------------------------------------
# 파서: 레뷰 (V1.4 — 공개 JSON API + 카테고리 확장)
#   홈 화면의 네 섹션(신청 급상승·마감임박·선정확률 높은·프리미어)은 로그인 없이
#   api.weble.net/v1/campaigns/{trending,deadline,high-selection,premier} 로 열립니다.
#   trending 은 cat=카테고리 로 목록이 바뀌므로, 카테고리를 모두 돌면 중복 제거 후
#   150건 안팎이 모입니다. (2026-12-10 실제 응답으로 확인)
#   /category/*·/campaigns 같은 화면 라우트는 로그인 후에만 열려서(로그인 페이지로 이동)
#   로그인 세션이 있고 공개 API가 비었을 때만 렌더 폴백으로 읽습니다.
# ----------------------------------------------------------------------------
REVU_API = "https://api.weble.net"
REVU_HEADERS = {"Accept": "application/json", "Referer": "https://www.revu.net/",
                "Origin": "https://www.revu.net"}
REVU_MEDIA_LABEL = {"blog": "블로그", "instagram": "인스타", "insta": "인스타",
                    "reels": "릴스", "clip": "네이버 클립", "youtube": "유튜브",
                    "shorts": "유튜브 쇼츠", "tiktok": "틱톡",
                    "naver_influencer": "블로그"}
# 홈 '신청 급상승' 탭 + 캠페인 카테고리(카테고리 모달의 CATEGORY_LIST 와 같은 값)
REVU_TRENDING_CATS = [None, "맛집", "제품/생활", "제품/유아동", "제품/디지털", "제품/뷰티",
                      "제품/패션", "제품/도서", "제품/식품", "서비스/웹서비스",
                      "서비스/모바일앱", "서비스/이벤트", "서비스/교육", "기자단",
                      "반려동물", "문화"]
REVU_SECTIONS = [("deadline", {"limit": 10, "page": 1}),
                 ("high-selection", {"limit": 10, "page": 1}),
                 ("premier", {"limit": 12, "page": 1})]
MAX_ITEMS_REVU = 240
REVU_PLACE_WORDS = ("방문형", "배송형", "포장형", "테이크아웃", "온라인", "기자단", "구매평")


def _revu_json(path, params=None, timeout=FETCH_TIMEOUT):
    url = REVU_API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    st, text, _ = http_get(url, REVU_HEADERS, timeout=timeout)
    return json.loads(text)


def _revu_place(cats):
    for c in cats or []:
        if c in REVU_PLACE_WORDS:
            return "포장형" if c == "테이크아웃" else c
    return ""


def revu_item(o, section):
    """레뷰 API 응답 한 건 → 표준 캠페인 항목."""
    cid = o.get("id")
    cd = o.get("campaignData") or {}
    cs = o.get("campaignStats") or {}
    cats = o.get("category") or []
    point = to_int(cd.get("point"))
    reward = norm_space(cd.get("reward"))
    title = norm_space(o.get("item") or o.get("title") or "")
    if not title:
        return None
    # 제공 내역이 '레뷰 포인트'뿐이면 = 제품 없이 포인트만 주는 페이백 캠페인
    payback = bool(point) and reward.replace(" ", "") in ("레뷰포인트", "포인트")
    if payback:
        offer = "레뷰 포인트 %sP 페이백" % format(point, ",")
    elif reward:
        offer = reward + ((" · +%sP" % format(point, ",")) if point else "")
    else:
        offer = ""
    place = _revu_place(cats)
    region = ""
    venue = o.get("venue") or {}
    if venue.get("addressFirst"):
        region = norm_space(venue.get("addressFirst")).split(" ")[0]
    else:
        m = re.match(r"\[([^\]]{1,12})\]", title)
        if m:
            region = m.group(1)
    mlabel = REVU_MEDIA_LABEL.get((o.get("media") or "").lower(), "")
    close_at = o.get("requestEndedOn") or o.get("endedOn")
    dday = o.get("byDeadline")
    if not isinstance(dday, int):
        dday = dday_from_iso(close_at)
    it = make_item(
        id="revu:%s" % cid, channel="revu", channel_name="레뷰",
        title=title, offer=offer,
        cost_type="paid" if payback else "free",
        pay_type="페이백" if payback else None,
        media=([mlabel] if mlabel else []),
        place_type=place, region=region,
        applicants=cs.get("requestCount"), recruit=o.get("reviewerLimit"),
        dday=dday, close_at=close_at,
        image=o.get("thumbnail") or "",
        url="https://www.revu.net/campaign/%s" % cid,
        source="https://www.revu.net/",
        extra={"section": section, "point": point, "type": o.get("type"),
               "raw_media": o.get("media"), "category": cats[:4]},
    )
    if payback:
        it["cashback"] = point
    return it


def parse_revu():
    """레뷰 공개 API 로 섹션 3종 + 카테고리 전체를 모아 중복 제거."""
    found = {}
    errors = []
    jobs = []
    for name, q in REVU_SECTIONS:
        jobs.append(("/v1/campaigns/%s" % name, q, name))
    for cat in REVU_TRENDING_CATS:
        p = {"VERSION": "v1"}
        if cat:
            p["cat"] = cat
        jobs.append(("/v1/campaigns/trending", p, "trending" if cat is None else "cat:%s" % cat))

    def run(job):
        path, params, label = job
        last = None
        for attempt in (0, 1):
            try:
                return label, _revu_json(path, params)
            except urllib.error.HTTPError as e:
                last = e
                if e.code == 429 and attempt == 0:   # 잠시 쉬었다 한 번만 재시도
                    time.sleep(1.5)
                    continue
                raise
            except Exception as e:
                last = e
                if attempt == 0:
                    time.sleep(0.6)
                    continue
                raise
        raise last or RuntimeError("no response")

    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(run, j) for j in jobs]
        for f in as_completed(futs):
            try:
                label, d = f.result()
            except Exception as e:
                errors.append("%s:%s" % (type(e).__name__, str(e)[:40]))
                continue
            for o in (d or {}).get("items") or []:
                cid = o.get("id")
                if not cid or cid in found:
                    continue
                try:
                    it = revu_item(o, label)
                except Exception:
                    it = None
                if it:
                    found[cid] = it

    items = list(found.values())
    # 신청 기간이 이미 끝난 캠페인은 빼고 보여줍니다(레뷰 '마감임박' 목록에는 지난 캠페인도 섞입니다).
    # 한 건도 안 남으면 그냥 전체를 돌려줍니다(정보가 0건이 되지 않도록).
    today = datetime.now(KST).strftime("%Y-%m-%d")
    def _open(it):
        c = (it.get("close_at") or "")[:10]
        if not re.match(r"^\d{4}-\d{2}-\d{2}$", c):
            return True
        return c >= today
    fresh = [i for i in items if _open(i)]
    items = (fresh or items)[:MAX_ITEMS_REVU]
    if not items:
        return None, "레뷰 공개 API 응답이 비어 있습니다 (%s)" % (", ".join(errors[:3]) or "사유 없음")
    return items, None


def revu_session_extra(limit_urls=3):
    """공개 API 가 비었을 때만: 저장된 레뷰 로그인 세션으로 카테고리 화면을 렌더."""
    if not load_session("revu"):
        return []
    if not playwright_probe().get("ready"):
        return []
    out = []
    for u in (SESSION_CHANNELS.get("revu", {}).get("list_urls") or [])[:limit_urls]:
        try:
            html, final, _ = _render_html(u, "revu", timeout_ms=20000)
            if _looks_like_login(final):
                continue
            out.extend(parse_session_html(html, "revu", final))
        except Exception:
            continue
    return out


# ----------------------------------------------------------------------------
# 파서: 무신사 체험단 '프리유저' (V1.4)
#   https://www.musinsa.com/preuser/main — 로그인 없이 공개 목록.
#   사이트가 Cloudflare 보안 확인을 걸어 두어, 일반 HTTP 로는 403 이 날 수 있습니다.
#   → ① JSON 이 그대로 오면 그대로 파싱, ② 아니면 PC의 크로미움(Playwright)으로 열어
#     XHR 응답(JSON)을 캡처, ③ 그래도 없으면 렌더된 DOM 카드에서 링크·제목을 읽습니다.
#   셋 다 실패하면 0건 + 사유만 돌려줍니다(가짜 데이터 금지).
# ----------------------------------------------------------------------------
MUSINSA_PREUSER_URL = "https://www.musinsa.com/preuser/main"
MAX_ITEMS_MUSINSA = 60


def musinsa_rows(payload):
    """응답 JSON 안에서 캠페인 배열(content[..])을 찾아냅니다."""
    def walk(node, depth=0):
        if depth > 6:
            return None
        if isinstance(node, dict):
            rows = node.get("content")
            if isinstance(rows, list) and rows and isinstance(rows[0], dict) \
                    and ("name" in rows[0] or "eventId" in rows[0] or "mainImage" in rows[0]):
                return rows
            for v in node.values():
                r = walk(v, depth + 1)
                if r:
                    return r
        elif isinstance(node, list):
            for v in node:
                r = walk(v, depth + 1)
                if r:
                    return r
        return None
    return walk(payload) or []


def musinsa_item(o):
    eid = o.get("id") or o.get("eventId")
    if not eid:
        return None
    name = norm_space(o.get("name") or "")
    if not name:
        return None
    title = re.sub(r"\s*체험단\s*\d+\s*명\s*모집\s*$", "", name).strip() or name
    brand = ((o.get("brand") or {}).get("name") or o.get("brandName") or "").strip()
    prods = o.get("products") or []
    rep = next((p for p in prods if p.get("isRepresentative")), prods[0] if prods else {})
    prices = rep.get("prices") or {}
    sale = to_int((prices.get("salePrice") or {}).get("value"))
    normal = to_int((prices.get("normalPrice") or {}).get("value"))
    offer = brand
    if rep.get("name"):
        offer = (offer + " · " if offer else "") + norm_space(rep["name"])[:60]
    end = o.get("endDate")
    it = make_item(
        id="musinsa:%s" % eid, channel="musinsa", channel_name="무신사 체험단",
        title=title, offer=offer[:120],
        cost_type="free", pay_type=None,
        place_type="배송형",
        applicants=to_int(o.get("applicantsCount")),
        recruit=to_int(o.get("recruitmentCount")),
        close_at=end, dday=dday_from_iso(end) if end else None,
        image=o.get("mainImage") or "",
        url="https://www.musinsa.com/preuser/events/%s" % eid,
        source="https://www.musinsa.com/preuser/main",
        extra={"brand": brand, "price": sale or None, "normal_price": normal or None,
               "state": o.get("state"), "event_type": o.get("type")},
    )
    return it


def _musinsa_dom_items(html):
    """렌더된 DOM 에서 /preuser/events/{id} 링크 카드를 최소한으로 건집니다."""
    out = []
    seen = set()
    for m in re.finditer(r'<a\b[^>]*href="([^"]*?/preuser/events/(\d+)[^"]*)"[^>]*>(.*?)</a>', html or "", re.S | re.I):
        href, eid, inner = m.group(1), m.group(2), m.group(3)
        if eid in seen:
            continue
        text = strip_tags(inner)
        if len(text) < 4:
            continue
        seen.add(eid)
        title = re.sub(r"\s*체험단\s*\d+\s*명\s*모집\s*$", "", text).strip()
        title = norm_space(title)[:80]
        img = re.search(r'<img[^>]+(?:src|data-src)="([^"]+)"', inner, re.I)
        dday = re.search(r"D-(\d+)", text)
        out.append(make_item(
            id="musinsa:%s" % eid, channel="musinsa", channel_name="무신사 체험단",
            title=title, offer="", cost_type="free", place_type="배송형",
            dday=to_int(dday.group(1)) if dday else None,
            image=(urllib.parse.urljoin("https://www.musinsa.com", img.group(1)) if img else ""),
            url=urllib.parse.urljoin("https://www.musinsa.com", href),
            source="https://www.musinsa.com/preuser/main",
            extra={"dom": True},
        ))
        if len(out) >= MAX_ITEMS_MUSINSA:
            break
    return out


def parse_musinsa():
    """무신사 프리유저(체험단) 목록. 실패하면 0건 + 사유."""
    # ① 일반 HTTP 로 JSON 이 오는 경우
    try:
        st, text, _ = http_get(MUSINSA_PREUSER_URL, {"Accept": "application/json",
                                                    "Accept-Language": "ko-KR,ko;q=0.9"}, timeout=20)
        body = (text or "").lstrip()
        if body.startswith("{"):
            items = [musinsa_item(o) for o in musinsa_rows(json.loads(body))]
            items = [i for i in items if i][:MAX_ITEMS_MUSINSA]
            if items:
                return items, None
    except Exception:
        pass

    # ② PC 크로미움으로 열어 XHR JSON 캡처 (Cloudflare 보안 확인 통과 후)
    probe = playwright_probe()
    if not probe.get("ready"):
        return None, ("무신사는 Cloudflare 보안 확인을 써서 일반 HTTP 로는 막힙니다(HTTP 403). "
                      "PC 자동화(Playwright)를 설치하면 [실시간 조회]에서 PC 브라우저로 읽습니다.")
    try:
        bodies, html, _final = _render_capture_json(MUSINSA_PREUSER_URL, timeout_ms=35000)
    except Exception as e:
        msg = "%s: %s" % (type(e).__name__, str(e)[:120].replace("\n", " "))
        if "브라우저" in str(e) or "launch" in str(e).lower():
            return None, ("PC 크로미움을 열지 못했습니다 — install_auto.bat 로 Playwright 설치 후 다시 시도하세요. (%s)" % msg)
        return None, "무신사 페이지를 열지 못했습니다: %s" % msg
    for b in bodies:
        try:
            rows = musinsa_rows(json.loads(b))
        except Exception:
            continue
        items = [musinsa_item(o) for o in rows]
        items = [i for i in items if i][:MAX_ITEMS_MUSINSA]
        if items:
            return items, None
    items = _musinsa_dom_items(html)
    if items:
        return items, None
    if "보안 확인" in (html or "") or "Just a moment" in (html or "") or "cf-" in (html or ""):
        return None, ("무신사 Cloudflare 보안 확인에 막혔습니다. PC 브라우저(엣지·크롬)로 "
                      "musinsa.com 을 한 번 열어 통과시킨 뒤 다시 조회해 보세요.")
    return None, "무신사 프리유저 목록 구조를 읽지 못했습니다(사이트 개편 가능)."


PARSERS = {
    "reviewnote": parse_reviewnote,
    "chvu": parse_chvu,
    "stylec": parse_stylec,
    "reviewplace": parse_reviewplace,
    "dinnerqueen": parse_dinnerqueen,
    "ccup": parse_ccup,
    "revu": parse_revu,
    "musinsa": parse_musinsa,
}

MANUAL_REASON = {
    "supermembers": ("웹은 로그인 후에만 캠페인이 열리고, 공개 API 경로를 확인하지 못했습니다.", "login"),
    "solishop": ("웹이 로그인 화면으로 이동합니다. 앱 위주 서비스입니다.", "login"),
    "reviewnomad": ("모바일 앱 전용으로 웹 캠페인 목록이 없습니다. 앱 바로가기로 열어 확인하세요.", "app"),
    "challengers": ("모바일 앱 전용(만보기·미션)으로 웹 목록이 없습니다.", "app"),
    "baemin": ("2026-12-10 확인: www.baemin.com 에 이벤트 목록 경로가 없습니다(/event·/promotion 404). "
               "배민 앱 안에서만 열리는 리뷰·체험 이벤트입니다. 스타일씨 웹의 배민 배달 리뷰 캠페인은 수집됩니다.", "app"),
    "kakao": ("카카오 이벤트는 카카오톡 채널·선물하기 앱 안에서만 열립니다. 공개 웹 목록이 없습니다.", "app"),
    "toss": ("2026-12-10 확인: toss.im 에 이벤트 목록 경로가 없습니다(/event·/promotion 404). 토스 앱 안에서만 열립니다.", "app"),
}


def collect_channel(channel_id, refresh=False):
    """한 채널 수집. 항상 dict 반환 (예외 없음)."""
    c = CHANNEL_MAP[channel_id]
    now = time.time()
    if not refresh:
        with _cache_lock:
            hit = _cache.get(channel_id)
            if hit and now - hit["at"] < CACHE_TTL:
                return hit["payload"]

    if c["web"] in ("login", "app"):
        reason, kind = MANUAL_REASON.get(channel_id, ("이 채널은 PC서버가 직접 수집할 수 없습니다.", c["web"]))
        payload = {
            "id": channel_id, "name": c["name"], "status": kind if kind in ("login", "app") else "manual",
            "reason": reason, "count": 0, "items": [],
            "home": c.get("home"), "web": c["web"],
        }
        if c["web"] == "login" and channel_id in SESSION_CHANNELS:
            payload["session"] = session_meta(channel_id)
            if load_session(channel_id):
                started = time.time()
                items, attempts = collect_login_channel(channel_id)
                label = " · ".join(["%s: %s" % (u, r) for u, r in attempts[:4]]) or "시도 없음"
                if items:
                    payload = {
                        "id": channel_id, "name": c["name"], "status": "ok",
                        "reason": "세션으로 읽음 (%s)" % label, "count": len(items), "items": items,
                        "home": c.get("home"), "web": c["web"],
                        "session": session_meta(channel_id),
                    }
                else:
                    payload = {
                        "id": channel_id, "name": c["name"], "status": "blocked",
                        "reason": "세션은 저장됐지만 목록을 읽지 못했습니다 — %s" % label,
                        "count": 0, "items": [], "home": c.get("home"), "web": c["web"],
                        "session": session_meta(channel_id),
                    }
                payload["elapsed_ms"] = int((time.time() - started) * 1000)
            else:
                payload["reason"] = reason + " 채널 탭의 [🔑 PC 로그인 연결]로 1회 로그인하면 이 목록도 PC서버가 읽어옵니다."
        with _cache_lock:
            _cache[channel_id] = {"at": now, "payload": payload}
        return payload

    started = time.time()
    try:
        items, err = PARSERS[channel_id]()
        if channel_id == "revu" and (not items or len(items) < 80):
            # 공개 API가 줄었거나 막혔을 때만: 저장된 로그인 세션으로 카테고리 화면을 렌더(느리므로 예외적)
            extra = revu_session_extra()
            if extra:
                seen = {i["id"] for i in (items or [])}
                items = list(items or []) + [e for e in extra if e["id"] not in seen]
                err = None
        if err or not items:
            payload = {
                "id": channel_id, "name": c["name"], "status": "blocked",
                "reason": err or "수집 결과가 비어 있습니다", "count": 0, "items": [],
                "home": c.get("home"), "web": c["web"],
            }
        else:
            payload = {
                "id": channel_id, "name": c["name"], "status": "ok",
                "reason": None, "count": len(items), "items": items,
                "home": c.get("home"), "web": c["web"],
            }
    except urllib.error.HTTPError as e:
        payload = {
            "id": channel_id, "name": c["name"], "status": "blocked",
            "reason": "HTTP %s 응답 (차단 또는 주소 변경 가능성)" % e.code,
            "count": 0, "items": [], "home": c.get("home"), "web": c["web"],
        }
    except Exception as e:
        payload = {
            "id": channel_id, "name": c["name"], "status": "error",
            "reason": "%s: %s" % (type(e).__name__, str(e)[:160]),
            "count": 0, "items": [], "home": c.get("home"), "web": c["web"],
        }
    payload["elapsed_ms"] = int((time.time() - started) * 1000)
    with _cache_lock:
        _cache[channel_id] = {"at": now, "payload": payload}
    return payload


def collect_all(channel="all", cost_type="all", q="", refresh=False):
    bump_data_rev(1)      # V1.3: 다른 기기(앱)가 클라우드로 올릴 수 있게 알림
    if channel and channel != "all":
        if channel not in CHANNEL_MAP:
            raise ValueError("unknown channel: %s" % channel)
        ids = [channel]
    else:
        ids = [c["id"] for c in CHANNELS]

    results = []
    started = time.time()
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(collect_channel, cid, refresh): cid for cid in ids}
        for f in as_completed(futs):
            results.append(f.result())
    order = {c["id"]: i for i, c in enumerate(CHANNELS)}
    results.sort(key=lambda r: order.get(r["id"], 99))

    ql = (q or "").strip().lower()
    for r in results:
        items = r.get("items") or []
        if cost_type in ("free", "paid"):
            items = [it for it in items if it.get("cost_type") == cost_type]
        if ql:
            items = [it for it in items
                     if ql in (it.get("title") or "").lower()
                     or ql in (it.get("offer") or "").lower()
                     or ql in (it.get("region") or "").lower()
                     or ql in (it.get("media_text") or "").lower()
                     or any(ql in k.lower() for k in (it.get("keywords") or []))]
        r["items_filtered"] = len(items)
        r["items"] = items

    total = sum(len(r.get("items") or []) for r in results)
    summary = {
        "ok": [r["id"] for r in results if r["status"] == "ok"],
        "blocked": [r["id"] for r in results if r["status"] == "blocked"],
        "error": [r["id"] for r in results if r["status"] == "error"],
        "login": [r["id"] for r in results if r["status"] == "login"],
        "app": [r["id"] for r in results if r["status"] == "app"],
    }
    return {
        "ok": True,
        "server": {"name": APP_NAME, "version": APP_VERSION},
        "fetched_at": iso_kst(datetime.now(KST)),
        "elapsed_ms": int((time.time() - started) * 1000),
        "filter": {"channel": channel, "cost_type": cost_type, "q": q},
        "total": total,
        "summary": summary,
        "channels": results,
    }


# ----------------------------------------------------------------------------
# 신청글 생성 (규칙 기반)
# ----------------------------------------------------------------------------

def _pick(seq, seed, n=0):
    try:
        return seq[(int(seed) + n) % len(seq)]
    except Exception:
        return seq[n % len(seq)]


def _seed_of(item_id):
    s = re.sub(r"\D", "", str(item_id) or "")
    return int(s[-6:]) if s else len(str(item_id))


INTRO_OPEN = [
    "안녕하세요, {channel}에서 {title} 체험단을 신청합니다.",
    "안녕하세요! {title} 캠페인을 보고 정성껏 신청드립니다.",
    "반갑습니다. {title} 체험 후기를 남기고 싶어 신청합니다.",
]
BLOG_INTRO = [
    "저는 {blog}을 운영하며 {topic} 주제로 글을 꾸준히 쓰고 있습니다. 한 달에 {posts}편 정도 올리고 있고, 이웃 {neighbors}명과 소통하고 있습니다.",
    "{blog}에서 {topic} 이야기를 주로 다룹니다. 월 {posts}편 발행 중이고, 최근 글의 평균 조회수는 {views}회 정도입니다.",
]
MOTIVE = [
    "이번 제품은 제가 평소 관심 있던 분야라 직접 써 보고 싶었습니다.",
    "주변에서 자주 묻는 품목이라, 실제 사용 후기를 남기면 도움이 될 것 같아 지원했습니다.",
    "가격대와 성분(구성)을 꼼꼼히 비교하는 편이라, 장단점을 솔직하게 정리해 드릴 수 있습니다.",
]
PLAN = [
    "촬영은 {photos}장 이상 준비하겠습니다. 개봉 컷, 사용 장면, 결과 비교 컷으로 나눠 담겠습니다.",
    "방문/사용 과정을 단계별로 사진 {photos}장 이상 남기고, 동선과 주차·예약 정보도 함께 정리하겠습니다.",
    "첫인상, 사용감, 아쉬운 점 순서로 구성하고 사진 {photos}장과 짧은 영상 1개를 함께 올리겠습니다.",
]
KEYWORD_LINE = "요청하신 키워드({keywords})는 본문에 자연스럽게 {kw_count}회 이상 반영하겠습니다."
PROMISE = [
    "리뷰는 체험 후 {due}일 이내에 올리고, 미션(키워드·사진 수·링크)도 빠짐없이 지키겠습니다.",
    "선정되면 안내해 주신 마감일 안에 성실히 작성하고, 수정 요청이 있으면 바로 반영하겠습니다.",
    "영수증·방문 인증 등 증빙도 함께 제출하겠습니다.",
]
CLOSE = [
    "좋은 기회 주시면 정성껏 후기로 보답하겠습니다. 감사합니다.",
    "검토 부탁드립니다. 꼭 좋은 후기로 찾아뵙겠습니다!",
]


def build_draft(payload):
    title = norm_space(payload.get("title") or "체험단")
    offer = norm_space(payload.get("offer") or "")
    channel_name = norm_space(payload.get("channel_name") or payload.get("channel") or "체험단")
    blog = norm_space(payload.get("blog_name") or DEFAULT_PROFILE["name"]) or DEFAULT_PROFILE["name"]
    blog_url = norm_space(payload.get("blog_url") or DEFAULT_PROFILE["url"]) or DEFAULT_PROFILE["url"]
    naver_id = norm_space(payload.get("naver_id") or DEFAULT_PROFILE["id"])
    topic = norm_space(payload.get("topic") or "리뷰·체험")
    keywords = payload.get("keywords") or []
    keywords = [norm_space(k) for k in keywords if norm_space(k)]
    region = norm_space(payload.get("region") or "")
    place_type = norm_space(payload.get("place_type") or "")
    due = to_int(payload.get("review_due") or 7, 7)
    photos = to_int(payload.get("min_images") or 15, 15)
    posts = to_int(payload.get("posts_per_month") or 8, 8)
    neighbors = to_int(payload.get("neighbors") or 300, 300)
    views = to_int(payload.get("avg_views") or 300, 300)
    tone = norm_space(payload.get("tone") or "정중하게")
    seed = _seed_of(payload.get("id") or title)

    lines = []
    lines.append(_pick(INTRO_OPEN, seed).format(channel=channel_name, title=title))
    lines.append("")
    lines.append(_pick(BLOG_INTRO, seed, 1).format(blog=blog, topic=topic, posts=posts,
                                                   neighbors=neighbors, views=views))
    lines.append("블로그 주소: %s" % blog_url)
    lines.append("")
    lines.append(_pick(MOTIVE, seed, 2))
    if offer:
        lines.append("제공 내용은 '%s'로 확인했습니다." % offer)
    if place_type or region:
        lines.append("유형은 %s%s입니다." % (place_type or "", (" / " + region) if region else ""))
    lines.append("")
    lines.append("콘텐츠 계획")
    lines.append("1. " + _pick(PLAN, seed, 3).format(photos=photos))
    if keywords:
        lines.append("2. " + KEYWORD_LINE.format(keywords=", ".join(keywords[:5]), kw_count=2))
    lines.append("3. 체험 전 기대와 체험 후 달라진 점을 비교해, 구매를 고민하는 분께 도움이 되는 내용으로 마무리하겠습니다.")
    lines.append("")
    lines.append(_pick(PROMISE, seed, 4).format(due=due))
    lines.append("")
    lines.append(_pick(CLOSE, seed, 5))

    text = "\n".join(lines)
    if tone == "짧게":
        text = "\n".join([l for l in lines if l.strip()][:8])
    tips = [
        "블로그 소개 문장은 실제 구독자·조회수로 바꿔 주세요. 과장하면 선정 후 문제가 됩니다.",
        "캠페인 상세 페이지의 필수 키워드·사진 수·마감일을 다시 확인하세요.",
        "이 신청글은 지원용 글입니다. 후기는 직접 체험한 내용만 사실대로 쓰세요.",
        "체험단은 서브 블로그(%s / %s)로만 진행합니다." % (blog, blog_url),
    ]
    if keywords:
        tips.append("필수 키워드: " + ", ".join(keywords[:8]))
    return {
        "ok": True,
        "draft": text,
        "lines": [l for l in lines if l.strip()],
        "char_count": len(re.sub(r"\s", "", text)),
        "keywords": keywords,
        "tips": tips,
        "profile": {"naver_id": naver_id, "blog_name": blog, "blog_url": blog_url},
    }


# ----------------------------------------------------------------------------
# 브라우저 자동화 (Playwright) — PC 로그인 세션 / 신청글 자동 채우기
# ----------------------------------------------------------------------------
# 원칙
#   * Playwright 는 '선택 설치'입니다. 없으면 이 기능만 503 + 설치 안내로 막히고,
#     V1.0 수집·동기화·초안 API 는 그대로 100% 동작합니다.
#   * 세션 쿠키 값은 어떤 응답에도 넣지 않습니다. 상태 응답은 개수/저장시각만.
#   * 최종 제출은 절대 자동 클릭하지 않습니다. (확인창은 모두 취소 처리)

SESSION_CHANNELS = {
    "reviewnote": {"login_url": "https://www.reviewnote.co.kr/",
                   "list_urls": ["https://www.reviewnote.co.kr/campaigns"]},
    "chvu": {"login_url": "https://chvu.co.kr/login",
             "list_urls": ["https://chvu.co.kr/campaign"]},
    "stylec": {"login_url": "https://www.stylec.co.kr/",
               "list_urls": ["https://www.stylec.co.kr/trials/"]},
    "reviewplace": {"login_url": "https://reviewplace.co.kr/",
                    "list_urls": ["https://reviewplace.co.kr/pr/"]},
    "dinnerqueen": {"login_url": "https://dinnerqueen.net/",
                    "list_urls": ["https://dinnerqueen.net/taste"]},
    "ccup": {"login_url": "https://www.ccup.kr/",
             "list_urls": ["https://www.ccup.kr/campaigns"]},
    "revu": {"login_url": "https://www.revu.net/login",
             "list_urls": ["https://www.revu.net/",
                           "https://www.revu.net/category/%EC%A0%9C%ED%92%88",
                           "https://www.revu.net/category/%EC%A7%80%EC%97%AD",
                           "https://www.revu.net/category/%ED%94%84%EB%A6%AC%EB%AF%B8%EC%96%B4?media=blog",
                           "https://www.revu.net/special/shoppingreview"], "render": True},
    "supermembers": {"login_url": "https://www.supermembers.co.kr/signin",
                     "list_urls": ["https://www.supermembers.co.kr/"], "render": True},
    "solishop": {"login_url": "https://www.solishop.kr/sign-in",
                 "list_urls": ["https://www.solishop.kr/"], "render": True},
    # V1.5: 무신사 체험단(프리유저)도 로그인 세션을 저장할 수 있게 추가 (마이페이지 신청내역용)
    "musinsa": {"login_url": "https://www.musinsa.com/member/login",
                "list_urls": ["https://www.musinsa.com/preuser/main"], "render": True},
}

LOGIN_PATH_RE = re.compile(r"(log-?in|sign-?in|signup|sign-up|join|oauth|auth/)", re.I)
COOKIE_IGNORE = {
    "_ga", "_gid", "_gat", "_gcl_au", "_fbp", "_fpc", "_ttp", "_tt_enable_cookie",
    "_hjSessionUser", "_hjSession", "_uetsid", "_uetvid", "_pin_unauth", "_scid",
    "__cf_bm", "kiwi_session", "WCS", "NID_SES_OLD",
}
SUBMIT_TEXT_RE = re.compile(r"(완료|제출|보내기|등록\s*하기|확정|결제|신청\s*완료)")
APPLY_TEXT_RE = re.compile(r"(신청서\s*(작성|열기)|신청\s*폼|체험단\s*신청|신청하기|응모하기)")

_jobs_lock = threading.Lock()
_login_jobs = {}          # job_id -> dict (세션 값 없음)
_prefill_windows = {}     # channel -> _PrefillWindow
_probe_lock = threading.Lock()
_probe_cache = {"at": 0, "info": None}


def _ensure_sessions_dir():
    os.makedirs(SESSIONS_DIR, exist_ok=True)


def session_path(channel):
    safe = re.sub(r"[^a-z0-9_]", "", str(channel or "").lower())
    return os.path.join(SESSIONS_DIR, safe + ".json")


def load_session(channel):
    p = session_path(channel)
    if not os.path.isfile(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            state = json.load(f)
        if not isinstance(state, dict):
            return None
        if not state.get("cookies") and not state.get("origins"):
            return None
        return state
    except Exception:
        return None


def save_session(channel, state):
    _ensure_sessions_dir()
    p = session_path(channel)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(tmp, p)
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass
    with _cache_lock:
        _cache.pop(channel, None)     # 세션이 바뀌면 캐시 무효화
    return p


def delete_session(channel):
    p = session_path(channel)
    removed = False
    if os.path.isfile(p):
        try:
            os.remove(p)
            removed = True
        except Exception:
            pass
    with _cache_lock:
        _cache.pop(channel, None)
    return removed


def session_meta(channel):
    """세션 '내용' 없이 상태만. 쿠키 값은 절대 내보내지 않습니다."""
    p = session_path(channel)
    state = load_session(channel)
    meta = {"channel": channel, "has_session": bool(state),
            "saved_at": None, "cookies": 0, "origins": 0}
    if state:
        meta["cookies"] = len(state.get("cookies") or [])
        meta["origins"] = len(state.get("origins") or [])
        try:
            meta["saved_at"] = iso_kst(datetime.fromtimestamp(os.path.getmtime(p), tz=KST))
        except Exception:
            meta["saved_at"] = None
    return meta


def _host_of(url):
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _domain_match(cookie_domain, host):
    d = (cookie_domain or "").lstrip(".").lower()
    h = (host or "").lower()
    if not d or not h:
        return False
    return h == d or h.endswith("." + d)


def cookie_header(channel, url):
    """저장된 세션에서 해당 URL에 맞는 Cookie 헤더를 만듭니다 (내부용)."""
    state = load_session(channel) or {}
    host = _host_of(url)
    path = urllib.parse.urlparse(url).path or "/"
    now = time.time()
    parts = []
    for c in state.get("cookies") or []:
        if not isinstance(c, dict):
            continue
        if not _domain_match(c.get("domain"), host):
            continue
        cp = c.get("path") or "/"
        if not path.startswith(cp):
            continue
        exp = c.get("expires")
        if isinstance(exp, (int, float)) and exp > 0 and exp < now:
            continue
        name = c.get("name")
        if not name:
            continue
        parts.append("%s=%s" % (name, c.get("value") or ""))
    return "; ".join(parts)


def _looks_like_login(url):
    try:
        u = urllib.parse.urlparse(url or "")
    except Exception:
        return False
    return bool(LOGIN_PATH_RE.search(u.path or "/"))


def _looks_like_login_html(html):
    low = (html or "")[:4000].lower()
    return ("type=\"password\"" in low or "type='password'" in low) and ("로그인" in (html or "")[:4000])


def _same_site(host, other):
    a = (host or "").lstrip(".").lower()
    b = (other or "").lstrip(".").lower()
    if not a or not b:
        return False
    return b == a or b.endswith("." + a) or a.endswith("." + b)


def playwright_probe(force=False):
    """설치 여부만 확인 (브라우저를 띄우지 않음). 30초 캐시."""
    now = time.time()
    with _probe_lock:
        if not force and _probe_cache["info"] and now - _probe_cache["at"] < 30:
            return dict(_probe_cache["info"])
    info = {"installed": False, "browser": False, "version": None, "error": None,
            "ready": False, "install_file": "install_auto.bat",
            "install_cmd": "pip install playwright && python -m playwright install chromium"}
    try:
        import playwright  # noqa: F401
        info["installed"] = True
        try:
            from importlib.metadata import version as _pkg_version
            info["version"] = _pkg_version("playwright")
        except Exception:
            info["version"] = None
    except Exception as e:
        info["error"] = "Playwright 모듈이 없습니다 (%s)" % type(e).__name__
        with _probe_lock:
            _probe_cache.update({"at": now, "info": dict(info)})
        return info
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            exe = p.chromium.executable_path
        info["browser"] = bool(exe and os.path.exists(exe))
        info["executable"] = exe
        if not info["browser"]:
            info["error"] = "chromium 실행 파일이 없습니다. install_auto.bat 을 실행하세요."
    except Exception as e:
        info["browser"] = False
        info["error"] = "%s: %s" % (type(e).__name__, str(e)[:160])
    info["ready"] = bool(info["installed"] and info["browser"])
    if info.get("executable"):
        info["executable"] = os.path.basename(os.path.dirname(info["executable"]))
    with _probe_lock:
        _probe_cache.update({"at": now, "info": dict(info)})
    return dict(info)


def _pw_headless():
    return (os.environ.get("RH_PW_HEADLESS") or "").strip().lower() in ("1", "true", "yes", "on")


def _launch_browser(p, force_headless=False):
    """영구 프로필(data/pw-profile) 창을 엽니다.
    한 번 로그인해 두면 [공식페이지]로 직접 둘러볼 때도 로그인이 유지됩니다.
    (예전 data/sessions/{channel}.json 세션 파일도 그대로 호환됩니다.)"""
    os.makedirs(PROFILE_DIR, exist_ok=True)
    headless = bool(force_headless or _pw_headless())
    kw = dict(locale="ko-KR", viewport={"width": 1280, "height": 900})
    try:
        return p.chromium.launch_persistent_context(PROFILE_DIR, headless=headless, **kw), \
            ("headless" if headless else "headed")
    except Exception as e:
        if headless:
            raise
        log("headed launch failed -> headless fallback: %s" % str(e)[:120])
        return p.chromium.launch_persistent_context(PROFILE_DIR, headless=True, **kw), "headless-fallback"


class _BrowserManager(object):
    """Playwright 는 만든 스레드에서만 만질 수 있습니다.
    그래서 로그인·자동 채우기·공식페이지 열기·닫기를 모두 이 전용 스레드에서 처리합니다.
    창은 하나(영구 프로필)뿐이고, 탭만 여러 개 띄웁니다."""

    def __init__(self):
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.thread = None
        self.pw = None
        self.ctx = None
        self.mode = None
        self.boot_error = None
        self.pages = {}          # channel -> Playwright Page (자동 채우기 창)
        self.manual = []         # 공식페이지로 연 페이지들
        self.started_at = None
        self.last_command_at = None
        self.commands = 0
        # 1.3.1: 창을 닫았을 때 자동 복구 상태 (워커 스레드에서만 갱신)
        self.ctx_ok = False           # ctx 가 살아 있다고 워커가 확인한 값 (다른 스레드는 이 값만 읽음)
        self.closed_events = 0        # 창이 닫힌 횟수
        self.recoveries = 0           # 닫힌 컨텍스트를 자동으로 다시 연 횟수
        self.last_closed_at = None
        self.last_close_reason = None
        self.last_recovery_at = None
        self.last_recovery_reason = None

    # -- 상태 --
    def alive(self):
        return self.thread is not None and self.thread.is_alive()

    def status(self):
        return {
            "running": bool(self.ctx is not None and self.ctx_ok),
            "mode": self.mode,
            "pages": sorted(self.pages.keys()),
            "manual_pages": len(self.manual),
            "started_at": self.started_at,
            "last_command_at": self.last_command_at,
            "commands": self.commands,
            "profile": PROFILE_DIR,
            "profile_exists": os.path.isdir(PROFILE_DIR),
            "boot_error": self.boot_error,
            # 1.3.1: 창을 닫아도 다음 명령에서 자동으로 다시 엽니다
            "ctx_alive": bool(self.ctx_ok and self.ctx is not None),
            "closed_events": self.closed_events,
            "recoveries": self.recoveries,
            "last_closed_at": self.last_closed_at,
            "last_close_reason": self.last_close_reason,
            "last_recovery_at": self.last_recovery_at,
            "last_recovery_reason": self.last_recovery_reason,
        }

    # -- 실행 --
    def call(self, fn, *args, **kwargs):
        timeout = float(kwargs.pop("timeout", 120))
        with self.lock:
            if not self.alive():
                self.boot_error = None
                self.thread = threading.Thread(target=self._spin, name="rh-browser", daemon=True)
                self.thread.start()
                deadline = time.time() + 20
                while time.time() < deadline and self.pw is None and self.boot_error is None:
                    time.sleep(0.05)
            if self.boot_error:
                raise RuntimeError(self.boot_error)
            if not self.alive() and self.pw is None:
                raise RuntimeError("브라우저 스레드를 시작하지 못했습니다")
        cmd = {"fn": fn, "args": args, "done": threading.Event(), "result": None, "error": None}
        self.q.put(cmd)
        if not cmd["done"].wait(timeout):
            raise TimeoutError("브라우저 작업 시간 초과(%ds)" % int(timeout))
        if cmd["error"] is not None:
            raise cmd["error"]
        return cmd["result"]

    def _spin(self):
        try:
            from playwright.sync_api import sync_playwright
        except Exception as e:
            self.boot_error = "playwright import 실패: %s" % e
            return
        try:
            if self.pw is None:
                self.pw = sync_playwright().start()
        except Exception as e:
            self.boot_error = "playwright 시작 실패: %s" % e
            return
        while True:
            cmd = self.q.get()
            if cmd is None:
                break
            try:
                cmd["result"] = cmd["fn"](self, *cmd["args"])
            except BaseException as e:   # noqa: BLE001 - 워커는 죽으면 안 됨
                cmd["error"] = e
            finally:
                cmd["done"].set()
        self._shutdown()

    def _shutdown(self):
        try:
            if self.ctx is not None:
                self.ctx.close()
        except Exception:
            pass
        try:
            if self.pw is not None:
                self.pw.stop()
        except Exception:
            pass
        self.ctx = None
        self.ctx_ok = False
        self.pw = None
        self.pages.clear()
        self.manual = []


_bm = _BrowserManager()


def _bm_ctx_alive(bm, ctx=None):
    """(워커 스레드) 컨텍스트가 아직 살아 있는지 확인합니다.

    Windows 실기기에서는 사용자가 크로미움 창을 닫아도 ctx.pages 접근이 예외 없이
    통과해 버립니다. 그래서 pages 뿐 아니라 ctx.browser 연결 상태까지 함께 봅니다.
    """
    c = bm.ctx if ctx is None else ctx
    if c is None:
        return False
    try:
        _ = c.pages                      # 닫힌 컨텍스트는 여기서 예외가 나는 경우가 많음
    except Exception:
        return False
    try:
        browser = c.browser              # 영구 프로필도 browser 객체를 갖습니다
    except Exception:
        browser = None
    if browser is not None:
        try:
            if not browser.is_connected():
                return False
        except Exception:
            return False
    return True


def _bm_forget_context(bm, ctx, reason=""):
    """(워커 스레드) 닫힌 컨텍스트와 그 안의 죽은 페이지 참조를 버립니다."""
    if ctx is not None:
        try:
            ctx.close()                  # 이미 닫힌 창이면 그냥 무시됩니다
        except Exception:
            pass
    if bm.ctx is ctx:
        bm.ctx = None
        bm.ctx_ok = False
        bm.pages.clear()                 # 닫힌 창의 페이지는 모두 쓸 수 없습니다
        bm.manual = []
    if reason:
        bm.last_closed_at = iso_kst(datetime.now(KST))
        bm.last_close_reason = reason
        log("browser context released (%s) -> 다음 명령에서 새 창을 엽니다" % reason)


def _bm_bind_close(bm, ctx):
    """(워커 스레드) 창이 닫히면 컨텍스트 참조·페이지 목록을 즉시 정리합니다."""
    def _on_close(*_a):
        bm.closed_events += 1
        bm.last_closed_at = iso_kst(datetime.now(KST))
        if bm.ctx is ctx:
            bm.ctx = None
            bm.ctx_ok = False
            bm.pages.clear()
            bm.manual = []
            bm.last_close_reason = "close-event"
            log("browser window closed -> 컨텍스트를 비웠습니다 (다음 명령에서 자동 재시작)")
    try:
        ctx.on("close", _on_close)
    except Exception as e:
        log("close listener warn: %s" % str(e)[:120])


def _bm_context(bm):
    """(워커 스레드) 영구 프로필 컨텍스트를 준비해 돌려줍니다.

    1.3.1: 사용자가 창을 닫아도 다음 명령에서 자동으로 새 창을 엽니다.
    """
    if bm.ctx is not None:
        if _bm_ctx_alive(bm):
            return bm.ctx
        _bm_forget_context(bm, bm.ctx, "closed-detected")
    err = None
    for attempt in (1, 2):
        try:
            bm.ctx, bm.mode = _launch_browser(bm.pw)
            break
        except Exception as e:
            err = e
            bm.ctx = None
            bm.ctx_ok = False
            if attempt == 1:
                # 방금 닫은 창이 프로필을 놓는 데 잠깐 걸릴 수 있음 (Windows)
                log("browser launch retry in 1.2s: %s" % str(e)[:120])
                time.sleep(1.2)
    if bm.ctx is None:
        bm.mode = "error"
        raise RuntimeError("브라우저 창을 열지 못했습니다: %s" % str(err)[:160])
    bm.ctx_ok = True
    _bm_bind_close(bm, bm.ctx)
    bm.started_at = iso_kst(datetime.now(KST))
    log("persistent browser ready (%s, profile=%s)" % (bm.mode, PROFILE_DIR))
    return bm.ctx


def _bm_new_page(bm, ctx=None):
    """(워커 스레드) 새 탭을 엽니다.

    닫힌 창에서 ctx.new_page() 는 'Target page, context or browser has been closed'
    로 실패합니다. 그때는 닫힌 컨텍스트를 버리고 새 창을 연 뒤 한 번 더 시도합니다.
    """
    ctx = bm.ctx if ctx is None else ctx
    page = None
    err = None
    for attempt in (1, 2):
        if ctx is None:
            ctx = _bm_context(bm)         # 창이 없으면 새로 엽니다
        try:
            page = ctx.new_page()
            break
        except Exception as e:
            err = e
            if attempt == 2 or ctx is not bm.ctx:
                break
            # 닫힌 컨텍스트 (Windows 는 pages 접근이 통과해 여기까지 옴)
            bm.recoveries += 1
            bm.last_recovery_at = iso_kst(datetime.now(KST))
            bm.last_recovery_reason = str(e)[:200]
            log("new_page failed (%s) -> 닫힌 창을 버리고 새 창으로 복구합니다" % type(e).__name__)
            _bm_forget_context(bm, ctx, "new-page-failed")
            ctx = _bm_context(bm)         # 새 브라우저 컨텍스트를 다시 엽니다
    if page is None:
        raise RuntimeError("브라우저 창이 닫혀 있어 새 창을 열지 못했습니다: %s" % str(err)[:160])
    try:
        page.set_default_timeout(15000)
    except Exception:
        pass
    return page


def _fresh_session_cookies(state, host, baseline):
    """처음 본(새로 생긴) 세션성 쿠키가 있는지 (게스트 쿠키 오탐 방지)."""
    cookies = [c for c in (state or {}).get("cookies") or [] if isinstance(c, dict)]
    names = {(c.get("name") or "", (c.get("domain") or "").lstrip(".")) for c in cookies}
    fresh = names - (baseline or set())
    for name, dom in fresh:
        if name in COOKIE_IGNORE or not name:
            continue
        if _domain_match(dom, host):
            return True
    return False


def _save_sessions_from_state(state, only=None):
    """storageState 를 채널별 세션 파일과 맞춰 둡니다 (예전 방식 호환·다른 도구 호환)."""
    cookies = [c for c in (state or {}).get("cookies") or [] if isinstance(c, dict)]
    saved = 0
    for cid, meta in SESSION_CHANNELS.items():
        if only and cid != only:
            continue
        urls = [meta.get("login_url")] + list(meta.get("list_urls") or [])
        hosts = {_host_of(u) for u in urls if u}
        mine = [c for c in cookies if any(_domain_match(c.get("domain"), h) for h in hosts)]
        if mine:
            save_session(cid, {"cookies": mine, "origins": (state or {}).get("origins") or []})
            saved += 1
    return saved


def _bm_save_profile_sessions(bm):
    """프로필 쿠키를 채널별 세션 파일과 맞춰 둡니다 (예전 방식 호환·다른 도구 호환)."""
    if bm.ctx is None or not _bm_ctx_alive(bm):
        return 0
    try:
        state = bm.ctx.storage_state()
    except Exception:
        return 0
    return _save_sessions_from_state(state)


def _bm_read_profile_state(bm, tries=2):
    """(워커 스레드) 닫힌 창의 프로필에서 쿠키를 다시 읽습니다.

    사람이 로그인한 뒤 창을 닫아도 세션을 잃지 않도록, 화면에 띄우지 않는
    헤드리스 창으로 같은 프로필을 잠깐 열어 storageState 를 읽고 바로 닫습니다.
    (프로필 잠금 등으로 실패하면 None — 기존처럼 0건으로 정직하게 보고합니다)
    """
    for i in range(max(1, int(tries))):
        ctx = None
        try:
            ctx, _mode = _launch_browser(bm.pw, force_headless=True)
            try:
                return ctx.storage_state()
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass
        except Exception as e:
            log("profile state read %d/%d failed: %s" % (i + 1, tries, str(e)[:120]))
            try:
                if ctx is not None:
                    ctx.close()
            except Exception:
                pass
            time.sleep(1.0)
    return None



def _bm_clear_channel_cookies(bm, channel):
    """(워커 스레드) 한 채널의 쿠키만 프로필에서 지웁니다. 나머지 로그인은 유지."""
    meta = SESSION_CHANNELS.get(channel) or {}
    urls = [meta.get("login_url")] + list(meta.get("list_urls") or [])
    hosts = {_host_of(u) for u in urls if u}
    if not _bm_ctx_alive(bm) or not hosts:
        return 0
    try:
        cookies = bm.ctx.cookies()
    except Exception:
        return 0
    keep = [c for c in cookies if not any(_domain_match(c.get("domain"), h) for h in hosts)]
    removed = len(cookies) - len(keep)
    if removed:
        try:
            bm.ctx.clear_cookies()
            if keep:
                bm.ctx.add_cookies(keep)
        except Exception as e:
            log("profile cookie clear warn: %s" % str(e)[:100])
    return removed


def _new_job(kind, channel):
    jid = "%s-%s-%s" % (kind, channel, uuid.uuid4().hex[:8])
    job = {"id": jid, "kind": kind, "channel": channel, "state": "queued",
           "message": "준비 중", "mode": None, "cookies": 0, "detected": False,
           "error": None, "started_at": iso_kst(datetime.now(KST)),
           "updated_at": iso_kst(datetime.now(KST))}
    with _jobs_lock:
        _login_jobs[jid] = job
        # 오래된 작업은 정리 (20개 초과)
        if len(_login_jobs) > 20:
            for k in list(_login_jobs.keys())[:len(_login_jobs) - 20]:
                _login_jobs.pop(k, None)
    return job


def _job_update(job, **kw):
    with _jobs_lock:
        job.update(kw)
        job["updated_at"] = iso_kst(datetime.now(KST))


def _login_detected(state, url, host, baseline):
    """로그인 페이지를 벗어났고 + 새 세션성 쿠키가 생겼을 때만 감지 (게스트 쿠키 오탐 방지)."""
    if _looks_like_login(url):
        return False
    if not _same_site(host, _host_of(url)):
        return False
    return _fresh_session_cookies(state, host, baseline)


def _safe_url(u):
    """쿼리·토큰을 빼고 scheme://host/path 만 남깁니다 (상태 응답용)."""
    try:
        p = urllib.parse.urlparse(u or "")
        return "%s://%s%s" % (p.scheme or "", p.netloc or "", p.path or "")
    except Exception:
        return ""


def _bm_login(bm, job, channel, login_url, timeout_s):
    """(워커 스레드) 로그인 창을 열고 완료를 감지해 세션을 저장합니다."""
    ctx = _bm_context(bm)
    page = _bm_new_page(bm, ctx)
    ctx = bm.ctx or ctx                 # 복구로 컨텍스트가 바뀌었을 수 있음
    host = _host_of(login_url)
    baseline = None
    try:
        st0 = ctx.storage_state()
        baseline = {(c.get("name") or "", (c.get("domain") or "").lstrip("."))
                    for c in (st0 or {}).get("cookies") or [] if isinstance(c, dict)}
    except Exception:
        baseline = None
    state = None
    window_closed = False
    _job_update(job, mode=bm.mode, state="running",
                message=("PC 화면에 열린 브라우저에서 로그인하세요. 완료되면 자동으로 저장됩니다."
                         if bm.mode == "headed" else
                         "화면이 없는 환경이라 헤드리스로 열었습니다. 로그인 완료가 감지되면 저장합니다."))
    try:
        page.goto(login_url, wait_until="domcontentloaded", timeout=45000)
    except Exception as e:
        log("login navigate warn: %s" % str(e)[:100])
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not _bm_ctx_alive(bm, ctx):    # 사람이 창을 닫음 → 기다리지 않고 정리 단계로
            window_closed = True
            break
        try:
            state = ctx.storage_state()
        except Exception:
            pass
        cookies = [c for c in (state or {}).get("cookies") or [] if isinstance(c, dict)]
        if baseline is None:
            baseline = {(c.get("name") or "", (c.get("domain") or "").lstrip(".")) for c in cookies}
        try:
            cur = page.url
        except Exception:
            cur = ""
        _job_update(job, cookies=len(cookies), current_url=_safe_url(cur))
        if _login_detected(state, cur, host, baseline):
            _job_update(job, detected=True, message="로그인 완료를 감지했습니다. 세션을 저장하는 중…")
            break
        try:
            page.wait_for_timeout(1000)
        except Exception:
            time.sleep(1)
    if window_closed:
        _job_update(job, message="브라우저 창이 닫혔습니다. 프로필에 남은 로그인을 확인하는 중…")
        state = _bm_read_profile_state(bm)     # 닫힌 창 대신 프로필에서 쿠키 다시 읽기
    else:
        try:
            state = ctx.storage_state()
        except Exception:
            state = None
    cookies = len((state or {}).get("cookies") or [])
    if cookies and not job.get("detected") and _fresh_session_cookies(state, host, baseline):
        _job_update(job, detected=True)
    # 프로필에 로그인이 남으므로 로그인 탭은 닫아 둡니다 (공식페이지로 다시 열면 로그인 유지).
    if not window_closed:
        try:
            page.close()
        except Exception:
            pass
    if cookies:
        save_session(channel, state)
        _save_sessions_from_state(state)
    return {"cookies": cookies, "mode": bm.mode, "window_closed": window_closed}


def _login_worker(job, channel, login_url, timeout_s):
    try:
        res = _bm.call(_bm_login, job, channel, login_url, timeout_s,
                       timeout=int(timeout_s) + 90)
    except Exception as e:
        _job_update(job, state="error", message="로그인 창을 열지 못했습니다: %s" % str(e)[:160],
                    error=str(e)[:300])
        return
    cookies = int(res.get("cookies") or 0)
    mode = res.get("mode")
    if cookies:
        msg = ("로그인 세션을 저장했습니다 (쿠키 %d개). 영구 프로필에도 저장되어 [공식페이지]로 열 때도 로그인이 유지됩니다." % cookies)
        if not job.get("detected"):
            msg = "창을 닫아 현재 세션을 저장했습니다 (쿠키 %d개)." % cookies
        _job_update(job, state="saved", cookies=cookies, mode=mode, message=msg)
    else:
        msg = "로그인 정보를 찾지 못했습니다 (쿠키 0개). 창을 닫기 전에 로그인을 완료했는지 확인하세요."
        if res.get("window_closed"):
            msg = ("브라우저 창이 닫혀 로그인 정보를 저장하지 못했습니다. "
                   "다시 [🔑 PC 로그인 연결]을 누르면 새 창이 열립니다. "
                   "로그인을 마친 뒤에는 창을 닫지 말고 완료 감지를 기다려 주세요.")
        _job_update(job, state="closed", cookies=0, mode=mode,
                    message=msg, window_closed=bool(res.get("window_closed")))


def start_login_job(channel, login_url=None, timeout_s=300):
    meta = SESSION_CHANNELS.get(channel) or {}
    url = (login_url or meta.get("login_url") or "").strip()
    if not url.startswith("http"):
        raise ValueError("login url required")
    job = _new_job("login", channel)
    t = threading.Thread(target=_login_worker, args=(job, channel, url, int(timeout_s)), daemon=True)
    t.start()
    return job


class _PrefillWindow(object):
    def __init__(self, channel, url):
        self.channel = channel
        self.url = url
        self.ready = threading.Event()
        self.result = None
        self.closed = False
        self.mode = None
        self.browser = None
        self.close_requested = False
        self.opened_at = iso_kst(datetime.now(KST))


def _visible_handler(page):
    """자동 제출로 이어질 수 있는 확인창은 모두 '취소'합니다."""
    try:
        page.on("dialog", lambda d: d.dismiss())
    except Exception:
        pass


def _click_apply_entry(page):
    """신청 '양식'을 여는 진입 버튼만 조심스럽게 누릅니다. 제출 문구는 제외."""
    if page.query_selector("textarea:visible, [contenteditable='true']:visible"):
        return False
    cands = []
    for sel in ("button", "a", "[role=button]"):
        for el in page.query_selector_all(sel):
            try:
                if not el.is_visible():
                    continue
                txt = re.sub(r"\s+", " ", el.inner_text() or "").strip()
            except Exception:
                continue
            if not txt or len(txt) > 24:
                continue
            if SUBMIT_TEXT_RE.search(txt):
                continue
            if not APPLY_TEXT_RE.search(txt):
                continue
            cands.append(el)
    for el in cands[:1]:
        try:
            el.click(timeout=3000)
            return True
        except Exception:
            continue
    return False


def _fill_draft_fields(page, draft, blog_url):
    """신청 한마디/내용 + 블로그 주소만 채웁니다. 제출은 하지 않습니다."""
    filled = {"draft": False, "blog": False, "apply_clicked": False, "draft_field": None}
    try:
        filled["apply_clicked"] = _click_apply_entry(page)
        if filled["apply_clicked"]:
            page.wait_for_timeout(1200)
    except Exception:
        pass

    # 1) 블로그 주소 입력란
    blog_selectors = [
        "input[type='url']:visible",
        "input[placeholder*='블로그']:visible",
        "input[name*='blog' i]:visible",
        "input[id*='blog' i]:visible",
        "input[placeholder*='url' i]:visible",
        "input[placeholder*='주소']:visible",
    ]
    for sel in blog_selectors:
        try:
            els = page.query_selector_all(sel)
        except Exception:
            els = []
        for el in els:
            try:
                if not el.is_visible() or not el.is_editable():
                    continue
                el.fill(blog_url)
                filled["blog"] = True
                break
            except Exception:
                continue
        if filled["blog"]:
            break

    # 2) 신청 한마디/내용 입력란 (라벨·placeholder 힌트 우선)
    hint = re.compile(r"(신청|한마디|소개|내용|사연|지원|메모|코멘트|comment|message)", re.I)
    best = None
    best_score = 0
    try:
        areas = page.query_selector_all("textarea:visible, [contenteditable='true']:visible")
    except Exception:
        areas = []
    for el in areas:
        try:
            if not el.is_visible() or not el.is_editable():
                continue
            attrs = " ".join([
                el.get_attribute("placeholder") or "", el.get_attribute("name") or "",
                el.get_attribute("id") or "", el.get_attribute("aria-label") or "",
            ])
            box = el.bounding_box() or {"width": 0, "height": 0}
            score = (2 if hint.search(attrs) else 0) + (1 if box.get("width", 0) > 200 else 0)
            if best is None or score > best_score:
                best, best_score = el, score
        except Exception:
            continue
    if best is not None:
        try:
            best.fill(draft)
            filled["draft"] = True
            filled["draft_field"] = "textarea"
        except Exception:
            try:
                best.click()
                page.keyboard.insert_text(draft)
                filled["draft"] = True
                filled["draft_field"] = "contenteditable"
            except Exception:
                pass
    return filled


def _bm_close_page(bm, channel):
    """(워커 스레드) 채널별 자동 채우기 창을 닫습니다."""
    page = bm.pages.pop(channel, None)
    if page is not None:
        try:
            page.close()
        except Exception:
            pass
    return page is not None


def _auto_dialog(auto, dialog):
    """자동 신청에서만 확인창을 '확인'으로 넘깁니다. (일반 자동 채우기는 모두 취소)"""
    try:
        auto.setdefault("dialogs", []).append(str(dialog.message)[:200])
    except Exception:
        pass
    try:
        dialog.accept()
    except Exception:
        pass


def _find_submit_button(page):
    """실제 '제출' 버튼만 찾습니다. (신청 양식을 여는 버튼은 제외)"""
    for sel in ("button:visible", "[type=submit]:visible", "[role=button]:visible", "a:visible"):
        try:
            els = page.query_selector_all(sel)
        except Exception:
            els = []
        for el in els:
            try:
                if not el.is_visible() or not el.is_enabled():
                    continue
                txt = re.sub(r"\s+", " ", el.inner_text() or "").strip()
            except Exception:
                continue
            if not txt or len(txt) > 20:
                continue
            if APPLY_TEXT_RE.search(txt):
                continue
            if not SUBMIT_TEXT_RE.search(txt):
                continue
            return el
    return None


def _auto_submit(page, auto):
    """조건을 통과한 경우에만 제출 버튼을 한 번 누르고 결과를 판정합니다."""
    out = {"result": "unknown", "submitted": False, "message": "", "button": None, "dialogs": []}
    try:
        body = page.inner_text("body")[:6000]
    except Exception:
        body = ""
    if re.search(r"페이백|예치금|유료\s*캠페인", body):
        out.update(result="paid_blocked", message="페이지에 페이백·예치금 표시가 있어 자동 제출을 멈췄습니다.")
        return out
    btn = _find_submit_button(page)
    if btn is None:
        out.update(result="no_button", message="제출 버튼을 찾지 못했습니다. PC 화면에서 직접 확인해 주세요.")
        return out
    try:
        out["button"] = re.sub(r"\s+", " ", btn.inner_text() or "").strip()[:30]
    except Exception:
        pass
    try:
        btn.click(timeout=5000)
    except Exception as e:
        out.update(result="click_failed", message="제출 버튼을 누르지 못했습니다: %s" % str(e)[:120])
        return out
    try:
        page.wait_for_timeout(2600)
    except Exception:
        pass
    try:
        txt = page.inner_text("body")[:6000]
    except Exception:
        txt = ""
    try:
        cur = (page.url or "").lower()
    except Exception:
        cur = ""
    low = txt.lower()
    if "이미 신청" in txt or "already applied" in low:
        out.update(result="already", message="이미 신청한 캠페인으로 보입니다.")
    elif ("신청이 완료" in txt or "신청 완료" in txt or "접수되었습니다" in txt or "접수 완료" in txt
          or "정상적으로 접수" in txt or "submitted" in cur or "submitted" in low):
        out.update(result="submitted", submitted=True,
                   message="자동 신청 완료 — 제출 버튼까지 눌렀습니다.")
    elif any(k in txt for k in ("필수", "입력해주세요", "입력해 주세요", "다시 확인", "선택해 주세요")):
        out.update(result="needs_input", message="추가 입력이 필요합니다. PC 화면에서 확인해 주세요.")
    else:
        out.update(result="unknown", message="제출을 눌렀지만 완료 문구를 확인하지 못했습니다. PC 화면을 확인하세요.")
    out["dialogs"] = auto.get("dialogs") or []
    return out


def _bm_prefill(bm, win, channel, url, draft, blog_url, session_state, auto):
    """(워커 스레드) 영구 프로필 창에서 신청글·블로그 주소를 채웁니다. (기본은 제출 안 함)"""
    ctx = _bm_context(bm)
    _bm_close_page(bm, channel)
    page = _bm_new_page(bm, ctx)
    win.page = page
    win.mode = bm.mode
    if auto and auto.get("submit"):
        page.on("dialog", lambda d: _auto_dialog(auto, d))
    else:
        _visible_handler(page)
    navigated = True
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=45000)
    except Exception as e:
        navigated = False
        log("prefill navigate warn: %s" % str(e)[:120])
    try:
        page.wait_for_timeout(1800)
    except Exception:
        pass
    try:
        cur = page.url
    except Exception:
        cur = ""
    result = None
    if _looks_like_login(cur):
        result = {"ok": False, "code": "login_required", "mode": "login", "url": cur,
                  "draft": draft, "session_used": bool(session_state),
                  "message": "로그인 페이지로 이동했습니다. [🔑 PC 로그인 연결]로 한 번 로그인해 두세요."}
    elif not navigated:
        result = {"ok": False, "code": "page_error", "mode": "error", "url": cur, "draft": draft,
                  "message": "캠페인 페이지를 열지 못했습니다. 주소를 확인하세요."}
    else:
        filled = _fill_draft_fields(page, draft, blog_url)
        if auto and auto.get("submit"):
            outcome = _auto_submit(page, auto)
            result = {"ok": outcome.get("submitted") is True,
                      "code": outcome.get("result"), "mode": "auto-submit", "url": page.url,
                      "filled": filled, "draft": draft, "session_used": bool(session_state),
                      "browser_mode": bm.mode, "auto": outcome,
                      "message": outcome.get("message")}
        elif filled["draft"] or filled["blog"]:
            parts = []
            if filled["draft"]:
                parts.append("신청글")
            if filled["blog"]:
                parts.append("블로그 주소")
            result = {"ok": True, "mode": "filled", "url": page.url, "filled": filled,
                      "draft": draft, "session_used": bool(session_state),
                      "browser_mode": bm.mode,
                      "message": "PC 브라우저에 %s를 채웠습니다. 화면에서 확인한 뒤 직접 제출하세요. (자동 제출 안 함)"
                                 % "·".join(parts)}
        else:
            result = {"ok": True, "mode": "fallback", "url": page.url, "filled": filled,
                      "draft": draft, "session_used": bool(session_state),
                      "browser_mode": bm.mode,
                      "message": "입력칸을 찾지 못했습니다. 캠페인 페이지를 열어 두었으니 초안을 복사해 붙여넣으세요."}
    if result.get("code") in ("login_required", "page_error"):
        try:
            page.close()
        except Exception:
            pass
    else:
        bm.pages[channel] = page
    win.result = result
    return result


def start_prefill(channel, url, draft, blog_url, auto=None):
    win = _PrefillWindow(channel, url)
    state = load_session(channel)
    _prefill_windows[channel] = win

    def run():
        try:
            _bm.call(_bm_prefill, win, channel, url, draft, blog_url, state, auto, timeout=120)
            if (win.result or {}).get("code") in ("login_required", "page_error"):
                win.closed = True
        except Exception as e:
            win.result = {"ok": False, "code": "prefill_error", "mode": "error", "draft": draft,
                          "message": "자동 채우기 중 오류: %s" % str(e)[:160]}
            win.closed = True
            log("prefill error: %s" % traceback.format_exc()[:400])
        finally:
            win.ready.set()

    threading.Thread(target=run, name="rh-prefill", daemon=True).start()
    return win


def close_prefill_windows(channel=None):
    """열린 자동 채우기 창을 닫습니다. (Playwright 객체는 브라우저 스레드에서만 만집니다)"""
    closed = []
    targets = [(cid, w) for cid, w in list(_prefill_windows.items())
               if not channel or cid == channel]
    for cid, w in targets:
        try:
            if _bm.alive() and not w.closed:
                _bm.call(_bm_close_page, cid, timeout=20)
            w.closed = True
            w.close_requested = True
            _prefill_windows.pop(cid, None)
            closed.append(cid)
        except Exception as e:
            log("close warn %s: %s" % (cid, str(e)[:80]))
    return closed


def _bm_open(bm, url, channel=None):
    """(워커 스레드) 로그인이 유지된 영구 프로필 창으로 URL을 엽니다."""
    ctx = _bm_context(bm)
    alive = []
    for p in list(bm.manual):
        try:
            if p.is_closed():
                continue                     # 닫힌 창의 페이지는 버립니다
            alive.append(p)
            if p.url == url:
                p.bring_to_front()
                bm.manual = alive
                return {"ok": True, "url": url, "mode": bm.mode, "reused": True,
                        "tabs": len(bm.manual), "channel": channel}
        except Exception:
            continue                         # 닫힌 컨텍스트의 페이지 참조는 무시
    bm.manual = alive
    page = _bm_new_page(bm, ctx)
    if channel:
        bm.pages[channel] = page
    bm.manual.append(page)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=40000)
    except Exception as e:
        log("open navigate warn: %s" % str(e)[:120])
    while len(bm.manual) > 8:
        old = bm.manual.pop(0)
        try:
            old.close()
        except Exception:
            pass
    return {"ok": True, "url": url, "mode": bm.mode, "reused": False,
            "tabs": len(bm.manual), "channel": channel}


def open_in_browser(url, channel=None):
    """공식페이지 / 채널 바로가기를 로그인이 유지된 PC 브라우저로 엽니다."""
    url = str(url or "").strip()
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ValueError("http(s) 주소가 필요합니다")
    return _bm.call(_bm_open, url, channel, timeout=70)


def close_manual_pages():
    if not _bm.alive():
        return 0
    return _bm.call(lambda bm: _bm_close_manual(bm), timeout=20)


def _bm_close_manual(bm):
    n = 0
    for p in list(bm.manual):
        try:
            p.close()
            n += 1
        except Exception:
            pass
    bm.manual = []
    return n


def clear_channel_login(channel):
    """세션 파일 + (브라우저가 떠 있으면) 프로필 쿠키까지 그 채널만 지웁니다."""
    removed = delete_session(channel)
    cleared = 0
    if _bm.alive() and _bm.ctx is not None:
        try:
            cleared = _bm.call(_bm_clear_channel_cookies, channel, timeout=20) or 0
        except Exception as e:
            log("cookie clear warn: %s" % str(e)[:100])
    return removed, cleared


def browser_status():
    """세션 값 없이 상태만. (쿠키 개수·저장시각·설치 여부)"""
    probe = playwright_probe()
    channels = []
    for cid, meta in SESSION_CHANNELS.items():
        c = CHANNEL_MAP.get(cid) or {}
        sm = session_meta(cid)
        sm.update({"name": c.get("name") or cid,
                   "login_url": meta.get("login_url"),
                   "list_urls": meta.get("list_urls") or []})
        channels.append(sm)
    jobs = []
    with _jobs_lock:
        for j in list(_login_jobs.values())[-10:]:
            jobs.append({k: j.get(k) for k in (
                "id", "kind", "channel", "state", "message", "mode", "cookies", "detected",
                "error", "started_at", "updated_at", "current_url")})
    windows = []
    for cid, w in _prefill_windows.items():
        windows.append({"channel": cid, "url": w.url, "open": not w.closed, "mode": w.mode,
                        "opened_at": w.opened_at,
                        "result_mode": (w.result or {}).get("mode") if w.result else None})
    return {
        "ok": True,
        "server_version": APP_VERSION,
        "server_time": iso_kst(datetime.now(KST)),
        "playwright": probe,
        "ready": bool(probe.get("ready")),
        "headless_forced": _pw_headless(),
        "session_dir": "data/sessions",
        "profile": _bm.status(),
        "auto_apply": {k: v for k, v in load_auto_settings().items() if k != "log"},
        "channels": channels,
        "jobs": jobs,
        "windows": windows,
        "update": {"engine": updater is not None, "versionFile": "version.json"},
    }


# ----------------------------------------------------------------------------
# 세션 기반 수집 (로그인 필요 채널)
# ----------------------------------------------------------------------------

def parse_revu_html(html):
    items = []
    seen = set()
    blocks = re.split(r'<div class="new-campaign-card-v2', html or "")[1:]
    for b in blocks[:MAX_ITEMS_PER_CHANNEL * 2]:
        m = re.search(r'href="(?:https://www\.revu\.net)?/campaign/(\d+)"', b)
        if not m:
            continue
        cid = m.group(1)
        if cid in seen:
            continue
        t = re.search(r'<p class="card-title[^"]*">(.*?)</p>', b, re.S)
        title = strip_tags(t.group(1)) if t else ""
        if not title:
            continue
        seen.add(cid)
        d = re.search(r'<p class="card-desc[^"]*">(.*?)</p>', b, re.S)
        img = re.search(r'<img[^>]+class="[^"]*thumb-img[^"]*"[^>]*src="([^"]+)"', b) or \
            re.search(r'<img[^>]+src="([^"]+)"[^>]*class="[^"]*thumb-img', b)
        ap = re.search(r'신청\s*([\d,]+)\s*<em[^>]*>\s*/\s*([\d,]+)', b)
        desc = strip_tags(d.group(1)) if d else ""
        icon_map = {"naver-color": "blog", "instagram-color": "insta", "reels-color": "reels",
                    "clip-color": "clip", "purchase-color": "review", "youtube-color": "video",
                    "tiktok-color": "video"}
        icon_codes = [icon_map.get(t) for t in re.findall(r'<media-icon[^>]*type="([a-z-]+)"', b)]
        media = [c for c in icon_codes if c]
        if not media:
            media, _ = normalize_media(strip_tags(b))
        items.append(make_item(
            id="revu:%s" % cid, channel="revu", channel_name="레뷰",
            title=title, offer=desc, cost_type="paid" if "review" in media else "free",
            pay_type=("구매평" if "review" in media else None),
            media=media,
            place_type=("방문형" if ("방문" in desc or "[전국]" in title) else ""),
            applicants=to_int(ap.group(1)) if ap else None,
            recruit=to_int(ap.group(2)) if ap else None,
            image=(img.group(1) if img else ""),
            url="https://www.revu.net/campaign/%s" % cid,
            source="https://www.revu.net/",
            extra={"session_scraped": True},
        ))
        if len(items) >= MAX_ITEMS_PER_CHANNEL:
            break
    return items


GEN_ANCHOR_RE = re.compile(r'<a\b[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S | re.I)
SKIP_TITLES = {"로그인", "회원가입", "더보기", "전체보기", "홈", "이벤트", "고객센터", "공지사항",
               "마이페이지", "앱 다운로드", "신청하기", "바로가기"}


def parse_generic_cards(html, channel_id, base_url, channel_name):
    """로그인 후 렌더된 목록에서 캠페인 카드를 최대한 보수적으로 뽑습니다."""
    items = []
    seen = set()
    host = _host_of(base_url)
    for m in GEN_ANCHOR_RE.finditer(html or ""):
        href, inner = m.group(1), m.group(2)
        if not re.search(r"\d{3,}", href):
            continue
        if not re.search(r"(campaign|trial|pr/|taste|detail|goods|product|event)", href, re.I):
            continue
        try:
            full = urllib.parse.urljoin(base_url, href)
        except Exception:
            continue
        if _host_of(full) != host or _looks_like_login(full):
            continue
        ident = re.search(r"(\d{3,})", urllib.parse.urlparse(full).path or "")
        if not ident:
            continue
        cid = ident.group(1)
        if cid in seen:
            continue
        tm = re.search(r'<img[^>]+alt="([^"]{4,})"', inner, re.I)
        if tm:
            title = strip_tags(tm.group(1))
        else:
            hm = re.search(r"<(h[1-4]|strong|p)[^>]*>(.*?)</\1>", inner, re.S)
            title = strip_tags(hm.group(2)) if hm else strip_tags(inner)
        title = norm_space(title)
        if len(title) < 4 or len(title) > 120 or title in SKIP_TITLES:
            continue
        block = html[max(0, m.start() - 400):m.end() + 400]
        img = re.search(r'<img[^>]+(?:src|data-src|lazy-src)="([^"]+)"', inner, re.I)
        dday = re.search(r"D-(\d+)", block) or re.search(r"(\d+)일\s*남", block)
        ap = re.search(r"신청\s*([\d,]+)\s*/\s*([\d,]+)", block)
        media, _media_label = normalize_media(title + " " + strip_tags(block))
        paid = ("review" in media) or bool(re.search(r"페이백", block))
        price = re.search(r"([\d,]{4,})\s*원", block)
        seen.add(cid)
        it = make_item(
            id="%s:%s" % (channel_id, cid), channel=channel_id, channel_name=channel_name,
            title=title, offer="", cost_type="paid" if paid else "free",
            pay_type=("구매평" if "review" in media else ("페이백" if paid else None)),
            media=media,
            dday=to_int(dday.group(1)) if dday else None,
            applicants=to_int(ap.group(1)) if ap else None,
            recruit=to_int(ap.group(2)) if ap else None,
            image=(urllib.parse.urljoin(base_url, img.group(1)) if img else ""),
            url=full, source=base_url,
            extra={"session_scraped": True},
        )
        if paid and price:
            it["price"] = to_int(price.group(1))
            it["cashback"] = None
            compute_paid(it)
        items.append(it)
        if len(items) >= MAX_ITEMS_PER_CHANNEL:
            break
    return items


def parse_session_html(html, channel_id, base_url):
    if channel_id == "revu":
        items = parse_revu_html(html)
        if items:
            return items
        # 1.3.2: 레뷰(revu.net)는 Angular SPA 라 카드 클래스가 바뀌면 0건이 됩니다.
        #        그때는 링크 기반 폴백으로 최소한의 목록이라도 건집니다(가짜 0건).
        c = CHANNEL_MAP.get(channel_id) or {}
        return parse_generic_cards(html, channel_id, base_url, c.get("name") or "레뷰")
    c = CHANNEL_MAP.get(channel_id) or {}
    return parse_generic_cards(html, channel_id, base_url, c.get("name") or channel_id)


# 1.3.2: 렌더 전용 브라우저 설정 — 영구 프로필과 분리된 **임시 헤드리스** 브라우저
RENDER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
RENDER_ARGS = ["--disable-dev-shm-usage", "--disable-gpu", "--hide-scrollbars", "--mute-audio"]
# V1.5: 여러 채널을 동시에 렌더할 때 Playwright 동기 API가 서로 엉키지 않도록 **한 번에 하나만** 렌더합니다.
_RENDER_LOCK = threading.Lock()
_RENDER_STATS = {"launched": 0, "closed": 0, "failures": 0, "last_mode": None}


def _launch_render_browser(p):
    """(1.3.2) 목록 렌더 전용 **임시** 헤드리스 브라우저를 엽니다.

    - `_launch_browser()`(영구 프로필 `data/pw-profile`)를 쓰지 않습니다.
      영구 프로필은 launch_persistent_context() 라 BrowserContext 를 돌려주므로
      browser.new_context() 가 없고(1.2~1.3.1 AttributeError), 사용자가 열어 둔
      창과 같은 프로필을 다투며 창이 깜빡였습니다.
    - 항상 headless=True 라 화면에 창이 뜨지 않습니다.
    - chromium 이 없으면 msedge → chrome 순으로 채널을 바꿔 한 번 더 시도합니다.
      Returns (browser, mode)
    """
    errors = []
    for channel in (None, "msedge", "chrome"):
        kw = {"headless": True, "args": list(RENDER_ARGS)}
        if channel:
            kw["channel"] = channel
        try:
            browser = p.chromium.launch(**kw)
            mode = "render-%s" % (channel or "chromium")
            _RENDER_STATS["launched"] += 1
            _RENDER_STATS["last_mode"] = mode
            return browser, mode
        except Exception as e:
            errors.append("%s=%s" % (channel or "chromium", str(e)[:80]))
    _RENDER_STATS["failures"] += 1
    raise RuntimeError("렌더용 헤드리스 브라우저를 열지 못했습니다 (%s)" % "; ".join(errors))


def _render_html(url, channel, timeout_ms=30000):
    """저장된 세션 쿠키로 로그인 필요 목록 페이지를 헤드리스로 렌더해 HTML 을 가져옵니다.

    1.3.2: 영구 프로필 대신 임시 헤드리스 브라우저 + 새 컨텍스트를 씁니다.
           (예전 코드는 BrowserContext 에 없는 new_context() 를 불러 AttributeError)
           컨텍스트·브라우저는 try/finally 로 반드시 닫습니다.
    1.5: 렌더는 한 번에 하나만(_RENDER_LOCK) — 채널 공지·마이페이지를 동시에 읽을 때
         Playwright 동기 API 가 엉키며 실패하던 문제를 막습니다.
    """
    with _RENDER_LOCK:
        return _render_html_locked(url, channel, timeout_ms)


def _render_html_locked(url, channel, timeout_ms=30000):
    from playwright.sync_api import sync_playwright
    state = load_session(channel)
    html, final, mode = "", url, "render"
    ctx = None
    browser = None
    with sync_playwright() as p:
        try:
            browser, mode = _launch_render_browser(p)
            ctx = browser.new_context(locale="ko-KR",
                                      viewport={"width": 1366, "height": 900},
                                      user_agent=RENDER_UA,
                                      storage_state=state or None)
            page = ctx.new_page()
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception as e:
                # domcontentloaded 를 못 기다려도 이미 그려진 내용이 있으면 계속 파싱
                log("render goto warn (%s): %s" % (_host_of(url), type(e).__name__))
            try:
                page.wait_for_load_state("networkidle", timeout=min(6000, timeout_ms))
            except Exception:
                pass
            page.wait_for_timeout(1500)
            html, final = page.content(), page.url
        finally:
            if ctx is not None:
                try:
                    ctx.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                    _RENDER_STATS["closed"] += 1
                except Exception:
                    pass
    if not (html or "").strip():
        raise ValueError("렌더 결과 HTML 이 비어 있습니다")
    return html, final, mode


def _render_capture_json(url, timeout_ms=30000, wait_ms=3500, need=("preuser",)):
    """(V1.4) 페이지를 임시 헤드리스 브라우저로 열고, 그리는 동안 받은 JSON 응답을 모읍니다.

    무신사처럼 Cloudflare 보안 확인 뒤에 목록 JSON 을 내려주는 사이트용입니다.
    일반 HTTP 로는 403 이 나지만, PC 브라우저로 열면 통과해 XHR JSON 이 잡힙니다.
    세션은 쓰지 않고(공개 목록), 끝나면 반드시 닫습니다.
    V1.5: 렌더는 한 번에 하나만(_RENDER_LOCK).
    Returns (json_bodies, html, final_url)
    """
    with _RENDER_LOCK:
        return _render_capture_json_locked(url, timeout_ms, wait_ms, need)


def _render_capture_json_locked(url, timeout_ms=30000, wait_ms=3500, need=("preuser",)):
    from playwright.sync_api import sync_playwright
    bodies, html, final, mode = [], "", url, "render"
    ctx = None
    browser = None
    with sync_playwright() as p:
        try:
            browser, mode = _launch_render_browser(p)
            ctx = browser.new_context(locale="ko-KR",
                                      viewport={"width": 1366, "height": 900},
                                      user_agent=RENDER_UA)
            page = ctx.new_page()

            def on_resp(r):
                try:
                    ct = ((r.headers or {}).get("content-type") or "").lower()
                    if "json" not in ct:
                        return
                    if need and not any(k in r.url for k in need):
                        return
                    bodies.append(r.text())
                except Exception:
                    pass

            page.on("response", on_resp)
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            except Exception as e:
                log("capture goto warn (%s): %s" % (_host_of(url), type(e).__name__))
            try:
                page.wait_for_load_state("networkidle", timeout=min(6000, timeout_ms))
            except Exception:
                pass
            page.wait_for_timeout(wait_ms)
            # 보안 확인(Cloudflare) 화면이면 한 번만 잠깐 더 기다리고, 계속 막히면 빨리 포기합니다.
            # (매번 20초씩 기다리면 [실시간 조회] 전체가 느려짐)
            html = page.content()
            if ("보안 확인" in html) or ("Just a moment" in html):
                page.wait_for_timeout(3500)
                html = page.content()
            html, final = page.content(), page.url
        finally:
            if ctx is not None:
                try:
                    ctx.close()
                except Exception:
                    pass
            if browser is not None:
                try:
                    browser.close()
                    _RENDER_STATS["closed"] += 1
                except Exception:
                    pass
    return bodies, html, final


def collect_login_channel(channel_id):
    """저장된 세션으로 로그인 필요 채널을 읽습니다. 실패는 사유만, 가짜 데이터 0건."""
    meta = SESSION_CHANNELS.get(channel_id) or {}
    attempts = []
    items = []
    for u in meta.get("list_urls") or []:
        try:
            cookie = cookie_header(channel_id, u)
            headers = {"Cookie": cookie} if cookie else {}
            _, html, final = http_get(u, extra_headers=headers)
            if _looks_like_login(final):
                attempts.append((u, "로그인 페이지로 이동"))
                continue
            if _looks_like_login_html(html):
                attempts.append((u, "로그인 화면"))
                continue
            items = parse_session_html(html, channel_id, final)
            attempts.append((u, "%d건" % len(items)))
            if items:
                break
        except urllib.error.HTTPError as e:
            attempts.append((u, "HTTP %s" % e.code))
        except Exception as e:
            attempts.append((u, type(e).__name__))
    if not items and meta.get("render"):
        probe = playwright_probe()
        if probe.get("ready"):
            for u in meta.get("list_urls") or []:
                try:
                    html, final, _ = _render_html(u, channel_id)
                    if _looks_like_login(final):
                        attempts.append((u + " (렌더)", "로그인 페이지"))
                        continue
                    items = parse_session_html(html, channel_id, final)
                    attempts.append((u + " (렌더)", "%d건" % len(items)))
                    if items:
                        break
                except Exception as e:
                    detail = "%s: %s" % (type(e).__name__, str(e))
                    attempts.append((u + " (렌더)", detail[:120].replace("\n", " ")))
        else:
            attempts.append(("Playwright 렌더", "미설치"))
    return items, attempts


# ----------------------------------------------------------------------------
# 상태 저장 (PC/모바일 동기화)
# ----------------------------------------------------------------------------

# ----------------------------------------------------------------------------
# 📋 내 신청 현황 (V1.3) — 저장된 로그인 세션(data/sessions·pw-profile)으로 마이페이지를 읽습니다.
#   세션이 없거나 읽지 못하면 0건 + 사유만 돌려줍니다(가짜 데이터 금지).
#   읽는 값: 신청됨 / 선정·당첨 / 리뷰 마감일 (+ 확인된 캠페인 제목·URL)
# ----------------------------------------------------------------------------
# V1.5: 웹 지원 10곳 — 마이페이지·신청내역 주소를 2026-12-10 실제 접속으로 확인해 정비했습니다.
#   확인한 것: revu /mypage/dashboard · chvu /my · stylec /mypage/trial · reviewnote /users/mypage→/users/my_campaign
#   나머지는 로그인 후에만 열리는 주소(세션 없으면 로그인 페이지로 이동 → 사유만 표시).
#   render=True 는 SPA(화면을 JS로 그리는 곳)라 저장된 세션으로 **임시 헤드리스 브라우저**로 한 번 더 읽는다는 뜻입니다.
MY_STATUS_SOURCES = {
    "revu": {"name": "레뷰", "urls": [], "render": False, "api_only": True,
             # V1.6: 레뷰 내 신청 현황은 HTML 파싱 없이 '내 캠페인' API(revu_my_api)로만 읽습니다.
             "api": "https://api.weble.net/users/{id}/campaigns/{request|accepted|posted|complete|unselected}"},
    "reviewnote": {"name": "리뷰노트", "urls": [
        "https://www.reviewnote.co.kr/users/my_campaign",
        "https://www.reviewnote.co.kr/users/mypage"], "render": True},
    "chvu": {"name": "체험뷰", "urls": [
        "https://chvu.co.kr/my",
        "https://chvu.co.kr/my/campaign"], "render": True},
    "reviewplace": {"name": "리뷰플레이스", "urls": [
        "https://reviewplace.co.kr/my/",
        "https://reviewplace.co.kr/mypage"], "render": True},
    "dinnerqueen": {"name": "디너의여왕", "urls": [
        "https://dinnerqueen.net/mypage",
        "https://dinnerqueen.net/mypage/apply"], "render": True},
    "ccup": {"name": "캐치업", "urls": [
        "https://www.ccup.kr/mypage",
        "https://www.ccup.kr/my"], "render": True},
    "stylec": {"name": "스타일씨", "urls": [
        "https://www.stylec.co.kr/mypage/trial",
        "https://www.stylec.co.kr/mypage/inbox"], "render": True},
    "supermembers": {"name": "슈퍼멤버스", "urls": [
        "https://www.supermembers.co.kr/mypage",
        "https://www.supermembers.co.kr/blogger"], "render": True},
    "solishop": {"name": "솔리샵", "urls": [
        "https://www.solishop.kr/mypage",
        "https://www.solishop.kr/my"], "render": True},
    "musinsa": {"name": "무신사 체험단", "urls": [
        "https://www.musinsa.com/mypage",
        "https://www.musinsa.com/preuser/main"], "render": True},
}

# 앞에서부터 먼저 맞는 상태를 씁니다 (미선정↔선정, 리뷰완료↔승인 같은 함정 처리)
MY_STATUS_RULES = [
    ("리뷰완료", ["리뷰완료", "리뷰 완료", "작성완료", "제출완료", "리뷰승인", "승인완료",
                "review_done", "reviewed", "completed", "review_approved"]),
    ("리뷰작성", ["리뷰작성", "리뷰 작성", "작성중", "리뷰기간", "미션진행", "진행중", "리뷰대기", "리뷰 대기",
                "review_writing", "writing", "in_progress", "reviewing"]),
    ("탈락", ["탈락", "미선정", "미 선정", "낙첨", "거절", "취소됨",
             "not_selected", "notselected", "unselected", "rejected", "failed", "dropped", "denied"]),
    ("선정대기", ["선정대기", "심사중", "검토중", "발표대기", "당첨대기", "선정 대기",
                "pending", "under_review", "waiting"]),
    ("선정", ["선정", "당첨", "축하", "선택되었", "승인",
             "selected", "winner", "chosen", "approved", "accepted"]),
    ("신청완료", ["신청완료", "신청 완료", "응모완료", "신청됨", "접수완료", "지원완료",
                "applied", "application_complete", "joined", "entered"]),
]

# 테스트·미러용: RH_MY_STATUS_BASE 를 주면 모든 채널 마이페이지를 그 주소에서 읽습니다.
_MY_BASE = (os.environ.get("RH_MY_STATUS_BASE") or "").rstrip("/")
if _MY_BASE:
    for _cid, _src in MY_STATUS_SOURCES.items():
        _src["urls"] = ["%s/%s/mypage" % (_MY_BASE, _cid)]

MY_TITLE_KEYS = ("title", "campaignTitle", "campaign_title", "campaignName", "campaign_name",
                 "goodsName", "goods_name", "name")
MY_STATUS_KEYS = ("status", "state", "applyStatus", "apply_status", "myStatus", "my_status",
                  "result", "progress", "step", "joinStatus")
MY_DATE_KEYS = ("dueAt", "due_at", "reviewEndAt", "review_end_at", "deadline", "endAt",
                "end_at", "closeAt", "close_at", "finishAt")
MY_URL_KEYS = ("url", "link", "campaignUrl", "campaign_url", "detailUrl", "detail_url")
MY_ID_KEYS = ("id", "campaignId", "campaign_id", "seq", "idx")


def _html_text(html):
    try:
        import html as _html
        txt = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html or "")
        txt = re.sub(r"(?s)<[^>]+>", " ", txt)
        txt = _html.unescape(txt)
        return re.sub(r"[ \t\r\f\v]+", " ", txt)
    except Exception:
        return html or ""


def _status_from(text):
    t = re.sub(r"\s+", "", str(text or "")).lower()
    if not t:
        return None
    for status, words in MY_STATUS_RULES:
        for w in words:
            if re.sub(r"\s+", "", w).lower() in t:
                return status
    return None


def _due_from(win):
    if not win:
        return None
    for y, mo, d in re.findall(r"(20\d{2})[.\-/]?(\d{1,2})[.\-/]?(\d{1,2})", win):
        try:
            yi, mi, di = int(y), int(mo), int(d)
            if 1 <= mi <= 12 and 1 <= di <= 31:
                return "%04d-%02d-%02d" % (yi, mi, di)
        except Exception:
            continue
    for mo, d in re.findall(r"(\d{1,2})[./월](\d{1,2})", win):
        try:
            mi, di = int(mo), int(d)
            if 1 <= mi <= 12 and 1 <= di <= 31:
                return "%02d-%02d" % (mi, di)
        except Exception:
            continue
    return None


def _walk_json(node, out, depth=0):
    if depth > 7 or len(out) >= 200:
        return
    if isinstance(node, dict):
        title = None
        for k in MY_TITLE_KEYS:
            v = node.get(k)
            if isinstance(v, str) and len(v.strip()) >= 4:
                title = v.strip()
                break
        status_raw = None
        for k in MY_STATUS_KEYS:
            if node.get(k) is not None:
                status_raw = node.get(k)
                break
        if title and status_raw is not None:
            rec = {"title": title, "status": _status_from(status_raw), "raw_status": str(status_raw)[:40]}
            for k in MY_DATE_KEYS:
                if isinstance(node.get(k), str) and node.get(k):
                    rec["due_at"] = node[k][:10]
                    break
            for k in MY_URL_KEYS:
                if isinstance(node.get(k), str) and node[k].startswith("http"):
                    rec["url"] = node[k]
                    break
            for k in MY_ID_KEYS:
                if isinstance(node.get(k), (str, int)) and str(node.get(k)):
                    rec["ext_id"] = str(node.get(k))
                    break
            if rec.get("status"):
                out.append(rec)
        for v in node.values():
            _walk_json(v, out, depth + 1)
    elif isinstance(node, list):
        for v in node[:200]:
            _walk_json(v, out, depth + 1)


def parse_my_json(body, channel_id):
    try:
        data = json.loads(body)
    except Exception:
        return []
    out = []
    _walk_json(data, out)
    for r in out:
        r["channel"] = channel_id
        r["channel_name"] = (MY_STATUS_SOURCES.get(channel_id) or {}).get("name") or channel_id
    return out


# ----------------------------------------------------------------------------
# V1.5: 마이페이지 **독립 파싱** — 리뷰헌터가 모르는 캠페인(직접 따로 신청한 것·이미 마감된 과거 내역)까지
#   페이지의 카드·목록·표에서 제목·상태·날짜·상세 링크를 바로 읽어냅니다.
#   (기존에는 클라이언트가 이미 아는 제목과 일치하는 것만 찾아서, 밖에서 신청한 내역은 못 봤습니다.)
# ----------------------------------------------------------------------------
_MY_ANCHOR_RE = re.compile(r"(?is)<a\b([^>]*)>(.*?)</a>")
_MY_HREF_RE = re.compile(r"href\s*=\s*[\"']([^\"']+)[\"']", re.I)
_MY_DETAIL_HINT = re.compile(
    r"(campaign|/pr/|/taste|/notice|/trial|/apply|/bd/\?|/goods|/event|/applies|/my_campaign|/preuser|/review)",
    re.I)
_MY_STOP_TITLES = {
    "공지사항", "공지", "이벤트", "로그인", "로그아웃", "회원가입", "마이페이지", "마이", "체험단",
    "캠페인", "전체보기", "더보기", "이용안내", "고객센터", "자주묻는질문", "신청내역", "나의캠페인",
    "내캠페인", "홈", "커뮤니티", "검색", "알림", "설정", "신청하기", "신청", "상세보기", "상세",
    "목록", "이전", "다음", "닫기", "확인", "리뷰작성", "리뷰", "보기", "전체", "필터", "정렬",
    "내정보", "정보수정", "포인트", "쿠폰", "찜", "관심캠페인", "당첨자발표", "당첨자", "발표",
    "이용약관", "개인정보처리방침", "운영정책", "고객문의", "문의하기", "앱다운로드", "공지/이벤트",
}


def _tkey(s):
    return re.sub(r"\s+", "", str(s or "")).lower()


# V1.5.1: 마이페이지 화면에는 '내 신청' 카드 말고도 추천·인기·마감임박·모집중 캠페인 카드가
#   같은 페이지에 함께 그려집니다. 그 카드들의 표지(신청 211 / 6명, 마감 임박, 예약없음,
#   선정 기준, 당첨 확률 ...)와 조건 배지(콘텐츠 2개이상)를 제목·상태로 읽지 않도록 걸러냅니다.
_MY_RECRUIT_RE = re.compile(
    r"(신청\s*\d+\s*/\s*\d+\s*명|마감\s*임박|예약\s*없음|선정\s*기준|선정\s*인원|선정\s*시(?!\s*[간])|"
    r"당첨\s*확률|모집\s*중|모집\s*마감|리뷰어\s*모집|체험단\s*모집)")
_MY_CONDITION_RE = re.compile(
    r"^(콘텐츠|신청|리뷰|사진|영상|릴스|클립|이미지|글자|글|포스팅|체험)\s*\d+\s*(개|장|자|건|편|명)?\s*"
    r"(이상|미만|이하|이내)?$")
# V1.6: 제목이 아니라 화면의 '보상·조건' 문구만 덜렁 남은 조각(레뷰 오인식의 원인).
#   예) "5만원 이용권", "3만6천원 이용권", "숙박+다이닝박스", "마감 임박", "신청 211 / 6명"
_MY_REWARD_RE = re.compile(
    r"^(?:\d[\d,]*\s*(?:만|천)?\s*(?:\d[\d,]*\s*(?:만|천)?\s*)?원\s*(?:이용권|상품권|쿠폰)|"
    r"숙박\s*\+\s*다이닝\s*박스|마감\s*임박|예약\s*없음|선정\s*기준|"
    r"신청\s*\d+\s*/\s*\d+\s*명|콘텐츠\s*\d+\s*개\s*이상)$")


def _my_noise_title(t):
    """제목이 아니라 모집 공고 카드의 표지·조건 배지인지. (오인식 차단)"""
    tt = re.sub(r"\s+", " ", str(t or "")).strip()
    if not tt:
        return True
    if _MY_CONDITION_RE.match(tt):
        return True
    if _MY_REWARD_RE.match(tt):
        return True
    if _MY_RECRUIT_RE.search(tt):
        return True
    return False


def _looks_recruit(txt):
    """블록 어딘가가 '모집·추천 캠페인 카드'임을 알려주는 표지가 있는지."""
    return bool(_MY_RECRUIT_RE.search(str(txt or "")))


_MY_STOP_KEYS = None


def _title_ok(t):
    global _MY_STOP_KEYS
    if _MY_STOP_KEYS is None:
        _MY_STOP_KEYS = {_tkey(x) for x in _MY_STOP_TITLES}
    t = re.sub(r"\s+", " ", str(t or "")).strip()
    if len(t) < 5 or len(t) > 140:
        return False
    if _tkey(t) in _MY_STOP_KEYS:
        return False
    if _my_noise_title(t):                                            # 모집 공고 표지·조건 배지
        return False
    if re.fullmatch(r"[\d.,\-~/:%\s원명건개회차]+(\+|이상|미만)?", t):     # 숫자·날짜만으로 된 줄
        return False
    if re.match(r"^(마감|마감일|신청일|신청기간|등록일|작성일|발표일|모집기간|리뷰기간|조회|D-\d|D\s*-\s*\d)", t):
        return False
    if re.search(r"20\d{2}\s*[.\-/년]", t) and len(re.sub(r"[\d\s.\-/년월일:%~+()]", "", t)) < 3:
        return False                                                      # 날짜가 거의 전부인 줄
    if len(re.sub(r"[^가-힣A-Za-z]", "", t)) < 2:                       # 글자가 거의 없음
        return False
    return True


def _href_ok(href):
    h = str(href or "").strip()
    if not h or h.startswith(("#", "javascript:", "tel:", "mailto:", "data:")):
        return False
    return len(h) > 2 and h not in ("/", "./", "../")


def _abs_url(href, base_url):
    h = str(href or "").strip()
    if not h:
        return ""
    try:
        return urllib.parse.urljoin(base_url or "", h)
    except Exception:
        return h


def _status_scan(txt):
    """긴 문장에서 상태를 찾을 때는 '신청완료·선정·탈락' 같은 신청 관련 낱말을 우선합니다."""
    return _status_from(txt)


def _status_pos(txt):
    """상태 낱말이 **가장 먼저 나오는 위치**와 그 상태를 돌려줍니다.

    카드 하나가 긴 글이라도 제목 바로 뒤에 붙은 상태를 먼저 읽기 위해 필요합니다.
    (앞 카드의 상태를 잘못 읽어 모든 카드가 같은 상태가 되던 문제 해결)
    """
    plain = re.sub(r"\s+", "", str(txt or "")).lower()
    if not plain:
        return None, -1
    best = (None, -1)
    for status, words in MY_STATUS_RULES:
        for w in words:
            ww = re.sub(r"\s+", "", w).lower()
            idx = plain.find(ww) if ww else -1
            if idx >= 0 and (best[1] < 0 or idx < best[1]):
                best = (status, idx)
    return best


def _html_lines(html):
    """태그를 줄바꿈으로 바꾼 텍스트 줄 목록 — 카드에 링크가 없어도 제목/상태를 찾기 위해."""
    import html as _htmlmod
    s = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html or "")
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</(p|div|li|tr|td|th|h[1-6]|span|a|strong|b|em|button|label|dt|dd)>\s*", "\n", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = _htmlmod.unescape(s)
    lines = [re.sub(r"\s+", " ", l).strip() for l in s.split("\n")]
    return [l for l in lines if l]


# ----------------------------------------------------------------------------
# V1.5.1: 마이페이지 '내 캠페인' 카드 전용 파서
#   레뷰(/mypage/dashboard·/mypage/campaigns)는 Angular SPA로, 내 신청 카드는
#     <div class="new-mypage-campaign-list"> … <strong class="blog mypage">상태라벨</strong>
#     <p class="campaign-title">캠페인 제목</p>
#   모양이고, 같은 페이지의 추천·인기·마감임박·모집중 카드도 <p class="campaign-title">를 씁니다.
#   구분점은 **class 에 mypage 가 들어간 상태 라벨(strong)** 입니다. 추천 카드에는 없습니다.
#   따라서 라벨이 붙은 카드만 '내 신청'으로 읽고, 라벨이 없으면 아예 읽지 않습니다.
# ----------------------------------------------------------------------------
_MY_CARD_TITLE_RE = re.compile(r'(?is)<p[^>]*class="[^"]*\bcampaign-title\b[^"]*"[^>]*>(.*?)</p>')
_MY_CARD_LABEL_RE = re.compile(r'(?is)<strong[^>]*class="([^"]*)"[^>]*>(.*?)</strong>')
_MY_LABEL_MAP = (
    ("참여중지", "탈락"), ("캠페인 중지", "탈락"), ("선정 취소", "탈락"), ("선정취소", "탈락"),
    ("미선정", "탈락"),
    ("콘텐츠 등록", "리뷰작성"), ("등록중", "리뷰작성"),
    ("종료", "리뷰완료"),
    ("마감일", "선정"),
    ("선정중", "선정대기"), ("선정 중", "선정대기"), ("발표", "선정대기"),
    ("신청중", "신청완료"), ("신청 중", "신청완료"),
)


def _my_label_status(txt):
    """카드 안 상태 라벨(선정중·마감일 3일전·콘텐츠 등록중·종료 …) → 앱 상태."""
    t = re.sub(r"\s+", " ", str(txt or "")).strip()
    if not t:
        return None
    for word, st in _MY_LABEL_MAP:
        if word in t:
            return st
    return None


def _my_campaign_cards(html, channel_id, base_url):
    """마이페이지의 '내 캠페인' 카드(상태 라벨이 붙은 카드)만 읽습니다.

    추천·모집 카드에 똑같은 campaign-title 이 있어도 라벨이 없으면 건너뜀 → 오인식 0건.
    """
    name = (MY_STATUS_SOURCES.get(channel_id) or {}).get("name") or channel_id
    html = html or ""
    marks = list(_MY_CARD_TITLE_RE.finditer(html))
    if not marks:
        return []
    out = []
    seen = set()
    for i, m in enumerate(marks):
        prev_end = marks[i - 1].end() if i > 0 else max(0, m.start() - 1600)
        next_start = marks[i + 1].start() if i + 1 < len(marks) else min(len(html), m.end() + 600)
        seg = html[prev_end:next_start]
        rel = m.start() - prev_end
        label, best_pos = None, -1
        for lm in _MY_CARD_LABEL_RE.finditer(seg):
            cls = lm.group(1) or ""
            if not re.search(r"(?:^|\s|-)(?:new-)?mypage(?:\s|$|-)", cls):
                continue
            st = _my_label_status(_html_text(lm.group(2)))
            if not st:
                continue
            # 카드 안에서 제목 바로 위(이전)에 붙은 라벨이 이 카드의 상태입니다.
            # (다음 카드의 라벨이 같은 구간 뒤쪽에 섮여 들어오므로 제목 앞쪽 라벨만 봅니다)
            if lm.start() < rel and lm.start() > best_pos:
                label, best_pos = st, lm.start()
        if not label:
            continue                            # 라벨 없는 카드 = 추천/모집 카드 → 버립니다
        title = re.sub(r"\s+", " ", _html_text(m.group(1))).strip()
        if not _title_ok(title) or _my_noise_title(title):
            continue
        href = ""
        for am in _MY_ANCHOR_RE.finditer(seg):
            hm = _MY_HREF_RE.search(am.group(1))
            if hm and "/campaign/" in hm.group(1):
                href = hm.group(1)
                break
        key = _tkey(title)
        if key in seen:
            continue
        seen.add(key)
        ext = ""
        idm = re.search(r"/campaign/(\d{2,})", href or "")
        if idm:
            ext = "%s:%s" % (channel_id, idm.group(1))
        out.append({
            "title": title, "status": label,
            "due_at": None if label == "탈락" else _due_from(seg),
            "channel": channel_id, "channel_name": name,
            "url": _abs_url(href, base_url) if href else "", "key": ext,
            "source": "mypage", "found_by": "card",
        })
    return out


def _block_items(html, channel_id, base_url):
    """페이지 구조(카드/표/목록)에서 리뷰헌터가 모르는 신청 내역까지 직접 읽어냅니다."""
    name = (MY_STATUS_SOURCES.get(channel_id) or {}).get("name") or channel_id
    html = html or ""
    found = {}

    def push(title, status, due, url, how, ext=""):
        title = re.sub(r"\s+", " ", str(title or "")).strip()
        if not _title_ok(title) or not status or _my_noise_title(title):
            return
        if status == "탈락":
            due = None          # 탈락한 캠페인은 마감일을 기록하지 않습니다
        key = _tkey(title)
        rec = {
            "title": title, "status": status, "due_at": due or None,
            "channel": channel_id, "channel_name": name,
            "url": url or "", "key": ext or "",
            "source": "mypage", "found_by": how,
        }
        prev = found.get(key)
        if prev:
            # 같은 캠페인이 여러 블록에 나오면 더 구체적인 쪽(링크·마감일 있는 쪽)을 남깁니다.
            if not prev.get("url") and rec.get("url"):
                prev["url"] = rec["url"]
            if not prev.get("due_at") and rec.get("due_at"):
                prev["due_at"] = rec["due_at"]
            return
        found[key] = rec

    # 1) 링크(카드) 기준 — 상세 링크의 글자가 제목인 경우가 가장 흔합니다.
    anchors = []
    for m in _MY_ANCHOR_RE.finditer(html):
        attrs, inner = m.group(1), m.group(2)
        hm = _MY_HREF_RE.search(attrs)
        href = hm.group(1).strip() if hm else ""
        txt = re.sub(r"\s+", " ", _html_text(inner)).strip()
        anchors.append((m.start(), m.end(), href, txt))
    for i, (s, e, href, txt) in enumerate(anchors):
        if not (_href_ok(href) and _title_ok(txt)):
            continue
        prev_end = anchors[i - 1][1] if i > 0 else 0
        after = _html_text(html[e: min(len(html), e + 800)])
        before = _html_text(html[max(prev_end, s - 160): s])
        if _looks_recruit(txt) or _looks_recruit(before) or _looks_recruit(after[:400]):
            continue                      # 모집·추천 카드(신청 211/6명·마감 임박·예약없음 …) → 내 신청 아님
        status, pos = _status_pos(after)
        local = after
        if not status:
            status, pos = _status_pos(before)
            local = before
        if not status:
            continue
        if not (_MY_DETAIL_HINT.search(href) or _due_from(after) or len(txt) >= 10):
            continue
        # 상태 낱말 주변(±160자)에서만 마감일을 찾습니다 — 앞 카드 날짜를 잘못 가져오지 않도록
        near = local[max(0, pos - 60): pos + 160] if pos >= 0 else local
        due = _due_from(near) or (_due_from(after) if status != "탈락" else None)
        ext = ""
        idm = re.search(r"(?:id|seq|idx|no)=(\d{2,})", href)
        if idm:
            ext = "%s:%s" % (channel_id, idm.group(1))
        push(txt, status, due, _abs_url(href, base_url), "anchor", ext)

    # 2) 표 행(<tr>) 기준 — 마이페이지 신청내역 표
    for tr in re.findall(r"(?is)<tr[^>]*>(.*?)</tr>", html):
        cells = [re.sub(r"\s+", " ", _html_text(c)).strip()
                 for c in re.findall(r"(?is)<t[dh][^>]*>(.*?)</t[dh]>", tr)]
        if len(cells) < 2:
            continue
        joined = " ".join(cells)
        if _looks_recruit(joined):
            continue
        status = _status_scan(joined)
        if not status:
            continue
        cand = [c for c in cells if _title_ok(c)]
        if not cand:
            continue
        title = max(cand, key=len)
        hm = _MY_HREF_RE.search(tr)
        push(title, status, _due_from(joined), _abs_url(hm.group(1), base_url) if hm else "", "row")

    # 3) 목록 항목(<li>) 기준 — 카드가 링크로 감싸여 있지 않은 사이트
    for li in re.findall(r"(?is)<li[^>]*>(.*?)</li>", html):
        txt = re.sub(r"\s+", " ", _html_text(li)).strip()
        if not txt:
            continue
        if _looks_recruit(txt):
            continue
        status = _status_scan(txt)
        if not status:
            continue
        hm = _MY_HREF_RE.search(li)
        sub = re.findall(r"(?is)<(?:span|div|p|strong|b)[^>]*>(.*?)</(?:span|div|p|strong|b)>", li)
        cand = [re.sub(r"\s+", " ", _html_text(c)).strip() for c in sub]
        cand = [c for c in cand if _title_ok(c)]
        if not cand:
            head = re.split(r"\b(?:신청완료|신청|선정|당첨|탈락|미선정|리뷰완료|리뷰작성|선정대기)\b", txt)[0]
            head = re.sub(r"\s+", " ", head).strip()
            cand = [head] if _title_ok(head) else []
        if not cand:
            continue
        push(max(cand, key=len), status, _due_from(txt), _abs_url(hm.group(1), base_url) if hm else "", "list")

    # 4) 줄 단위 기준 — 링크가 없는 카드(제목과 상태가 따로 놓인 경우)도 읽습니다.
    #    같은 제목의 링크가 페이지 어딘가에 있으면 그 주소를 붙여 줍니다.
    anchor_map = {}
    for _s, _e, href, txt in anchors:
        if _href_ok(href) and _title_ok(txt):
            anchor_map.setdefault(_tkey(txt), _abs_url(href, base_url))
    lines = _html_lines(html)
    for i, line in enumerate(lines):
        status, pos = _status_pos(line)
        if not status or len(line) > 160 or _looks_recruit(line):
            continue
        head = re.sub(r"\s+", " ", line[:pos] if pos > 0 else "").strip(" -·|>")
        title = head if _title_ok(head) else ""
        if not title:
            for j in range(i - 1, max(-1, i - 4), -1):
                if _title_ok(lines[j]):
                    title = lines[j]
                    break
        if not title:
            continue
        due = _due_from(line) or _due_from(" ".join(lines[i: i + 3]))
        push(title, status, due, anchor_map.get(_tkey(title), ""), "text")

    return list(found.values())


def _known_title_items(html, channel_id, titles):
    """이미 아는 캠페인 제목은 제목과 다음 제목 사이 구간에서 상태를 읽습니다(기존 V1.3 방식)."""
    text = _html_text(html)
    plain = re.sub(r"\s+", "", text).lower()
    found = []
    for t in titles or []:
        title = str((t or {}).get("title") or "").strip()
        key = re.sub(r"\s+", "", title).lower()
        if len(key) < 5:
            continue
        idx = plain.find(key)
        if idx >= 0:
            found.append((idx, t, key))
    found.sort(key=lambda x: x[0])
    out = []
    prev_end = 0
    for i, (idx, t, key) in enumerate(found):
        nxt = found[i + 1][0] if i + 1 < len(found) else len(plain)
        after = plain[idx + len(key): min(nxt, idx + len(key) + 160)]
        before = plain[max(prev_end, idx - 30): idx]
        prev_end = idx + len(key)
        status, pos = _status_pos(after)
        local = after
        if not status:
            status, pos = _status_pos(before)
            local = before
        if not status:
            continue
        near = local[max(0, pos - 40): pos + 140] if pos >= 0 else local
        due = _due_from(near) or (None if status == "탈락" else _due_from(before))
        out.append({
            "title": str((t or {}).get("title") or "").strip(),
            "status": status,
            "due_at": due,
            "channel": channel_id,
            "channel_name": (MY_STATUS_SOURCES.get(channel_id) or {}).get("name") or channel_id,
            "url": (t or {}).get("url") or "",
            "key": (t or {}).get("id") or "",
            "source": "matched",
        })
    return out


def parse_my_html(html, channel_id, titles, base_url=""):
    """마이페이지 HTML에서 신청 내역을 읽습니다.

    V1.6: 레뷰(revu)는 HTML 파싱을 **완전히** 쓰지 않습니다(아래에서 바로 [] 반환).
      레뷰는 Angular SPA라 마이페이지에도 추천·모집 카드가 같이 그려지고, 상태 라벨/단어를
      보고 읽는 파서는 "5만원 이용권"·"숙박+다이닝박스" 같은 보상 문구를 선정으로 오인식했습니다.
      레뷰 내 신청은 인증된 '내 캠페인' API(revu_my_api)가 실제 캠페인 객체를 돌려줄 때만 기록합니다.
    0) V1.5.1: 상태 라벨이 붙은 '내 캠페인' 카드만 정확히 (다른 SPA 마이페이지)
    1) 리뷰헌터가 아는 제목과 일치하는 구간(정확한 URL·키를 확보)
    2) 페이지의 카드·표·목록을 **독립적으로** 읽어 모르는 캠페인까지 수집 (V1.5)
    카드 컨테이너가 있는 페이지에서는 0)+1)만 쓰고, 추천·모집 영역은 읽지 않습니다.
    """
    if channel_id == "revu":
        return []
    base = base_url or ""
    by = {}
    cards = _my_campaign_cards(html, channel_id, base)
    if cards:
        for r in cards:
            by[_tkey(r["title"])] = r
        for r in _known_title_items(html, channel_id, titles):
            k = _tkey(r["title"])
            cur = by.get(k)
            if not cur:
                if _my_noise_title(r.get("title")):
                    continue
                by[k] = r
                continue
            for fld in ("status", "due_at", "url", "key"):
                if r.get(fld):
                    cur[fld] = r[fld]
            cur["source"] = "matched"
        return list(by.values())
    for r in _block_items(html, channel_id, base):
        by[_tkey(r["title"])] = r
    for r in _known_title_items(html, channel_id, titles):
        k = _tkey(r["title"])
        cur = by.get(k)
        if not cur:
            by[k] = r
            continue
        for fld in ("status", "due_at", "url", "key"):
            if r.get(fld):
                cur[fld] = r[fld]
        cur["source"] = "matched"
    return list(by.values())


# ----------------------------------------------------------------------------
# V1.5.1: 레뷰 '내 캠페인' 실제 API 수집
#   레뷰 웹앱(www.revu.net)이 마이페이지 목록을 그릴 때 실제로 호출하는 API를 그대로 씁니다.
#     GET https://api.weble.net/users/{내 id}/campaigns/{request|accepted|posted|complete}
#     (신청중 / 선정 / 등록 / 종료 탭 = 앱의 목록과 같음)
#   저장된 로그인 세션의 localStorage `ls.$me`(me.id·me.token)에서 Bearer 토큰을 꺼내 쏩니다.
#   토큰이 없거나 만료(401)면 조용히 HTML 카드 파서로 넘어갑니다 → 기능이 멈추지 않음.
# ----------------------------------------------------------------------------
REVU_API_HOST = "https://api.weble.net"
REVU_MY_TYPES = ("request", "accepted", "posted", "complete", "unselected")
REVU_MY_RANK = {"request": 1, "unselected": 2, "accepted": 3, "posted": 4, "complete": 5}


def _revu_auth(state):
    """세션(storage_state)에서 레뷰 로그인 토큰과 내 회원 id."""
    token, uid = "", ""
    for org in (state or {}).get("origins") or []:
        if "revu.net" not in str((org or {}).get("origin") or ""):
            continue
        for kv in org.get("localStorage") or []:
            name = str((kv or {}).get("name") or "")
            if not name.endswith("$me"):
                continue
            try:
                val = json.loads((kv or {}).get("value") or "{}")
            except Exception:
                continue
            data = val.get("data") if isinstance(val, dict) else None
            if isinstance(data, dict):
                token = token or str(data.get("token") or "")
                uid = uid or str(data.get("id") or "")
    if not uid:
        for c in (state or {}).get("cookies") or []:
            c = c or {}
            if str(c.get("name") or "").upper() == "USER_ID" and "revu.net" in str(c.get("domain") or ""):
                uid = str(c.get("value") or "")
    return token.strip(), uid.strip()


def _revu_status_of(mytype, st_raw):
    st = str(st_raw or "").upper()
    if mytype == "unselected":
        return "탈락"
    if st in ("FAILED", "STOP", "STOPPED", "CANCELED", "CANCELLED", "DENIED", "NO_MATCH"):
        return "탈락"
    if mytype == "request":
        if st in ("REQUEST_OVER", "ENTRY", "ENTRY_WAIT", "CLIENT_PICK", "PENDING", "WAIT"):
            return "선정대기"
        return "신청완료"
    if mytype == "accepted":
        if st.startswith("COMPLETE") or st.startswith("EVERYONE_COMPLETE"):
            return "리뷰완료"
        if st.startswith("DRAFT") or st.startswith("POSTING") or st.startswith("EVERYONE_POSTING"):
            return "리뷰작성"
        return "선정"
    if mytype == "posted":
        if st.startswith("COMPLETE") or st.startswith("EVERYONE_COMPLETE"):
            return "리뷰완료"
        return "리뷰작성"
    return "리뷰완료"


def _revu_my_record(mytype, c, channel_id="revu"):
    cid = c.get("id")
    title = norm_space(c.get("item") or c.get("title") or "")
    if not cid or not _title_ok(title) or _my_noise_title(title):
        return None
    st_raw = c.get("status")
    if isinstance(st_raw, dict):
        st_raw = st_raw.get("status")
    status = _revu_status_of(mytype, st_raw)
    due = ""
    if status in ("선정", "리뷰작성", "리뷰완료"):
        for k in ("postingEndedOn", "draftEndedOn", "endedOn", "endedOnDate"):
            v = c.get(k)
            if isinstance(v, str) and len(v) >= 8:
                due = v[:10].replace(".", "-")
                break
    return {
        "title": title, "status": status, "due_at": due or None,
        "channel": channel_id,
        "channel_name": (MY_STATUS_SOURCES.get(channel_id) or {}).get("name") or channel_id,
        "url": "https://www.revu.net/campaign/%s" % cid, "key": "%s:%s" % (channel_id, cid),
        "source": "mypage", "found_by": "api:%s" % mytype,
    }


def revu_my_api(channel_id="revu", state=None):
    """저장된 레뷰 로그인으로 '내 캠페인' 실제 API를 읽습니다. (items, note)

    V1.6: 반환 규약
      · 찾은 캠페인이 있으면 (list, "N건")
      · API 응답은 정상인데 0건이면 ([], "빈 목록")
      · 토큰 없음·만료(401)·거부(403)·응답 구조 이상·통신 오류는 (None, 사유)
      호출부는 None 이면 항목을 만들지 않고 사유만 보여 줍니다.
    """
    state = state if state is not None else load_session(channel_id)
    token, uid = _revu_auth(state)
    if not token or not uid:
        return None, "세션에 API 토큰 없음"
    headers = {"Accept": "application/json", "Authorization": "Bearer " + token,
               "Origin": "https://www.revu.net",
               "Referer": "https://www.revu.net/mypage/dashboard"}
    found, errors, got, ok_resp = {}, [], 0, 0
    for mytype in REVU_MY_TYPES:
        for page in (1, 2, 3):
            url = "%s/users/%s/campaigns/%s?page=%d&limit=40" % (
                REVU_API_HOST, urllib.parse.quote(str(uid)), mytype, page)
            try:
                code, text, _ = http_get(url, headers, timeout=15)
            except urllib.error.HTTPError as e:
                errors.append("%s HTTP %s" % (mytype, e.code))
                break
            except Exception as e:
                errors.append("%s %s" % (mytype, type(e).__name__))
                break
            try:
                data = json.loads(text)
            except Exception:
                errors.append("%s 응답형식" % mytype)
                break
            if isinstance(data, list):
                items = data
            elif isinstance(data, dict):
                items = data.get("items")
            else:
                items = None
            if not isinstance(items, list):
                errors.append("%s 응답구조" % mytype)
                break
            ok_resp += 1
            got += len(items)
            for c in items:
                if not isinstance(c, dict):
                    continue
                rec = _revu_my_record(mytype, c, channel_id)
                if not rec:
                    continue
                k = _tkey(rec["title"])
                prev = found.get(k)
                if prev and REVU_MY_RANK.get(mytype, 9) <= REVU_MY_RANK.get((prev.get("found_by") or "").split(":")[-1], 9):
                    if not prev.get("due_at") and rec.get("due_at"):
                        prev["due_at"] = rec["due_at"]
                    continue
                found[k] = rec
            if len(items) < 40:
                break
    if found:
        return list(found.values()), "%d건" % len(found)
    if not errors and ok_resp:
        return [], "빈 목록"
    if any("401" in x for x in errors):
        return None, "API 토큰 만료(401) · 재로그인 필요"
    if any("403" in x for x in errors):
        return None, "API 접근 거부(403) · 재로그인 필요"
    detail = "; ".join(errors[:3]) or "응답 없음"
    if not ok_resp:
        return None, "API 응답 구조가 예상과 다름(%s)" % detail
    return None, "API 오류(%s)" % detail


def my_status_channel(channel_id, titles):
    src = MY_STATUS_SOURCES.get(channel_id) or {}
    name = src.get("name") or channel_id
    if not load_session(channel_id):
        return {"channel": channel_id, "name": name, "status": "no_session", "items": 0,
                "reason": "저장된 로그인이 없습니다 — [채널] 탭의 🔑 PC 로그인 연결로 1회 로그인하면 "
                          "이 채널에 따로 신청한 내역까지 모두 찾아옵니다.", "attempts": []}, None
    mine = [t for t in (titles or [])
            if not (t or {}).get("channel") or (t or {}).get("channel") == channel_id]
    attempts = []
    state = load_session(channel_id)
    if channel_id == "revu":
        # V1.6: 레뷰는 인증된 '내 캠페인' API 결과만 믿습니다.
        #   1.5.1은 API 토큰이 없거나 만료되면 아래 HTML/렌더 폴백으로 넘어갔고,
        #   거기서 추천·모집 카드의 "5만원 이용권" 같은 보상 문구가 선정으로 다시 들어왔습니다.
        #   V1.6은 HTML 폴백을 완전히 끄고, API가 실패하면 항목 없이 정직한 사유만 돌려줍니다.
        api_items, api_note = revu_my_api(channel_id, state)
        note = str(api_note or "")
        attempts.append(("레뷰 내 캠페인 API", note or ("%d건" % len(api_items or []))))
        if api_items:
            return {"channel": channel_id, "name": name, "status": "ok", "items": len(api_items),
                    "reason": "레뷰 앱 API로 읽음 (신청·선정·등록·종료·미선정 탭)", "attempts": attempts}, api_items
        if api_items is not None:
            return {"channel": channel_id, "name": name, "status": "empty", "items": 0,
                    "reason": "레뷰 내 캠페인 API 응답 0건 — 신청한 캠페인이 없습니다. (HTML 추측 없음)",
                    "attempts": attempts}, None
        if "토큰 만료" in note or "거부" in note:
            return {"channel": channel_id, "name": name, "status": "login", "items": 0,
                    "reason": "레뷰 API 인증 만료 · 재로그인 필요 (%s) — [채널] 탭의 🔑 PC 로그인 연결로 레뷰에 다시 로그인하세요. HTML 추측으로 항목을 만들지 않습니다." % note,
                    "attempts": attempts}, None
        if "토큰 없음" in note:
            return {"channel": channel_id, "name": name, "status": "login", "items": 0,
                    "reason": "레뷰 API 인증 토큰이 저장 세션에 없습니다 · 재로그인 필요 — [채널] 탭의 🔑 PC 로그인 연결로 레뷰에 로그인하세요. HTML 추측으로 항목을 만들지 않습니다.",
                    "attempts": attempts}, None
        return {"channel": channel_id, "name": name, "status": "error", "items": 0,
                "reason": "레뷰 내 캠페인 API를 읽지 못했습니다(%s) — 추측으로 항목을 만들지 않습니다." % (note or "응답 없음"),
                "attempts": attempts}, None
    for u in src.get("urls") or []:
        try:
            cookie = cookie_header(channel_id, u)
            headers = {"Cookie": cookie} if cookie else {}
            code, body, final = http_get_candidates([u], extra_headers=headers, timeout=12)
            if _looks_like_login(final) or _looks_like_login_html(body):
                attempts.append((u, "로그인 페이지로 이동"))
                continue
            low = (body or "")[:200].lstrip()
            items = (parse_my_json(body, channel_id) if low.startswith(("{", "["))
                     else parse_my_html(body, channel_id, mine, final or u))
            attempts.append((u, "%d건" % len(items)))
            if items:
                return {"channel": channel_id, "name": name, "status": "ok", "items": len(items),
                        "reason": "읽음 · %s" % (final or u), "attempts": attempts}, items
        except urllib.error.HTTPError as e:
            attempts.append((u, "HTTP %s" % e.code))
        except Exception as e:
            attempts.append((u, type(e).__name__))
    # V1.5: SPA(화면을 JS로 그리는 곳)는 임시 헤드리스 브라우저로 한 번 더 읽습니다.
    #   영구 프로필(data/pw-profile)과 섞이지 않도록 _render_html(새 컨텍스트)만 씁니다.
    if src.get("render"):
        probe = playwright_probe()
        if probe.get("ready"):
            for u in src.get("urls") or []:
                try:
                    html, final, _ = _render_html(u, channel_id, timeout_ms=22000)
                    if _looks_like_login(final) or _looks_like_login_html(html):
                        attempts.append((u + " (렌더)", "로그인 페이지"))
                        continue
                    items = parse_my_html(html, channel_id, mine, final or u)
                    attempts.append((u + " (렌더)", "%d건" % len(items)))
                    if items:
                        return {"channel": channel_id, "name": name, "status": "ok", "items": len(items),
                                "reason": "렌더로 읽음 · %s" % (final or u), "attempts": attempts}, items
                except Exception as e:
                    attempts.append((u + " (렌더)", "%s: %s" % (type(e).__name__, str(e)[:80].replace("\n", " "))))
        else:
            attempts.append(("Playwright 렌더", "미설치"))
    login_hit = any("로그인" in str(r) for _, r in attempts)
    blocked_hit = any(("HTTP 403" in str(r)) or ("보안 확인" in str(r)) or ("HTTP 503" in str(r)) for _, r in attempts)
    status = "no_session" if (login_hit and not load_session(channel_id)) else (
        "blocked" if blocked_hit else ("login" if login_hit else "empty"))
    reason = ("마이페이지에서 신청 내역을 찾지 못했습니다 — "
              + (" · ".join("%s: %s" % a for a in attempts[:5]) or "페이지 응답 없음"))
    return {"channel": channel_id, "name": name, "status": status, "items": 0,
            "reason": reason, "attempts": attempts}, None


def my_status(channel="all", titles=None):
    titles = titles if isinstance(titles, list) else []
    ids = list(MY_STATUS_SOURCES.keys())
    if channel and channel != "all":
        if channel not in MY_STATUS_SOURCES:
            raise ValueError("unknown channel: %s" % channel)
        ids = [channel]
    results = []
    matched = []
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(my_status_channel, cid, titles): cid for cid in ids}
        for f in as_completed(futs):
            try:
                res, items = f.result()
            except Exception as e:
                res = {"channel": futs[f], "name": futs[f], "status": "error",
                       "items": 0, "reason": "%s" % type(e).__name__}
                items = None
            results.append(res)
            if items:
                matched.extend(items[:120])
    order = {c: i for i, c in enumerate(ids)}
    results.sort(key=lambda r: order.get(r.get("channel"), 99))
    by_status = {}
    for r in results:
        by_status[r.get("status")] = by_status.get(r.get("status"), 0) + 1
    discovered = [m for m in matched if (m or {}).get("source") == "mypage"]
    return {"ok": True, "channel": channel, "checked_at": iso_kst(datetime.now(KST)),
            "checked": len(ids), "results": results, "total": len(matched), "matched": matched,
            "by_status": by_status, "discovered": len(discovered),
            "note": "저장된 로그인 세션으로 마이페이지에서 읽은 값만 돌려줍니다(가짜 데이터 0건). "
                    "V1.5부터는 리뷰헌터에 없던 캠페인(따로 신청한 것·이미 지난 내역)도 페이지에서 직접 찾아냅니다."}


# ----------------------------------------------------------------------------
# V1.5: 📢 채널 공지 · 당첨 발표 수집
#   웹 지원 10곳의 공지사항/당첨자 발표 페이지를 실제로 읽습니다.
#   · 확인된 공개 JSON: 레뷰(api.weble.net/notices/latest), 체험뷰(/v2/notices/sections)
#   · 화면을 JS로 그리는 곳(리뷰노트·리뷰플레이스·디너의여왕·스타일씨·무신사)은 저장된 세션 + 임시 헤드리스 렌더로 읽습니다.
#   · 공개 공지 게시판이 없는 곳(캐치업·슈퍼멤버스)은 '공개 공지 없음' + 확인 날짜를 그대로 돌려줍니다.
#   · 실패·로그인 필요·차단은 채널별 사유만 반환합니다. 가짜/더미 데이터 0건.
# ----------------------------------------------------------------------------
NOTICE_SOURCES = {
    "revu": {"name": "레뷰", "mode": "revu", "urls": ["https://api.weble.net/notices/latest"],
             "headers": {"Origin": "https://www.revu.net", "Referer": "https://www.revu.net/",
                         "Accept": "application/json"},
             "link": "https://www.revu.net/help/notice/%s",
             "board": "https://www.revu.net/help/notice", "render": True},
    "reviewnote": {"name": "리뷰노트", "mode": "html",
                   "urls": ["https://www.reviewnote.co.kr/notices"],
                   "detail_re": r"/notices/\d+",
                   "board": "https://www.reviewnote.co.kr/notices", "render": True},
    "chvu": {"name": "체험뷰", "mode": "chvu", "urls": ["https://chvu.co.kr/v2/notices/sections"],
             "headers": {"Accept": "application/json", "Referer": "https://chvu.co.kr/notice"},
             "link": "https://chvu.co.kr/notice?id=%s",
             "board": "https://chvu.co.kr/notice"},
    "reviewplace": {"name": "리뷰플레이스", "mode": "html", "need_login": True,
                    "urls": ["https://reviewplace.co.kr/bd/?tb=notice",
                             "https://reviewplace.co.kr/bd/?tb=winner"],
                    "detail_re": r"/bd/\?[^\"']*id=\d+",
                    "board": "https://reviewplace.co.kr/bd/?tb=notice", "render": True},
    "dinnerqueen": {"name": "디너의여왕", "mode": "html", "need_login": True,
                    "urls": ["https://dinnerqueen.net/board/notice"],
                    "detail_re": r"/board/notice/\d+|/board/[^\"']*id=\d+",
                    "board": "https://dinnerqueen.net/board/notice", "render": True},
    "ccup": {"name": "캐치업", "mode": "none",
             "reason": "공개 공지사항 게시판이 없습니다 (2026-12-10 확인: /notice·/notices 404, /faq 는 광고주용 FAQ). "
                       "공지는 캐치업 앱·가입 메일로만 옵니다.",
             "fallback": "https://www.ccup.kr/faq"},
    "stylec": {"name": "스타일씨", "mode": "stylec",
               "urls": ["https://api2.stylec.co.kr:6439/v1/stylec?ca_name=&page=1&count=20&bo_table=notice"],
               "headers": {"Origin": "https://www.stylec.co.kr", "Referer": "https://www.stylec.co.kr/cs/notice"},
               "board": "https://www.stylec.co.kr/cs/notice", "render": True},
    "supermembers": {"name": "슈퍼멤버스", "mode": "none",
                     "reason": "공개 공지사항 게시판이 없습니다 (2026-12-10 확인: /notice·/notices 404). "
                               "공지·당첨 안내는 블로거 앱과 카카오톡 채널로 옵니다.",
                     "fallback": "https://www.supermembers.co.kr/faq"},
    "solishop": {"name": "솔리샵", "mode": "html", "need_login": True,
                 "urls": ["https://www.solishop.kr/mypage", "https://www.solishop.kr/notice"],
                 "board": "https://www.solishop.kr/", "render": True},
    "musinsa": {"name": "무신사 체험단", "mode": "html",
                "urls": ["https://www.musinsa.com/preuser/main"],
                "detail_re": r"musinsa\.com/(?:preuser|[^\"']*campaign)[^\"']*",
                "board": "https://www.musinsa.com/preuser/main", "render": True},
}

_NOTICE_CACHE = {"at": 0.0, "payload": None}
NOTICE_TTL = 300


def _norm_date(v):
    if v in (None, ""):
        return ""
    if isinstance(v, (int, float)) or (isinstance(v, str) and re.fullmatch(r"\d{10,13}", v.strip() or "x")):
        try:
            n = int(v)
            if n > 10 ** 12:
                n //= 1000
            return datetime.fromtimestamp(n, KST).strftime("%Y-%m-%d")
        except Exception:
            return ""
    s = str(v)
    m = re.search(r"(20\d{2})[.\-/년]\s*(\d{1,2})[.\-/월]\s*(\d{1,2})", s)
    if m:
        try:
            return "%04d-%02d-%02d" % (int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except Exception:
            return ""
    m = re.search(r"\b(\d{1,2})[./](\d{1,2})\b", s)
    if m:
        try:
            return "%02d-%02d" % (int(m.group(1)), int(m.group(2)))
        except Exception:
            return ""
    return ""


def _notice_kind(title):
    return "winner" if re.search(r"당첨|발표|선정자|당첨자|결과\s*안내|위너", str(title or "")) else "notice"


def _notice_hash(s):
    import hashlib
    return hashlib.md5(re.sub(r"\s+", "", str(s or "")).encode("utf-8")).hexdigest()[:10]


def _notice_rec(channel_id, title, date, url, nid="", kind=None, extra=None):
    src = NOTICE_SOURCES.get(channel_id) or {}
    title = re.sub(r"\s+", " ", str(title or "")).strip()
    rec = {
        "key": "%s:%s" % (channel_id, nid or _notice_hash(title)),
        "channel": channel_id,
        "channel_name": src.get("name") or channel_id,
        "title": title,
        "date": _norm_date(date),
        "url": url or "",
        "kind": kind or _notice_kind(title),
        "board": src.get("board") or "",
    }
    if extra:
        rec.update(extra)
    return rec


def parse_revu_notices(body, channel_id="revu"):
    try:
        data = json.loads(body)
    except Exception:
        return []
    items = data.get("items") if isinstance(data, dict) else data
    out = []
    for n in items or []:
        if not isinstance(n, dict):
            continue
        title = n.get("title") or n.get("subject") or ""
        if len(str(title)) < 4:
            continue
        url = "https://www.revu.net/help/notice/%s" % n.get("id") if n.get("id") else ""
        out.append(_notice_rec(channel_id, title, n.get("createdAt") or n.get("created_at") or n.get("regDate"), url,
                               nid=str(n.get("id") or ""), extra={"sort": n.get("sort")}))
    return out


def parse_chvu_notices(body, channel_id="chvu"):
    try:
        data = json.loads(body)
    except Exception:
        return []
    node = data.get("data") if isinstance(data, dict) else None
    if not isinstance(node, dict):
        return []
    out = []
    for key in ("fixedNotices", "notices"):
        for n in node.get(key) or []:
            if not isinstance(n, dict):
                continue
            nid = n.get("noticeId") or n.get("id")
            out.append(_notice_rec(channel_id, n.get("title"), n.get("createdAt"),
                                   ("https://chvu.co.kr/notice?id=%s" % nid) if nid else "",
                                   nid=str(nid or ""), extra={"fixed": key == "fixedNotices"}))
    return out


def parse_notice_json(body, channel_id, src=None):
    """모양을 모르는 공지 JSON 에서 제목·날짜·링크를 범용으로 건집니다."""
    try:
        data = json.loads(body)
    except Exception:
        return []
    found = []

    def walk(node, depth=0):
        if depth > 6 or len(found) >= 80:
            return
        if isinstance(node, dict):
            title = None
            for k in ("title", "subject", "wr_subject", "name", "bo_subject"):
                v = node.get(k)
                if isinstance(v, str) and len(v.strip()) >= 4:
                    title = v.strip()
                    break
            if title:
                date = None
                for k in ("createdAt", "created_at", "regDate", "wr_datetime", "date", "datetime", "reg_date"):
                    if node.get(k) is not None:
                        date = node.get(k)
                        break
                url = ""
                for k in ("url", "link", "href", "wr_link1"):
                    v = node.get(k)
                    if isinstance(v, str) and v.startswith("http"):
                        url = v
                        break
                nid = node.get("id") or node.get("wr_id") or node.get("noticeId")
                if (src or {}).get("link") and nid:
                    try:
                        url = (src or {})["link"] % nid
                    except Exception:
                        pass
                found.append(_notice_rec(channel_id, title, date, url, nid=str(nid or "")))
            for v in node.values():
                walk(v, depth + 1)
        elif isinstance(node, list):
            for v in node[:100]:
                walk(v, depth + 1)

    walk(data)
    return found


def _notice_title_of(raw_text):
    t = re.sub(r"\s+", " ", _html_text(raw_text)).strip()
    date = _norm_date(t)
    t = re.sub(r"\d[\d,]*\s*회", " ", t)                                  # 조회수
    t = re.sub(r"(20\d{2})[.\-/년]\s*\d{1,2}[.\-/월]\s*\d{1,2}\s*일?", " ", t)   # 날짜
    t = re.sub(r"^(필독|공지|NEW|new|NEW\s*)" + r"\s*", " ", t)
    t = re.sub(r"\b\d{1,2}:\d{2}\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" -·|·")
    return t, date


NOTICE_TITLE_STOP = re.compile(r"^(이용약관|개인정보|운영방침|운영정책|회사소개|고객센터|문의하기|광고문의|채용|제휴)")


def parse_notice_html(html, channel_id, base_url="", src=None):
    """공지/당첨 게시판 HTML 에서 제목·날짜·링크를 읽습니다(카드·표 공통)."""
    src = src or NOTICE_SOURCES.get(channel_id) or {}
    base_host = (urllib.parse.urlparse(base_url or "").netloc or "").lower()
    detail_re = None
    if src.get("detail_re"):
        try:
            detail_re = re.compile(src["detail_re"], re.I)
        except Exception:
            detail_re = None
    out = []
    seen = set()

    def push(title, date, url, nid=""):
        title = re.sub(r"\s+", " ", str(title or "")).strip()
        if len(title) < 4 or not url:
            return
        k = (title, url)
        if k in seen:
            return
        seen.add(k)
        out.append(_notice_rec(channel_id, title, date, url, nid=nid))

    for m in _MY_ANCHOR_RE.finditer(html or ""):
        attrs, inner = m.group(1), m.group(2)
        hm = _MY_HREF_RE.search(attrs)
        if not hm:
            continue
        href = _abs_url(hm.group(1), base_url)
        if not _href_ok(href):
            continue
        # 다른 도메인(약관 문서·외부 링크)은 공지가 아니므로 제외합니다.
        if base_host and (urllib.parse.urlparse(href).netloc or "").lower() != base_host:
            continue
        if detail_re and not detail_re.search(hm.group(1)):
            continue
        if not detail_re and not re.search(r"(notice|board|bbs|help|bd|cs|preuser|winner|event)", href, re.I):
            continue
        title, date = _notice_title_of(inner)
        if NOTICE_TITLE_STOP.match(title):
            continue
        if not date:
            tail = html[m.end(): m.end() + 260]
            date = _norm_date(_html_text(tail))
        nid = ""
        idm = re.search(r"(?:id|no|seq)=(\d{2,})", href)
        if idm:
            nid = idm.group(1)
        push(title, date, href, nid)

    for tr in re.findall(r"(?is)<tr[^>]*>(.*?)</tr>", html or ""):
        cells = [re.sub(r"\s+", " ", _html_text(c)).strip()
                 for c in re.findall(r"(?is)<t[dh][^>]*>(.*?)</t[dh]>", tr)]
        if len(cells) < 2:
            continue
        hm = _MY_HREF_RE.search(tr)
        if not hm:
            continue
        cand = [c for c in cells if len(c) >= 4]
        if not cand:
            continue
        title = max(cand, key=len)
        push(title, _norm_date(" ".join(cells)), _abs_url(hm.group(1), base_url),
             (re.search(r"(?:id|no|seq)=(\d{2,})", hm.group(1)) or [None, ""])[1])
    return out


def notice_channel(channel_id):
    src = NOTICE_SOURCES.get(channel_id) or {}
    name = src.get("name") or channel_id
    if src.get("mode") == "none":
        return {"channel": channel_id, "name": name, "status": "no_notice_page", "items": 0,
                "reason": src.get("reason") or "공개 공지 게시판이 없습니다.",
                "link": src.get("fallback") or "", "attempts": []}, []
    sess = load_session(channel_id)
    if src.get("need_login") and not sess:
        return {"channel": channel_id, "name": name, "status": "no_session", "items": 0,
                "reason": "공지·당첨 게시판이 로그인 후에만 열립니다 — [채널] 탭의 🔑 PC 로그인 연결로 1회 로그인하세요.",
                "board": src.get("board") or "", "attempts": []}, []
    attempts = []
    items = []
    for u in src.get("urls") or []:
        try:
            headers = dict(src.get("headers") or {})
            cookie = cookie_header(channel_id, u) if sess else ""
            if cookie:
                headers["Cookie"] = cookie
            code, body, final = http_get_candidates([u], extra_headers=headers, timeout=14)
            if _looks_like_login(final) or (_looks_like_login_html(body) and not cookie):
                attempts.append((u, "로그인 페이지로 이동"))
                continue
            low = (body or "")[:200].lstrip()
            mode = src.get("mode")
            if mode == "revu" and low.startswith(("{", "[")):
                items = parse_revu_notices(body, channel_id)
            elif mode == "chvu" and low.startswith(("{", "[")):
                items = parse_chvu_notices(body, channel_id)
            elif mode == "stylec" and low.startswith(("{", "[")):
                items = parse_notice_json(body, channel_id, src)
            elif low.startswith(("{", "[")):
                items = parse_notice_json(body, channel_id, src)
            else:
                items = parse_notice_html(body, channel_id, final or u, src)
            attempts.append((u, "%d건" % len(items)))
            if items:
                break
        except urllib.error.HTTPError as e:
            attempts.append((u, "HTTP %s" % e.code))
        except Exception as e:
            attempts.append((u, "%s: %s" % (type(e).__name__, str(e)[:80].replace("\n", " "))))
    if not items and src.get("render"):
        probe = playwright_probe()
        if probe.get("ready"):
            for u in src.get("urls") or []:
                if not u.startswith("http"):
                    continue
                try:
                    html, final, _ = _render_html(u, channel_id, timeout_ms=30000)
                    if _looks_like_login(final):
                        attempts.append((u + " (렌더)", "로그인 페이지"))
                        continue
                    if ("보안 확인" in html) or ("Just a moment" in html):
                        attempts.append((u + " (렌더)", "Cloudflare 보안 확인(차단)"))
                        continue
                    items = parse_notice_html(html, channel_id, final or u, src)
                    attempts.append((u + " (렌더)", "%d건" % len(items)))
                    if items:
                        break
                except Exception as e:
                    attempts.append((u + " (렌더)", "%s: %s" % (type(e).__name__, str(e)[:70].replace("\n", " "))))
        else:
            attempts.append(("Playwright 렌더", "미설치"))
    if items:
        return {"channel": channel_id, "name": name, "status": "ok", "items": len(items),
                "reason": "", "board": src.get("board") or "", "attempts": attempts}, items
    login_hit = any("로그인" in str(r) for _, r in attempts)
    blocked_hit = any(("HTTP 403" in str(r)) or ("보안 확인" in str(r)) for _, r in attempts)
    if login_hit:
        status = "login" if sess else "no_session"
    elif blocked_hit:
        status = "blocked"
    else:
        status = "empty"
    reason = ("공지 목록을 읽지 못했습니다 — "
              + (" · ".join("%s: %s" % a for a in attempts[:4]) or "페이지 응답 없음"))
    return {"channel": channel_id, "name": name, "status": status, "items": 0,
            "reason": reason, "board": src.get("board") or "", "attempts": attempts}, None


def notices(channel="all", refresh=False):
    now = time.time()
    if not refresh and channel == "all" and _NOTICE_CACHE["payload"] and now - _NOTICE_CACHE["at"] < NOTICE_TTL:
        cached = dict(_NOTICE_CACHE["payload"])
        cached["cached"] = True
        return cached
    ids = list(NOTICE_SOURCES.keys())
    if channel and channel != "all":
        if channel not in NOTICE_SOURCES:
            raise ValueError("unknown channel: %s" % channel)
        ids = [channel]
    results = []
    items = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(notice_channel, cid): cid for cid in ids}
        for f in as_completed(futs):
            try:
                res, got = f.result()
            except Exception as e:
                res = {"channel": futs[f], "name": futs[f], "status": "error", "items": 0,
                       "reason": "%s" % type(e).__name__}
                got = None
            results.append(res)
            if got:
                items.extend(got)
    order = {c: i for i, c in enumerate(ids)}
    results.sort(key=lambda r: order.get(r.get("channel"), 99))
    items.sort(key=lambda n: (n.get("date") or "0000-00-00", n.get("title") or ""), reverse=True)
    by_status = {}
    for r in results:
        by_status[r.get("status")] = by_status.get(r.get("status"), 0) + 1
    payload = {"ok": True, "channel": channel, "checked_at": iso_kst(datetime.now(KST)),
               "checked": len(ids), "results": results, "total": len(items), "items": items,
               "by_status": by_status, "cached": False,
               "note": "PC서버가 실제로 접속해 읽은 공지·당첨 발표만 돌려줍니다(가짜 데이터 0건). "
                       "로그인 필요·차단·공개 공지 없음은 채널별 사유를 그대로 표시합니다."}
    if channel == "all":
        _NOTICE_CACHE["at"] = now
        _NOTICE_CACHE["payload"] = payload
    return payload


def dashboard_sync(channel="all", titles=None, refresh=True):
    """📊 대시보드 한 번 누르기 — 마이페이지 신청 현황 + 채널 공지를 동시에 읽습니다."""
    titles = titles if isinstance(titles, list) else []
    out = {}
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_my = ex.submit(my_status, channel, titles[:800])
        f_nt = ex.submit(notices, "all", refresh)
        try:
            out["my_status"] = f_my.result()
        except Exception as e:
            out["my_status"] = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:120])}
        try:
            out["notices"] = f_nt.result()
        except Exception as e:
            out["notices"] = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:120])}
    my = out.get("my_status") or {}
    nt = out.get("notices") or {}
    return {"ok": True, "channel": channel, "synced_at": iso_kst(datetime.now(KST)),
            "my_status": my, "notices": nt,
            "summary": {"my_total": my.get("total", 0), "notice_total": nt.get("total", 0),
                        "my_ok": len([r for r in (my.get("results") or []) if r.get("status") == "ok"]),
                        "notice_ok": len([r for r in (nt.get("results") or []) if r.get("status") == "ok"]),
                        "discovered": my.get("discovered", 0)},
            "note": "저장된 로그인 세션으로 마이페이지·공지를 실제로 읽은 결과입니다. 가짜 데이터 0건."}


def _ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)


def load_state():
    _ensure_data_dir()
    if not os.path.exists(STATE_PATH):
        return {"doc": None, "revision": 0, "updated_at": None}
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        log("state read error: %s" % e)
        return {"doc": None, "revision": 0, "updated_at": None}


def save_state(body):
    _ensure_data_dir()
    with _lock:
        cur = load_state()
        rev = int(cur.get("revision") or 0) + 1
        doc = body.get("doc") if isinstance(body, dict) and "doc" in body else body
        rec = {
            "revision": rev,
            "updated_at": iso_kst(datetime.now(KST)),
            "client": (body.get("client") if isinstance(body, dict) else None) or "unknown",
            "doc": doc,
        }
        # 백업 1개 유지
        if os.path.exists(STATE_PATH):
            try:
                with open(STATE_PATH, "rb") as f:
                    old = f.read()
                with open(os.path.join(DATA_DIR, "state.backup.json"), "wb") as f:
                    f.write(old)
            except Exception:
                pass
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_PATH)
        bump_data_rev(1)       # V1.3: 클라우드로 이어서 올리도록
        return rec


# ----------------------------------------------------------------------------
# 유틸: 네트워크 정보
# ----------------------------------------------------------------------------

def lan_ips():
    ips = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None):
            ip = info[4][0]
            if ":" not in ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def load_config():
    cfg = {"token": "", "port": 8787}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg.update(json.load(f))
        except Exception:
            pass
    return cfg


# ----------------------------------------------------------------------------
# ⚡ 자동 신청 조건 (기본 OFF · 무료 캠페인만 · 서버에 설정이 남음)
# ----------------------------------------------------------------------------
AUTO_DEFAULT = {
    "enabled": False,                       # 마스터 토글 — 기본 OFF
    "media": list(MEDIA_ORDER),             # 허용 매체 (blog/insta/reels/clip/video/review)
    "places": ["delivery", "visit"],       # 허용 진행방식 (배송형/방문형)
    "max_per_day": 3,                       # 하루 최대 자동 신청 건수 (1~10)
    "free_only": True,                      # 절대 규칙 — 유료·페이백 자동 제출 금지
    "log": [],
    "updated_at": None,
}


def load_auto_settings():
    _ensure_data_dir()
    data = {}
    if os.path.exists(AUTO_STATE_PATH):
        try:
            with open(AUTO_STATE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f) or {}
        except Exception:
            data = {}
    out = dict(AUTO_DEFAULT)
    out["media"] = list(AUTO_DEFAULT["media"])
    out["places"] = list(AUTO_DEFAULT["places"])
    out["log"] = []
    for k, v in (data or {}).items():
        if k in out:
            out[k] = v
    out["enabled"] = bool(out.get("enabled"))
    out["free_only"] = True
    try:
        out["max_per_day"] = max(1, min(10, int(out.get("max_per_day") or 3)))
    except Exception:
        out["max_per_day"] = 3
    out["today_count"] = auto_count_today(out)
    return out


def _now_date():
    return datetime.now(KST).strftime("%Y-%m-%d")


def auto_count_today(settings=None):
    settings = settings or load_auto_settings()
    today = _now_date()
    n = 0
    for e in settings.get("log") or []:
        if str(e.get("at") or "").startswith(today) and e.get("result") == "submitted":
            n += 1
    return n


def auto_log_entry(entry):
    with _lock:
        cur = load_auto_settings()
        log_list = list(cur.get("log") or [])
        log_list.append(entry)
        cur["log"] = log_list[-200:]
        cur["updated_at"] = iso_kst(datetime.now(KST))
        cur.pop("today_count", None)
        tmp = AUTO_STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, indent=1)
        os.replace(tmp, AUTO_STATE_PATH)


def save_auto_settings(patch):
    patch = patch if isinstance(patch, dict) else {}
    with _lock:
        cur = load_auto_settings()
        cur.pop("today_count", None)
        if "enabled" in patch:
            cur["enabled"] = bool(patch.get("enabled"))
        if isinstance(patch.get("media"), list):
            cur["media"] = [m for m in MEDIA_ORDER if m in set(patch["media"])]
        if isinstance(patch.get("places"), list):
            cur["places"] = [p for p in ("delivery", "visit") if p in set(patch["places"])]
        if patch.get("max_per_day") is not None:
            try:
                cur["max_per_day"] = max(1, min(10, int(patch.get("max_per_day"))))
            except Exception:
                pass
        cur["free_only"] = True
        cur["updated_at"] = iso_kst(datetime.now(KST))
        tmp = AUTO_STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, indent=1)
        os.replace(tmp, AUTO_STATE_PATH)
        bump_data_rev(1)       # V1.3: 자동신청 조건 변경도 다른 기기에 반영
    return load_auto_settings()


def auto_decide(campaign, settings=None):
    """(허용?, 사유코드, 안내문) — 안전장치는 클라이언트 설정을 믿지 않고 서버에서 강제합니다."""
    s = settings or load_auto_settings()
    if not s.get("enabled"):
        return False, "auto_disabled", "자동 신청이 꺼져 있습니다. [⚡ 자동 신청 조건]에서 직접 켜야 합니다."
    cost = str((campaign or {}).get("cost_type") or "").strip()
    if cost != "free":
        return False, "paid_blocked", "무료 캠페인만 자동 신청합니다. 유료·페이백은 자동 제출하지 않습니다."
    media = [m for m in ((campaign or {}).get("media") or []) if m in MEDIA_ORDER]
    allowed_media = set(s.get("media") or [])
    if media and allowed_media and not (set(media) & allowed_media):
        return False, "media_blocked", "허용하지 않은 매체입니다 (%s)." % ", ".join(media)
    place = str((campaign or {}).get("place_code") or "").strip()
    allowed_places = set(s.get("places") or [])
    if place and allowed_places and place not in allowed_places:
        return False, "place_blocked", "허용하지 않은 진행방식입니다 (%s)." % place
    if auto_count_today(s) >= int(s.get("max_per_day") or 1):
        return False, "limit_reached", "오늘 자동 신청 한도(%d건)를 모두 썼습니다." % int(s.get("max_per_day") or 1)
    return True, "ok", ""


# ----------------------------------------------------------------------------
# HTTP 핸들러
# ----------------------------------------------------------------------------

MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}


class Handler(BaseHTTPRequestHandler):
    server_version = "ReviewHunterPRO/1.0"
    protocol_version = "HTTP/1.1"

    # ---- 공통 ----
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-RH-Token")
        self.send_header("Access-Control-Max-Age", "600")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _text(self, text, code=200, ctype="text/plain; charset=utf-8"):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _file(self, path):
        if not os.path.isfile(path):
            self._json({"ok": False, "error": "not found", "path": path}, 404)
            return
        ext = os.path.splitext(path)[1].lower()
        ctype = MIME.get(ext, "application/octet-stream")
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache" if ext in (".html", ".json", ".js") else "max-age=3600")
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _token_ok(self):
        cfg = load_config()
        token = (cfg.get("token") or "").strip()
        if not token:
            return True
        return (self.headers.get("X-RH-Token") or "").strip() == token

    def log_message(self, fmt, *args):
        # 기본 액세스 로그는 조용히 (필요시 아래 주석 해제)
        # log("%s %s" % (self.address_string(), fmt % args))
        pass

    # ---- OPTIONS ----
    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- GET ----
    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path == "/api/health":
                return self._health()
            if path == "/api/campaigns/live":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                return self._campaigns(qs)
            if path == "/api/state":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                st = load_state()
                return self._json({"ok": True, "revision": st.get("revision"),
                                   "updated_at": st.get("updated_at"),
                                   "server_time": iso_kst(datetime.now(KST)),
                                   "doc": st.get("doc")})
            if path == "/api/version":
                return self._json({"ok": True, "server_version": APP_VERSION,
                                   "server_time": iso_kst(datetime.now(KST))})
            if path == "/api/cloud":
                # ☁️ 클라우드 동기화 정보 — 민감정보(세션·토큰·아이피) 없음
                return self._json({"ok": True, "server_version": APP_VERSION,
                                   "cloud": dict(CLOUD_INFO, data_rev=data_rev()),
                                   "server_time": iso_kst(datetime.now(KST))})
            if path == "/api/campaigns/my-status":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                ch = (qs.get("channel") or ["all"])[0]
                titles = []
                return self._json(my_status(ch, titles))
            if path == "/api/notices":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                ch = (qs.get("channel") or ["all"])[0]
                refresh = (qs.get("refresh") or ["0"])[0] in ("1", "true", "yes")
                try:
                    return self._json(notices(ch, refresh))
                except ValueError as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
            if path == "/api/dashboard/sync":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                ch = (qs.get("channel") or ["all"])[0]
                refresh = (qs.get("refresh") or ["1"])[0] in ("1", "true", "yes")
                return self._json(dashboard_sync(ch, [], refresh))
            if path == "/api/update/check":
                timeout = to_int((qs.get("timeout") or ["12"])[0], 12)
                if updater is None:
                    return self._json({"ok": False, "error": "update.py 를 찾을 수 없습니다.",
                                       "detail": str(_UPD_IMPORT_ERROR)}, 500)
                res = updater.check(timeout=max(4, min(30, timeout)))
                res["serverVersion"] = APP_VERSION
                return self._json(res)
            if path == "/api/auto-apply/settings":
                return self._json({"ok": True, "settings": load_auto_settings(),
                                   "server_time": iso_kst(datetime.now(KST))})
            if path == "/api/browser/status":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                return self._json(browser_status())
            if path in ("/", "/app", "/app/"):
                idx = os.path.join(WEB_DIR, "index.html")
                if os.path.isfile(idx):
                    return self._file(idx)
                return self._info_page()
            if path.startswith("/app/"):
                rel = path[len("/app/"):]
                safe = os.path.normpath(os.path.join(WEB_DIR, rel))
                if not safe.startswith(os.path.abspath(WEB_DIR)):
                    return self._json({"ok": False, "error": "bad path"}, 400)
                return self._file(safe)
            if path == "/favicon.ico":
                return self._file(os.path.join(WEB_DIR, "icons", "icon-192.png"))
            return self._json({"ok": False, "error": "unknown path", "path": path}, 404)
        except Exception as e:
            log("GET error %s: %s" % (path, e))
            traceback.print_exc()
            return self._json({"ok": False, "error": "server error", "detail": str(e)}, 500)

    # ---- POST ----
    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(parsed.path)
        length = to_int(self.headers.get("Content-Length"), 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            return self._json({"ok": False, "error": "invalid json"}, 400)

        try:
            if path == "/api/draft":
                return self._json(build_draft(body))
            if path == "/api/state":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                if "doc" not in body:
                    return self._json({"ok": False, "error": "doc required"}, 400)
                rec = save_state(body)
                return self._json({"ok": True, "revision": rec["revision"],
                                   "updated_at": rec["updated_at"],
                                   "server_time": iso_kst(datetime.now(KST))})
            if path == "/api/browser/login":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                channel = str(body.get("channel") or "").strip()
                if channel not in SESSION_CHANNELS:
                    return self._json({"ok": False, "error": "unknown channel", "channel": channel}, 400)
                probe = playwright_probe()
                if not probe.get("ready"):
                    return self._json({
                        "ok": False, "code": "playwright_missing",
                        "message": "Playwright/chromium 이 설치되지 않았습니다. install_auto.bat 을 실행한 뒤 다시 시도하세요.",
                        "install_file": "install_auto.bat",
                        "install_cmd": probe.get("install_cmd"),
                        "detail": probe.get("error"), "playwright": probe,
                    }, 503)
                job = start_login_job(channel, body.get("login_url"), to_int(body.get("timeout") or 300, 300))
                return self._json({"ok": True, "job_id": job["id"], "channel": channel,
                                   "state": "running", "timeout": to_int(body.get("timeout") or 300, 300),
                                   "login_url": (SESSION_CHANNELS.get(channel) or {}).get("login_url"),
                                   "playwright": probe})
            if path == "/api/browser/logout":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                channel = str(body.get("channel") or "").strip()
                if channel not in SESSION_CHANNELS:
                    return self._json({"ok": False, "error": "unknown channel", "channel": channel}, 400)
                removed, cleared = clear_channel_login(channel)
                closed = close_prefill_windows(channel)
                return self._json({"ok": True, "channel": channel, "removed": removed,
                                   "profile_cookies_cleared": cleared,
                                   "closed_windows": closed, "session": session_meta(channel)})
            if path == "/api/browser/close":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                channel = str(body.get("channel") or "").strip() or None
                return self._json({"ok": True, "closed_windows": close_prefill_windows(channel)})
            if path == "/api/browser/open":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                url = str(body.get("url") or "").strip()
                channel = str(body.get("channel") or "").strip() or None
                if not (url.startswith("http://") or url.startswith("https://")):
                    return self._json({"ok": False, "error": "url required"}, 400)
                probe = playwright_probe()
                if not probe.get("ready"):
                    return self._json({
                        "ok": False, "code": "playwright_missing", "url": url,
                        "message": "Playwright/chromium 이 설치되지 않았습니다. install_auto.bat 을 실행하세요.",
                        "install_file": "install_auto.bat", "install_cmd": probe.get("install_cmd"),
                        "detail": probe.get("error"), "playwright": probe,
                    }, 503)
                try:
                    res = open_in_browser(url, channel)
                except Exception as e:
                    return self._json({"ok": False, "code": "open_failed", "url": url,
                                       "message": "PC 브라우저로 열지 못했습니다: %s" % str(e)[:160]}, 500)
                res["logged_in_profile"] = True
                res["note"] = "로그인이 유지되는 PC 브라우저 창에서 열었습니다."
                return self._json(res)
            if path == "/api/browser/close-manual":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                try:
                    n = close_manual_pages()
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)[:160]}, 500)
                return self._json({"ok": True, "closed": n})
            if path == "/api/browser/prefill":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                channel = str(body.get("channel") or "").strip()
                url = str(body.get("url") or "").strip()
                draft = str(body.get("draft") or "")
                blog_url = str(body.get("blog_url") or DEFAULT_PROFILE["url"]).strip() or DEFAULT_PROFILE["url"]
                keywords = body.get("keywords") or []
                auto_submit = bool(body.get("auto_submit"))
                if channel not in CHANNEL_MAP:
                    return self._json({"ok": False, "error": "unknown channel", "channel": channel}, 400)
                if not url.startswith("http://") and not url.startswith("https://"):
                    return self._json({"ok": False, "error": "campaign url required", "draft": draft}, 400)
                if not draft.strip():
                    return self._json({"ok": False, "error": "draft required"}, 400)
                probe = playwright_probe()
                if not probe.get("ready"):
                    return self._json({
                        "ok": False, "code": "playwright_missing", "draft": draft,
                        "message": "Playwright/chromium 이 설치되지 않았습니다. install_auto.bat 을 실행한 뒤 다시 시도하세요.",
                        "install_file": "install_auto.bat", "install_cmd": probe.get("install_cmd"),
                        "detail": probe.get("error"), "playwright": probe,
                    }, 503)
                auto = None
                if auto_submit:
                    meta = body.get("campaign") or {}
                    camp = {
                        "id": str(meta.get("id") or body.get("id") or url),
                        "title": str(meta.get("title") or body.get("title") or ""),
                        "cost_type": str(meta.get("cost_type") or body.get("cost_type") or ""),
                        "media": meta.get("media") or body.get("media") or [],
                        "place_code": str(meta.get("place_code") or body.get("place_code") or ""),
                        "channel": channel,
                    }
                    ok_auto, code, msg = auto_decide(camp)
                    if not ok_auto:
                        return self._json({"ok": False, "code": code, "message": msg, "draft": draft,
                                           "auto": {"result": code, "submitted": False},
                                           "campaign": camp, "settings": load_auto_settings()})
                    auto = {"submit": True, "campaign": camp, "dialogs": []}
                prev = _prefill_windows.get(channel)
                if prev is not None and not prev.closed and not auto:
                    return self._json({"ok": False, "code": "window_open", "draft": draft,
                                       "message": "이미 %s 채널의 PC 창이 열려 있습니다. 열린 창을 확인하거나 닫은 뒤 다시 시도하세요." % channel,
                                       "window": {"channel": channel, "url": prev.url,
                                                  "result_mode": (prev.result or {}).get("mode")}}, 409)
                win = start_prefill(channel, url, draft, blog_url, auto=auto)
                got = win.ready.wait(70 if auto else 50)
                if not got:
                    return self._json({"ok": True, "code": "pending", "mode": "pending", "draft": draft,
                                       "channel": channel, "session_used": bool(load_session(channel)),
                                       "message": "브라우저 창을 여는 중입니다. PC 화면을 확인하세요."}, 202)
                res = dict(win.result or {})
                res.setdefault("draft", draft)
                res["channel"] = channel
                res["window_open"] = not win.closed
                res["keywords"] = keywords if isinstance(keywords, list) else []
                if "ok" not in res:
                    res["ok"] = False
                if auto:
                    entry = {"at": iso_kst(datetime.now(KST)),
                             "id": (auto.get("campaign") or {}).get("id"),
                             "title": (auto.get("campaign") or {}).get("title") or "",
                             "channel": channel, "url": _safe_url(url),
                             "result": (res.get("auto") or {}).get("result")}
                    try:
                        auto_log_entry(entry)
                    except Exception as e:
                        log("auto log warn: %s" % str(e)[:100])
                    res["recorded"] = entry
                    res["settings"] = load_auto_settings()
                    bump_data_rev(1)   # V1.3: 자동 신청 결과를 관리함·클라우드로 이어 준다
                return self._json(res)
            if path == "/api/update":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                if updater is None:
                    return self._json({"ok": False, "error": "update.py 를 찾을 수 없습니다.",
                                       "detail": str(_UPD_IMPORT_ERROR)}, 500)
                try:
                    res = updater.apply(force=bool(body.get("force")),
                                        timeout_version=15, timeout_zip=240,
                                        dry_run=bool(body.get("dry_run")))
                except Exception as e:
                    return self._json({"ok": False, "error": str(e)[:200]}, 500)
                res["serverVersion"] = APP_VERSION
                if res.get("ok") and res.get("updated") and not res.get("dryRun"):
                    res["restarting"] = True
                    res["message"] = (res.get("message") or "") + " 서버를 자동으로 다시 시작합니다."
                    threading.Timer(1.5, schedule_restart_after_update).start()
                return self._json(res)
            if path == "/api/auto-apply/settings":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                settings = save_auto_settings(body)
                return self._json({"ok": True, "settings": settings,
                                   "server_time": iso_kst(datetime.now(KST))})
            if path == "/api/campaigns/my-status":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                ch = str(body.get("channel") or "all")
                if ch != "all" and ch not in MY_STATUS_SOURCES:
                    return self._json({"ok": False, "error": "unknown channel", "channel": ch}, 400)
                titles = body.get("titles") or []
                if not isinstance(titles, list):
                    titles = []
                res = my_status(ch, titles[:800])
                log("my-status: checked=%s matched=%s" % (res.get("checked"), res.get("total")))
                return self._json(res)
            if path in ("/api/notices/sync", "/api/notices"):
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                ch = str(body.get("channel") or "all")
                try:
                    return self._json(notices(ch, True))
                except ValueError as e:
                    return self._json({"ok": False, "error": str(e)}, 400)
            if path == "/api/dashboard/sync":
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                ch = str(body.get("channel") or "all")
                if ch != "all" and ch not in MY_STATUS_SOURCES:
                    return self._json({"ok": False, "error": "unknown channel", "channel": ch}, 400)
                titles = body.get("titles") or []
                if not isinstance(titles, list):
                    titles = []
                res = dashboard_sync(ch, titles, bool(body.get("refresh", True)))
                log("dashboard-sync: my=%s/notice=%s" % (res["summary"]["my_total"], res["summary"]["notice_total"]))
                return self._json(res)
            if path == "/api/campaigns/live":
                # POST 로도 조회 허용 (일부 브라우저 프리플라이트 회피용)
                if not self._token_ok():
                    return self._json({"ok": False, "error": "token required"}, 401)
                return self._campaigns({k: [str(body.get(k))] for k in body if body.get(k) is not None})
            return self._json({"ok": False, "error": "unknown path", "path": path}, 404)
        except Exception as e:
            log("POST error %s: %s" % (path, e))
            traceback.print_exc()
            return self._json({"ok": False, "error": "server error", "detail": str(e)}, 500)

    # ---- 엔드포인트 구현 ----
    def _health(self):
        cfg = load_config()
        port = cfg.get("port") or 8787
        ips = lan_ips()
        return self._json({
            "ok": True,
            "name": APP_NAME,
            "version": APP_VERSION,
            "server_time": iso_kst(datetime.now(KST)),
            "port": port,
            "lan_urls": ["http://%s:%s/app/" % (ip, port) for ip in ips] + ["http://127.0.0.1:%s/app/" % port],
            "token_required": bool((cfg.get("token") or "").strip()),
            "web_ready": os.path.isfile(os.path.join(WEB_DIR, "index.html")),
            "profile": DEFAULT_PROFILE,
            "channels": [channel_public_meta(c) for c in CHANNELS],
            "live_channels": [c["id"] for c in CHANNELS if c["web"] == "live"],
            "attempt_channels": [c["id"] for c in CHANNELS if c["web"] == "attempt"],
            "manual_channels": [c["id"] for c in CHANNELS if c["web"] in ("login", "app")],
            "browser": playwright_probe(),
            "session_channels": [session_meta(cid) for cid in SESSION_CHANNELS],
            "my_status_channels": [{"id": cid, "name": (src or {}).get("name") or cid,
                                    "render": bool((src or {}).get("render"))}
                                   for cid, src in MY_STATUS_SOURCES.items()],
            "notice_channels": [{"id": cid, "name": (src or {}).get("name") or cid,
                                 "mode": (src or {}).get("mode"), "board": (src or {}).get("board")}
                                for cid, src in NOTICE_SOURCES.items()],
            "media_types": [{"code": c, "label": MEDIA_LABELS[c]} for c in MEDIA_ORDER],
            "firewall_cmd": ("netsh advfirewall firewall add rule name=\"ReviewHunter 8787\" "
                              "dir=in action=allow protocol=TCP localport=8787"),
            "update": {"engine": updater is not None,
                       "version": (updater.local_version() if updater is not None else APP_VERSION),
                       "repo": (updater.REPO if updater is not None else None),
                       "subdir": (updater.SUBDIR if updater is not None else None)},
            "auto_apply": {k: v for k, v in load_auto_settings().items() if k != "log"},
            "cloud": dict(CLOUD_INFO, data_rev=data_rev()),
            "data_rev": data_rev(),
            "profile": {"persistent": True, "dir": "data/pw-profile",
                        "exists": os.path.isdir(PROFILE_DIR)},
        })

    def _campaigns(self, qs):
        def one(k, d=""):
            v = qs.get(k)
            return (v[0] if isinstance(v, list) and v else d)

        channel = one("channel", "all") or "all"
        cost_type = one("cost_type", "all") or "all"
        q = one("q", "")
        refresh = one("refresh", "0") in ("1", "true", "yes")
        try:
            res = collect_all(channel=channel, cost_type=cost_type, q=q, refresh=refresh)
            # 채널 메타 정보 보강
            for r in res["channels"]:
                c = CHANNEL_MAP[r["id"]]
                r["login"] = c.get("login", [])
                r["home"] = c.get("home")
                r["web"] = c["web"]
                if r["id"] in SESSION_CHANNELS:
                    r["session"] = session_meta(r["id"])
            return self._json(res)
        except ValueError as e:
            return self._json({"ok": False, "error": str(e)}, 400)

    def _info_page(self):
        chans = "".join(
            "<li><b>%s</b> · %s · %s</li>" % (
                c["name"],
                {"live": "실시간 수집", "attempt": "수집 시도", "login": "로그인 필요", "app": "앱 전용"}[c["web"]],
                c.get("note", ""))
            for c in CHANNELS)
        html = """<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>리뷰헌터 PRO PC서버</title>
<style>body{font-family:system-ui,-apple-system,'Malgun Gothic',sans-serif;max-width:760px;margin:32px auto;padding:0 16px;line-height:1.6;color:#222}
h1{font-size:22px}code{background:#f2f2f2;padding:2px 6px;border-radius:4px}.ok{color:#0a7f3f;font-weight:700}
ul{padding-left:20px}li{margin:4px 0}</style>
<h1>리뷰헌터 PRO PC서버 <span class="ok">실행중</span></h1>
<p>버전 %s · %s</p>
<p>웹앱 주소: <code>/app/</code> (폰에서는 아래 LAN 주소로 접속)</p>
<ul>%s</ul>
<p>API: <code>/api/health</code> · <code>/api/campaigns/live</code> · <code>/api/draft</code> · <code>/api/state</code> · <code>/api/cloud</code></p>
<p>PC 자동화: <code>/api/browser/status</code> · <code>/api/browser/login</code> · <code>/api/browser/logout</code> · <code>/api/browser/prefill</code> (Playwright 선택 설치)</p>
</html>""" % (APP_VERSION, iso_kst(datetime.now(KST)), chans)
        self._text(html, 200, "text/html; charset=utf-8")


def schedule_restart_after_update():
    """업데이트 적용 후 서버를 다시 시작합니다.
    start.bat 으로 켰으면(RH_SERVER_WRAPPER=1) 종료코드 42로 빠져나가고 start.bat 루프가 다시 켭니다.
    직접 python server.py 로 켰다면 새 프로세스를 띄우고 종료합니다."""
    log("update applied -> restarting server")
    try:
        close_prefill_windows()
    except Exception:
        pass
    if os.environ.get("RH_SERVER_WRAPPER") == "1":
        os._exit(42)
    try:
        kwargs = {"cwd": BASE_DIR, "close_fds": True,
                  "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if os.name == "nt":
            kwargs["creationflags"] = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(list(SERVER_ARGS), **kwargs)
    except Exception as e:
        log("restart spawn failed: %s" % str(e)[:160])
    os._exit(0)


def main():
    ap = argparse.ArgumentParser(description="리뷰헌터 PRO PC 서버")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--host", default="0.0.0.0")
    args = ap.parse_args()

    cfg = load_config()
    port = args.port or cfg.get("port") or 8787
    SERVER_ARGS[:] = [sys.executable, os.path.abspath(__file__),
                      "--host", str(args.host), "--port", str(port)]

    _ensure_data_dir()
    log("%s v%s starting..." % (APP_NAME, APP_VERSION))
    log("bind http://%s:%s" % (args.host, port))
    for u in ["http://%s:%s/app/" % (ip, port) for ip in lan_ips()]:
        log("phone: %s" % u)
    if not os.path.isfile(os.path.join(WEB_DIR, "index.html")):
        log("WARN: web/index.html not found - only API will respond")

    httpd = ThreadingHTTPServer((args.host, port), Handler)
    httpd.daemon_threads = True
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log("stopped")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
