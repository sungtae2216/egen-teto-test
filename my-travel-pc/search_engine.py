"""
MY TRAVEL AI V3.3 — PC 서버 실제 검색 엔진 모듈
=================================================
원칙
- 공개 API(Open-Meteo·OSRM·Nominatim·Overpass·Wikipedia·open.er-api)와
  robots.txt 가 허용하는 페이지만 실제로 읽습니다.
- 자동 접근이 막힌 사이트는 '검색 완료'로 표시하지 않고,
  실패 원인(HTTP 코드·robots 차단·시간 초과·네트워크)과 직접 검색 링크를 함께 돌려줍니다.
- CAPTCHA 우회, 비공식 인증, 로그인 자동화, 요청 제한 우회는 하지 않습니다.
- 가격은 페이지에 실제로 적힌 값만 추출하고, 추출하지 못하면 null 로 둡니다.

모든 함수는 dict 를 돌려주며 공통 키를 가집니다.
  provider, status(ok|blocked|http_error|timeout|network|skipped|mock), note,
  checked_at, url(직접 링크), items(list)
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone
from typing import Any

VERSION = "V3.3"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 MyTravelAI/3.3 (personal, low-rate)"
)
TEST_MODE = os.environ.get("MTA_TEST_MODE", "") == "1"
HTTP_TIMEOUT = float(os.environ.get("MTA_HTTP_TIMEOUT", "12"))
MAX_BYTES = int(os.environ.get("MTA_MAX_BYTES", "900000"))

_nominatim_lock = threading.Lock()
_nominatim_last = [0.0]
_robots_cache: dict[str, tuple[float, urllib.robotparser.RobotFileParser | None]] = {}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _res(provider: str, status: str, note: str = "", url: str = "", items=None, **extra) -> dict:
    d = {
        "provider": provider,
        "status": status,
        "note": note,
        "checked_at": now_iso(),
        "url": url,
        "items": items or [],
    }
    d.update(extra)
    return d


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def http_get(url: str, accept: str = "*/*", timeout: float | None = None) -> tuple[int, str, str]:
    """돌려주는 값: (status, body, final_url). status 0 = 네트워크 오류."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": accept,
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.7",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout or HTTP_TIMEOUT) as r:
            raw = r.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raw = raw[:MAX_BYTES]
            try:
                body = raw.decode(r.headers.get_content_charset() or "utf-8", "replace")
            except Exception:
                body = raw.decode("utf-8", "replace")
            return r.status, body, r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, "", url
    except Exception:
        return 0, "", url


def robots_allowed(url: str) -> tuple[bool, str]:
    """robots.txt 로 허용 여부를 확인합니다. robots 를 못 읽으면 보수적으로 막습니다."""
    p = urllib.parse.urlparse(url)
    root = f"{p.scheme}://{p.netloc}"
    cached = _robots_cache.get(root)
    if cached and time.time() - cached[0] < 3600:
        rp = cached[1]
    else:
        rp = urllib.robotparser.RobotFileParser()
        rp.set_url(root + "/robots.txt")
        try:
            st, body, _ = http_get(root + "/robots.txt", accept="text/plain", timeout=6)
            if st == 200 and body:
                rp.parse(body.splitlines())
            elif st in (401, 403):
                rp.disallow_all = True
            elif st == 404:
                rp.allow_all = True
            else:
                rp = None
        except Exception:
            rp = None
        _robots_cache[root] = (time.time(), rp)
    if rp is None:
        return False, "robots.txt 를 읽지 못해 자동 접근하지 않았습니다(보수적 차단)"
    try:
        ok = rp.can_fetch(UA, url)
    except Exception:
        ok = False
    return ok, "" if ok else "robots.txt 가 이 주소의 자동 접근을 허용하지 않습니다"


# ---------------------------------------------------------------------------
# 공개 API — 실제 호출
# ---------------------------------------------------------------------------
def geocode(place: str) -> dict:
    if TEST_MODE:
        return _res("nominatim", "mock", "테스트 모드의 모의 좌표입니다.", items=[{"name": place, "lat": 33.4996, "lon": 126.5312}])
    q = urllib.parse.urlencode({"q": place, "format": "jsonv2", "limit": 1, "accept-language": "ko"})
    url = f"https://nominatim.openstreetmap.org/search?{q}"
    with _nominatim_lock:  # Nominatim 정책: 초당 1회 이하
        wait = 1.1 - (time.time() - _nominatim_last[0])
        if wait > 0:
            time.sleep(wait)
        st, body, final = http_get(url, accept="application/json")
        _nominatim_last[0] = time.time()
    direct = f"https://www.openstreetmap.org/search?query={urllib.parse.quote(place)}"
    if st == 200:
        try:
            arr = json.loads(body)
            if arr:
                a = arr[0]
                return _res(
                    "nominatim", "ok", "OpenStreetMap Nominatim", direct,
                    items=[{"name": a.get("display_name", place), "lat": float(a.get("lat")),
                            "lon": float(a.get("lon")), "type": a.get("type")}],
                )
        except Exception:
            pass
    # Nominatim 이 막혔거나 결과가 없으면 Open-Meteo 무료 지오코딩으로 한 번 더 시도합니다.
    fb = _geocode_openmeteo(place)
    if fb["items"]:
        # 산·작은 마을이 아니라 도시를 고르기 어려운 이름은 내장 대표 좌표를 우선합니다.
        b = _geocode_builtin(place)
        return b if b["items"] else fb
    b = _geocode_builtin(place)
    if b["items"]:
        return b
    if st == 0:
        return _res("nominatim", "network", "네트워크 오류로 좌표를 받지 못했습니다.", direct)
    if st != 200:
        return _res("nominatim", "http_error", f"Nominatim HTTP {st} · 대체 지오코딩도 실패", direct, http_status=st)
    return _res("nominatim", "ok", "검색 결과 없음", direct)


def _geocode_openmeteo(place: str) -> dict:
    q = urllib.parse.urlencode({"name": place, "count": 5, "language": "ko", "format": "json"})
    url = f"https://geocoding-api.open-meteo.com/v1/search?{q}"
    direct = f"https://geocoding-api.open-meteo.com/v1/search?name={urllib.parse.quote(place)}"
    st, body, _ = http_get(url, accept="application/json", timeout=8)
    if st != 200:
        return _res("open-meteo-geocoding", "http_error" if st else "network", f"HTTP {st}" if st else "네트워크 오류", direct, http_status=st)
    try:
        arr = json.loads(body).get("results") or []
    except Exception:
        return _res("open-meteo-geocoding", "http_error", "응답을 해석하지 못했습니다.", direct)
    if not arr:
        return _res("open-meteo-geocoding", "ok", "검색 결과 없음", direct)
    # 같은 이름의 작은 마을보다 인구가 많은 도시를 고릅니다(대한민국 우선).
    arr = sorted(arr, key=lambda x: ((x.get("country_code") == "KR"), x.get("population") or 0), reverse=True)
    a = arr[0]
    return _res("open-meteo-geocoding", "ok", "Open-Meteo 지오코딩(대체)", direct,
                items=[{"name": ", ".join(x for x in [a.get("name"), a.get("admin1"), a.get("country")] if x),
                        "lat": a.get("latitude"), "lon": a.get("longitude"), "type": "place"}])


# 대표 좌표(행정 중심지) — 외부 지오코딩이 막혔을 때만 쓰는 대체값입니다.
BUILTIN_CITIES = {
    "서울": (37.5665, 126.9780), "부산": (35.1796, 129.0756), "제주": (33.4996, 126.5312),
    "인천": (37.4563, 126.7052), "대구": (35.8714, 128.6014), "대전": (36.3504, 127.3845),
    "광주": (35.1595, 126.8526), "울산": (35.5384, 129.3114), "강릉": (37.7519, 128.8761),
    "여수": (34.7604, 127.6622), "경주": (35.8562, 129.2247), "전주": (35.8242, 127.1480),
    "속초": (38.2070, 128.5918), "춘천": (37.8813, 127.7300), "포항": (36.0190, 129.3435),
    "목포": (34.8118, 126.3922), "통영": (34.8544, 128.4330), "거제": (34.8806, 128.6211),
    "수원": (37.2636, 127.0286), "청주": (36.6424, 127.4890), "군산": (35.9676, 126.7369),
    "오사카": (34.6937, 135.5023), "도쿄": (35.6762, 139.6503), "후쿠오카": (33.5904, 130.4017),
    "삿포로": (43.0618, 141.3545), "다낭": (16.0544, 108.2022), "하노이": (21.0278, 105.8342),
    "호치민": (10.8231, 106.6297), "방콕": (13.7563, 100.5018), "타이베이": (25.0330, 121.5654),
    "홍콩": (22.3193, 114.1694), "싱가포르": (1.3521, 103.8198), "파리": (48.8566, 2.3522),
    "바르셀로나": (41.3874, 2.1686), "시드니": (-33.8688, 151.2093), "호놀룰루": (21.3069, -157.8583),
    "괌": (13.4443, 144.7937), "세부": (10.3157, 123.8854), "발리": (-8.6500, 115.2167),
    "마닐라": (14.5995, 120.9842), "치앙마이": (18.7883, 98.9853),
}


def _geocode_builtin(place: str) -> dict:
    key = re.sub(r"\s+", "", str(place or ""))
    for name, (lat, lon) in BUILTIN_CITIES.items():
        if name in key or key in name:
            return _res("builtin", "ok", "서버 내장 대표 좌표(행정 중심지) — 숙소·식당 위치는 직접 확인 필요",
                        f"https://www.openstreetmap.org/#map=12/{lat}/{lon}",
                        items=[{"name": name, "lat": lat, "lon": lon, "type": "city"}])
    return _res("builtin", "ok", "내장 좌표에 없는 지역입니다.", items=[])


def weather(lat: float, lon: float, days: int = 7) -> dict:
    if TEST_MODE:
        return _res("open-meteo", "mock", "테스트 모드의 모의 예보입니다.", items=[{"date": "2026-12-30", "tmax": 9.0, "tmin": 2.0, "precip": 0.0}])
    q = urllib.parse.urlencode({
        "latitude": lat, "longitude": lon,
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,wind_speed_10m_max",
        "timezone": "Asia/Seoul", "forecast_days": max(1, min(16, days)),
    })
    url = f"https://api.open-meteo.com/v1/forecast?{q}"
    st, body, _ = http_get(url, accept="application/json")
    direct = f"https://open-meteo.com/en/docs#latitude={lat}&longitude={lon}"
    if st != 200:
        return _res("open-meteo", "http_error" if st else "network", f"HTTP {st}" if st else "네트워크 오류", direct, http_status=st)
    try:
        d = json.loads(body)["daily"]
        items = []
        for i, day in enumerate(d.get("time", [])):
            items.append({
                "date": day,
                "tmax": d["temperature_2m_max"][i],
                "tmin": d["temperature_2m_min"][i],
                "precip": d["precipitation_sum"][i],
                "wind": d["wind_speed_10m_max"][i],
            })
        return _res("open-meteo", "ok", "무료 예보(최대 16일)", direct, items=items)
    except Exception:
        return _res("open-meteo", "http_error", "예보 형식을 해석하지 못했습니다.", direct)


def fx(base: str = "KRW") -> dict:
    if TEST_MODE:
        return _res("open.er-api.com", "mock", "테스트 모드의 모의 환율입니다.", items=[{"currency": "USD", "rate": 0.00071}])
    url = f"https://open.er-api.com/v6/latest/{urllib.parse.quote(base)}"
    st, body, _ = http_get(url, accept="application/json")
    direct = "https://www.exchangerate-api.com/"
    if st != 200:
        return _res("open.er-api.com", "http_error" if st else "network", f"HTTP {st}" if st else "네트워크 오류", direct, http_status=st)
    try:
        j = json.loads(body)
        rates = j.get("rates", {})
        pick = {k: rates.get(k) for k in ("USD", "JPY", "EUR", "CNY", "THB", "VND") if rates.get(k)}
        return _res("open.er-api.com", "ok", f"기준 {base} · 갱신 {j.get('time_last_update_utc','미확인')}", direct,
                    items=[{"currency": k, "rate": v} for k, v in pick.items()], updated=j.get("time_last_update_utc"))
    except Exception:
        return _res("open.er-api.com", "http_error", "환율 형식을 해석하지 못했습니다.", direct)


def poi_near(lat: float, lon: float, radius_m: int = 6000, limit: int = 20) -> dict:
    if TEST_MODE:
        return _res("overpass", "mock", "테스트 모드의 모의 장소입니다.", items=[
            {"name": "테스트 관광지", "kind": "attraction", "lat": lat, "lon": lon, "tags": {"tourism": "attraction"}},
            {"name": "테스트 맛집", "kind": "restaurant", "lat": lat, "lon": lon, "tags": {"amenity": "restaurant"}},
        ])
    query = f"""
[out:json][timeout:20];
(
  node(around:{radius_m},{lat},{lon})["tourism"~"attraction|museum|viewpoint"];
  node(around:{radius_m},{lat},{lon})["amenity"~"restaurant|cafe"];
  node(around:{radius_m},{lat},{lon})["tourism"~"hotel|guest_house|motel|apartment"];
);
out body {limit};
""".strip()
    direct = f"https://www.openstreetmap.org/#map=14/{lat}/{lon}"
    # 공개 Overpass 서버는 혼잡할 때 502/504를 돌려줍니다. 무료 공개 인스턴스를 차례로 시도합니다.
    instances = [
        "https://overpass-api.de/api/interpreter",
        "https://overpass.osm.ch/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter",
        "https://overpass.private.coffee/api/interpreter",
    ]
    els: list = []
    last_status, last_note = 0, ""
    for url in instances:
        req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": query}).encode(),
                                     headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=12) as r:
                body = r.read(MAX_BYTES).decode("utf-8", "replace")
                last_status = r.status
            j = json.loads(body)
            els = j.get("elements", [])
            break
        except urllib.error.HTTPError as e:
            last_status = e.code
            last_note = "혼잡" if e.code in (406, 429, 502, 503, 504) else f"HTTP {e.code}"
        except json.JSONDecodeError:
            last_note = "서버 오류 페이지"
        except Exception:
            last_status = 0
            last_note = "네트워크 오류"
        time.sleep(0.8)
    if not els and last_note:
        fb = wiki_geosearch(lat, lon, 10000)
        if fb["items"]:
            fb["note"] = f"Overpass 미응답({last_note}) — 위키백과 지리 검색으로 주변 명소만 대체했습니다(맛집·숙소 제외)."
            return fb
        status = "network" if last_status == 0 else "http_error"
        return _res("overpass", status, f"공개 Overpass 서버에서 장소를 받지 못했습니다({last_note}) — 잠시 후 재시도하거나 지도 링크를 이용하세요.", direct, http_status=last_status)
    items = []
    seen = set()
    for el in els:
        tags = el.get("tags") or {}
        name = tags.get("name") or tags.get("name:ko")
        if not name or name in seen:
            continue
        seen.add(name)
        kind = tags.get("tourism") or tags.get("amenity")
        items.append({
            "name": name,
            "kind": kind,
            "lat": el.get("lat"),
            "lon": el.get("lon"),
            "phone": tags.get("phone"),
            "website": tags.get("website"),
            "opening_hours": tags.get("opening_hours"),
            "addr": " ".join(x for x in [tags.get("addr:city"), tags.get("addr:street"), tags.get("addr:housenumber")] if x),
            "source": "OpenStreetMap (ODbL)",
        })
    return _res("overpass", "ok", f"{len(items)}곳(중복 제거 후)", direct, items=items)


def wiki_geosearch(lat: float, lon: float, radius_m: int = 10000) -> dict:
    """Overpass 가 응답하지 않을 때 주변 명소를 위키백과 지리 검색으로 대체합니다."""
    if TEST_MODE:
        return _res("wikipedia-geosearch", "mock", "테스트 모드", items=[{"name": "테스트 명소", "kind": "attraction", "lat": lat, "lon": lon}])
    q = urllib.parse.urlencode({"action": "query", "list": "geosearch", "gscoord": f"{lat}|{lon}",
                                "gsradius": min(radius_m, 10000), "gslimit": 20, "format": "json"})
    url = f"https://ko.wikipedia.org/w/api.php?{q}"
    st, body, _ = http_get(url, accept="application/json")
    direct = f"https://ko.wikipedia.org/wiki/특수:주변문서?lon={lon}&lat={lat}"
    if st != 200:
        return _res("wikipedia-geosearch", "http_error" if st else "network", f"HTTP {st}" if st else "네트워크 오류", direct, http_status=st)
    try:
        arr = json.loads(body)["query"]["geosearch"]
    except Exception:
        return _res("wikipedia-geosearch", "http_error", "응답을 해석하지 못했습니다.", direct)
    items = [{"name": a.get("title"), "kind": "attraction", "lat": a.get("lat"), "lon": a.get("lon"),
              "distance_m": a.get("dist"), "source": "위키백과 지리 검색"} for a in arr if a.get("title")]
    return _res("wikipedia-geosearch", "ok", f"{len(items)}곳(위키백과 주변 문서)", direct, items=items)


def wiki_summary(title: str, lang: str = "ko") -> dict:
    if TEST_MODE:
        return _res("wikipedia", "mock", "테스트 모드", items=[{"title": title, "summary": "모의 요약"}])
    url = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote(title)}"
    st, body, _ = http_get(url, accept="application/json")
    direct = f"https://{lang}.wikipedia.org/wiki/{urllib.parse.quote(title)}"
    if st != 200:
        return _res("wikipedia", "http_error" if st else "network", f"HTTP {st}" if st else "네트워크 오류", direct, http_status=st)
    try:
        j = json.loads(body)
        return _res("wikipedia", "ok", "위키백과 요약(CC BY-SA)", direct,
                    items=[{"title": j.get("title"), "summary": j.get("extract"), "url": j.get("content_urls", {}).get("desktop", {}).get("page")}])
    except Exception:
        return _res("wikipedia", "http_error", "요약을 해석하지 못했습니다.", direct)


def route(points: list[tuple[float, float]]) -> dict:
    if len(points) < 2:
        return _res("osrm", "skipped", "경유지가 2곳 미만입니다.")
    if TEST_MODE:
        return _res("osrm", "mock", "테스트 모드의 모의 경로입니다.", items=[{"distance_m": 12000, "duration_s": 1500}])
    coords = ";".join(f"{lon},{lat}" for lat, lon in points)
    url = f"https://router.project-osrm.org/route/v1/driving/{coords}?overview=false&steps=false"
    st, body, _ = http_get(url, accept="application/json")
    direct = "https://routing.openstreetmap.de/"
    if st != 200:
        return _res("osrm", "http_error" if st else "network", f"HTTP {st}" if st else "네트워크 오류", direct, http_status=st)
    try:
        j = json.loads(body)
        r = (j.get("routes") or [])[0]
        return _res("osrm", "ok", "OSRM 실제 도로 경로", direct,
                    items=[{"distance_m": r.get("distance"), "duration_s": r.get("duration")}])
    except Exception:
        return _res("osrm", "http_error", "경로를 해석하지 못했습니다.", direct)


# ---------------------------------------------------------------------------
# 판매처·블로그 페이지 — robots 확인 후 실제 읽기
# ---------------------------------------------------------------------------
PRICE_RE = re.compile(r"(?:₩|KRW\s?)?([0-9]{1,3}(?:,[0-9]{3})+|[0-9]{4,7})\s*원")
JSON_PRICE_RE = re.compile(r'"(?:price|lowPrice|highPrice|totalPrice)"\s*:\s*"?([0-9]{3,9}(?:\.[0-9]+)?)"?')
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


def _strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", " ", s or "")


def extract_prices(html: str, kind: str) -> list[int]:
    """페이지에 실제로 적힌 가격만 뽑습니다. 종류별 현실 범위를 벗어난 값은 버립니다."""
    lo, hi = (10_000, 5_000_000) if kind == "flight" else (20_000, 3_000_000)
    out: list[int] = []
    for m in JSON_PRICE_RE.finditer(html):
        try:
            v = int(float(m.group(1)))
        except Exception:
            continue
        if lo <= v <= hi and v not in out:
            out.append(v)
    for m in PRICE_RE.finditer(_strip_tags(html)):
        try:
            v = int(m.group(1).replace(",", ""))
        except Exception:
            continue
        if lo <= v <= hi and v not in out:
            out.append(v)
    return out[:20]


def fetch_page(provider: str, url: str, kind: str, search_url: str) -> dict:
    """robots.txt 를 확인한 뒤 한 번만 읽습니다(과도한 요청 없음)."""
    if TEST_MODE:
        if kind in ("flight", "stay", "activity", "rentcar"):
            return _res(provider, "mock", "테스트 모드의 모의 판매처 응답입니다.", search_url,
                        items=[{"title": f"{provider} 테스트 상품", "price": 189000, "seller": provider, "kind": kind}])
        return _res(provider, "mock", "테스트 모드 — 이 사이트는 상품 가격을 수집하지 않습니다.", search_url, items=[])
    allowed, why = robots_allowed(url)
    if not allowed:
        return _res(provider, "blocked", why, search_url)
    st, body, final = http_get(url, accept="text/html,application/xhtml+xml")
    if st == 0:
        return _res(provider, "network", "페이지에 접속하지 못했습니다(네트워크·차단).", search_url)
    if st in (401, 403, 429):
        return _res(provider, "blocked", f"HTTP {st} — 자동 접근이 제한되어 있습니다.", search_url, http_status=st)
    if st >= 400:
        return _res(provider, "http_error", f"HTTP {st}", search_url, http_status=st)
    title = ""
    m = TITLE_RE.search(body)
    if m:
        title = _strip_tags(m.group(1)).strip()[:160]
    prices = extract_prices(body, kind)
    items = [{"title": title or provider, "price": p, "seller": provider, "url": final,
              "conditionApplied": False} for p in prices[:5]]
    note = ("가격 " + str(len(prices)) + "건 추출 — 판매처 첫 화면 기준이라 입력한 날짜·인원·노선이 적용되지 않았습니다. 예약 전 판매처에서 조건을 직접 확인하세요.") if prices else "페이지는 열렸지만 가격을 추출하지 못했습니다(동적 로딩 가능)"
    return _res(provider, "ok", note, final, items=items)


# ---------------------------------------------------------------------------
# 검색 대상 사이트 목록 (조건별 직접 검색 링크 포함)
# ---------------------------------------------------------------------------
def _q(s: str) -> str:
    return urllib.parse.quote(str(s or ""))


def site_catalog(cond: dict) -> list[dict]:
    dep = cond.get("departure") or "인천"
    dest = cond.get("destination") or ""
    dep_code = cond.get("departureCode") or "ICN"
    dest_code = cond.get("destinationCode") or ""
    start = cond.get("start") or ""
    end = cond.get("end") or ""
    pax = int(cond.get("adults") or 2)
    kids = int(cond.get("children") or 0)
    rooms = int(cond.get("rooms") or 1)
    flight_q = f"{dep} {dest} 항공권 {start} {pax}명".strip()
    stay_q = f"{dest} 숙소 {start} {end} {rooms}실".strip()
    sites = [
        # 항공권
        {"key": "flight-naver", "kind": "flight", "name": "네이버 항공권",
         "url": "https://flight.naver.com/", "search_url": "https://flight.naver.com/",
         "note": "동적 페이지 — 자동 수집 시 가격이 비어 있을 수 있습니다."},
        {"key": "flight-skyscanner", "kind": "flight", "name": "스카이스캐너",
         "url": "https://www.skyscanner.co.kr/", "search_url": "https://www.skyscanner.co.kr/",
         "note": "자동 접근 제한이 잦습니다."},
        {"key": "flight-google", "kind": "flight", "name": "Google 항공권",
         "url": "https://www.google.com/travel/flights", "search_url": "https://www.google.com/travel/flights",
         "note": "동적 페이지 — 직접 검색 링크만 제공합니다."},
        # 숙박
        {"key": "stay-nol", "kind": "stay", "name": "야놀자 · NOL",
         "url": "https://nol.yanolja.com/", "search_url": "https://nol.yanolja.com/"},
        {"key": "stay-yeogi", "kind": "stay", "name": "여기어때",
         "url": "https://www.yeogi.com/", "search_url": "https://www.yeogi.com/"},
        {"key": "stay-agoda", "kind": "stay", "name": "아고다",
         "url": "https://www.agoda.com/", "search_url": "https://www.agoda.com/"},
        {"key": "stay-booking", "kind": "stay", "name": "부킹닷컴",
         "url": "https://www.booking.com/", "search_url": "https://www.booking.com/"},
        {"key": "stay-trip", "kind": "stay", "name": "트립닷컴",
         "url": "https://kr.trip.com/", "search_url": "https://kr.trip.com/"},
        # 블로그·후기
        {"key": "blog-naver", "kind": "blog", "name": "네이버 블로그 검색",
         "url": f"https://search.naver.com/search.naver?where=blog&query={_q(dest + ' 여행 후기')}",
         "search_url": f"https://search.naver.com/search.naver?where=blog&query={_q(dest + ' 여행 후기')}"},
        {"key": "blog-daum", "kind": "blog", "name": "다음 블로그 검색",
         "url": f"https://search.daum.net/search?w=blog&q={_q(dest + ' 여행 후기')}",
         "search_url": f"https://search.daum.net/search?w=blog&q={_q(dest + ' 여행 후기')}"},
        # 공식 관광
        {"key": "tour-visitkorea", "kind": "tour", "name": "한국관광공사 VisitKorea",
         "url": "https://korean.visitkorea.or.kr/", "search_url": "https://korean.visitkorea.or.kr/search/search_list.do?keyword=" + _q(dest)},
        # 지도·경로
        {"key": "map-naver", "kind": "map", "name": "네이버 지도",
         "url": "https://map.naver.com/", "search_url": f"https://map.naver.com/p/search/{_q(dest)}"},
        # 액티비티·렌터카
        {"key": "act-myrealtrip", "kind": "activity", "name": "마이리얼트립",
         "url": "https://www.myrealtrip.com/", "search_url": f"https://www.myrealtrip.com/offers?q={_q(dest)}"},
        {"key": "car-lotte", "kind": "rentcar", "name": "롯데렌터카",
         "url": "https://www.lotterentacar.net/", "search_url": "https://www.lotterentacar.net/"},
    ]
    for s in sites:
        s["condition"] = {
            "departure": dep, "destination": dest, "start": start, "end": end,
            "adults": pax, "children": kids, "rooms": rooms,
            "search_keyword": flight_q if s["kind"] == "flight" else (stay_q if s["kind"] == "stay" else f"{dest} 여행"),
        }
        s["direct_url"] = s["search_price_url"] if "search_price_url" in s else s["search_url"]
    return sites


def build_steps(cond: dict) -> list[dict]:
    """작업 하나가 실제로 거칠 단계 목록. 각 단계는 DB에 저장되어 재부팅 후 이어집니다."""
    steps: list[dict] = []
    dest = str(cond.get("destination") or "").strip()
    any_dest = (not dest) or dest in ("상관없음", "미정", "아무데나", "any")
    steps.append({"key": "geo", "label": "목적지 좌표 확인 (OpenStreetMap Nominatim)",
                  "provider": "nominatim", "network": True, "direct_url": "https://www.openstreetmap.org/"})
    if any_dest:
        steps.append({"key": "candidates", "label": "목적지 후보 목록 구성(가격 비교는 판매처 접근 필요)",
                      "provider": "internal", "network": False, "direct_url": "https://flight.naver.com/"})
    steps.append({"key": "weather", "label": "여행 기간 예보 (Open-Meteo, 무료)",
                  "provider": "open-meteo", "network": True, "direct_url": "https://open-meteo.com/"})
    steps.append({"key": "fx", "label": "환율 (open.er-api.com, 무료)",
                  "provider": "open.er-api.com", "network": True, "direct_url": "https://www.exchangerate-api.com/"})
    steps.append({"key": "poi", "label": "맛집·관광지·숙소 후보 (Overpass, OSM)",
                  "provider": "overpass", "network": True, "direct_url": "https://www.openstreetmap.org/"})
    if cond.get("localAi"):
        steps.append({"key": "ai_local", "label": "로컬 AI(Ollama)로 수집 결과 정리",
                      "provider": "ollama", "network": False, "direct_url": "https://ollama.com/"})
    steps.append({"key": "wiki", "label": "목적지 개요 (위키백과)",
                  "provider": "wikipedia", "network": True, "direct_url": "https://ko.wikipedia.org/"})
    only = cond.get("onlySites") or []
    for s in site_catalog(cond):
        if only and s["key"] not in only:
            continue
        if any_dest and s["kind"] in ("flight", "stay"):
            # 목적지 미정이면 판매처 검색어를 만들 수 없음 — 링크만 남긴다
            steps.append({"key": "skip:" + s["key"], "label": s["name"], "provider": s["key"],
                          "network": False, "kind": s["kind"], "direct_url": s["search_url"],
                          "pre_note": "목적지 미정 — 판매처 검색 조건이 없어 직접 검색 링크만 제공합니다."})
            continue
        steps.append({"key": "site:" + s["key"], "label": s["name"], "provider": s["key"],
                      "network": True, "kind": s["kind"], "direct_url": s["search_url"]})
    steps.append({"key": "dedupe", "label": "수집 결과 중복 제거", "provider": "internal", "network": False})
    steps.append({"key": "budget", "label": "예산 계산(추정·미확인 구분)", "provider": "internal", "network": False})
    return steps


def run_step(step: dict, cond: dict, state: dict) -> dict:
    """단계 하나를 실제로 수행합니다. state 에 좌표·수집 결과를 누적합니다."""
    key = step["key"]
    if key == "geo":
        if cond.get("lat") is not None and cond.get("lon") is not None:
            state["lat"] = float(cond["lat"])
            state["lon"] = float(cond["lon"])
            return {"status": "ok", "note": "앱이 보낸 좌표를 사용했습니다.", "items": [{"lat": state["lat"], "lon": state["lon"], "source": "app"}]}
        dest = cond.get("destination") or ""
        if not dest:
            return {"status": "skipped", "note": "목적지 미정 — 좌표를 확인하지 않습니다."}
        g = geocode(dest)
        if g["items"]:
            state["lat"] = g["items"][0]["lat"]
            state["lon"] = g["items"][0]["lon"]
            return {"status": "ok" if g["status"] != "mock" else "mock", "note": g["items"][0]["name"], "items": g["items"]}
        return {"status": g["status"], "note": g["note"], "items": []}
    if key == "candidates":
        cands = cond.get("candidates") or [
            {"city": "오사카", "code": "KIX", "country": "일본"},
            {"city": "도쿄", "code": "NRT", "country": "일본"},
            {"city": "다낭", "code": "DAD", "country": "베트남"},
            {"city": "방콕", "code": "BKK", "country": "태국"},
            {"city": "제주", "code": "CJU", "country": "대한민국"},
            {"city": "부산", "code": "PUS", "country": "대한민국"},
        ]
        return {"status": "ok", "note": "후보 " + str(len(cands)) + "곳 — 실제 가격 비교는 판매처 접근 허용/제휴 API가 필요합니다.",
                "items": cands}
    if key == "weather":
        if "lat" not in state:
            return {"status": "skipped", "note": "좌표가 없어 예보를 조회하지 않았습니다."}
        w = weather(state["lat"], state["lon"], int(cond.get("days") or 7))
        return {"status": w["status"], "note": w["note"], "items": w["items"]}
    if key == "fx":
        f = fx("KRW")
        state["fx"] = {i["currency"]: i["rate"] for i in f["items"]}
        return {"status": f["status"], "note": f["note"], "items": f["items"]}
    if key == "poi":
        if "lat" not in state:
            return {"status": "skipped", "note": "좌표가 없어 장소를 검색하지 않았습니다."}
        p = poi_near(state["lat"], state["lon"], int(cond.get("radiusM") or 6000))
        state.setdefault("pois", []).extend(p["items"])
        return {"status": p["status"], "note": p["note"], "items": p["items"]}
    if key == "wiki":
        dest = cond.get("destination")
        if not dest:
            return {"status": "skipped", "note": "목적지 미정"}
        w = wiki_summary(dest)
        return {"status": w["status"], "note": w["note"], "items": w["items"]}
    if key.startswith("skip:"):
        return {"status": "skipped", "note": step.get("pre_note", "건너뜀")}
    if key.startswith("site:"):
        site = next((s for s in site_catalog(cond) if s["key"] == key[5:]), None)
        if not site:
            return {"status": "skipped", "note": "사이트 정의를 찾지 못했습니다."}
        r = fetch_page(site["name"], site["url"], site["kind"], site["search_url"])
        deals = []
        for it in r["items"]:
            if it.get("price"):
                deals.append({"kind": site["kind"], "title": it.get("title") or site["name"],
                              "price": it["price"], "seller": site["name"], "url": it.get("url") or site["search_url"]})
        state.setdefault("deals", []).extend(deals)
        return {"status": r["status"], "note": r["note"], "items": r["items"], "http_status": r.get("http_status")}
    if key == "dedupe":
        seen, uniq = set(), []
        for d in state.get("deals", []):
            fp = (d["kind"], d["seller"], d["price"], d["title"][:40])
            if fp in seen:
                continue
            seen.add(fp)
            uniq.append(d)
        removed = len(state.get("deals", [])) - len(uniq)
        state["deals"] = uniq
        return {"status": "ok", "note": f"중복 {removed}건 제거 · 남은 가격 {len(uniq)}건", "items": uniq}
    if key == "budget":
        deals = state.get("deals", [])
        flights = [d["price"] for d in deals if d["kind"] == "flight"]
        stays = [d["price"] for d in deals if d["kind"] == "stay"]
        note = "실제 수집 가격 기준" if (flights or stays) else "수집된 실제 가격이 없어 예산을 확정하지 않습니다(미확인)"
        return {"status": "ok", "note": note, "items": [{
            "flight_min": min(flights) if flights else None,
            "stay_min": min(stays) if stays else None,
            "target_flight": cond.get("targetFlight"),
            "target_stay": cond.get("targetStay"),
            "budget_total": cond.get("budget"),
        }]}
    return {"status": "skipped", "note": "알 수 없는 단계"}


def search_now(kind: str, cond: dict) -> dict:
    """즉시 검색(작업 등록 없이). 앱의 '지금 검색' 버튼이 사용합니다."""
    state: dict[str, Any] = {}
    out = []
    if kind in ("poi", "all"):
        g = geocode(cond.get("destination") or cond.get("query") or "")
        out.append(g)
        for i in g["items"][:1]:
            out.append(poi_near(i["lat"], i["lon"], int(cond.get("radiusM") or 5000)))
    if kind in ("weather", "all") and cond.get("lat") is not None:
        out.append(weather(float(cond["lat"]), float(cond["lon"]), int(cond.get("days") or 7)))
    if kind in ("fx", "all"):
        out.append(fx())
    if kind in ("pages", "all"):
        for s in site_catalog(cond):
            out.append(fetch_page(s["name"], s["url"], s["kind"], s["search_url"]))
    return {"mode": "test" if TEST_MODE else "live", "checked_at": now_iso(), "results": out,
            "note": "각 결과의 status 를 그대로 표시합니다. blocked/http_error 는 '검색 완료'가 아닙니다."}
