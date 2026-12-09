"""
MY TRAVEL AI V3.4 — 24시간 개인 Windows PC 서버 (FastAPI + SQLite)
====================================================================
무료 프로그램만으로 동작하는 개인용 백엔드입니다.

  · 동기화   : 아이폰(PWA) ↔ PC (여행·일정·가계부·설정, 키별 최신값 + 삭제 표시)
  · 검색     : 실제 공개 API·허용된 페이지만 읽고, 막힌 사이트는 이유와 직접 링크 반환
  · 작업 큐  : 24시간 특가 감시. 단계별로 DB에 저장되어 재부팅 후 이어서 실행
  · 가격 감시: 페이지에서 실제로 읽은 가격만 기록, 목표가·하락 시 알림(중복 방지)
  · AI       : 로컬 Ollama 호출, OpenAI 개인 프록시(서버 측 키·예산 차단)
  · 백업     : 매일 SQLite + JSON, 무결성 검사, 복원 시 원본 보존

실행:  python server.py            (기본 127.0.0.1:8787)
       python server.py --init-db  (DB만 초기화)
       python server.py --status   (실행 중 서버 상태 확인)
       python server.py --stop     (실행 중 서버 종료 요청)
"""
from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

import search_engine

APP_NAME = "MY TRAVEL AI PC Server"
APP_VERSION = "V3.4.1"
BUILD_DATE = "2026-12-09"
API_VERSION = "1"
SCHEMA_VERSION = 3

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
BACKUP_DIR = BASE_DIR / "backups"
LOG_DIR = BASE_DIR / "logs"

# GitHub 기반 자동 업데이트 (표준 라이브러리 전용 update.py)
try:
    import update as updater
except Exception as _upd_err:  # update.py 가 없어도 검색·동기화는 그대로 동작
    updater = None
    _UPD_IMPORT_ERROR = _upd_err
else:
    _UPD_IMPORT_ERROR = None


# ---------------------------------------------------------------------------
# 설정 (.env 파일 + 환경변수)
# ---------------------------------------------------------------------------
def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        os.environ.setdefault(k, v)


load_dotenv(BASE_DIR / ".env")


def _env(k: str, d: str = "") -> str:
    return str(os.environ.get(k, d)).strip()


class Settings:
    def __init__(self) -> None:
        self.host = _env("MTA_HOST", "127.0.0.1")
        self.port = int(_env("MTA_PORT", "8787") or 8787)
        self.token = _env("MTA_TOKEN", "")
        self.db_path = Path(_env("MTA_DB", str(DATA_DIR / "travel_data.db")))
        self.backup_dir = Path(_env("MTA_BACKUP_DIR", str(BACKUP_DIR)))
        self.log_dir = Path(_env("MTA_LOG_DIR", str(LOG_DIR)))
        self.backup_keep = int(_env("MTA_BACKUP_KEEP", "14") or 14)
        self.backup_hour = int(_env("MTA_BACKUP_HOUR", "4") or 4)
        self.ollama_url = _env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
        self.ollama_model = _env("OLLAMA_MODEL", "")
        self.openai_key = _env("OPENAI_API_KEY", "")
        self.openai_month_krw = float(_env("MTA_OPENAI_MONTH_KRW", "10000") or 10000)
        self.openai_usd_krw = float(_env("MTA_USD_KRW", "1400") or 1400)
        self.allow_client_key = _env("MTA_ALLOW_CLIENT_KEY", "1") == "1"
        self.test_mode = _env("MTA_TEST_MODE", "") == "1"
        self.worker_enabled = _env("MTA_DISABLE_WORKER", "") != "1"
        self.step_delay = float(_env("MTA_STEP_DELAY", "1.2") or 1.2)
        self.job_max_seconds = int(_env("MTA_JOB_MAX_SECONDS", "1800") or 1800)
        self.cors_origins = [o.strip() for o in _env("MTA_CORS_ORIGINS", "*").split(",") if o.strip()] or ["*"]
        self.allow_admin = _env("MTA_ALLOW_ADMIN", "1") == "1"

    @property
    def db(self) -> Path:
        return self.db_path


S = Settings()
STARTED_AT = time.time()
STOP_REQUESTED = {"reason": None, "code": 0}
_uvicorn_server = None
_job_lock = threading.Lock()
_active_job = {"id": None}
_last_backup = {"at": None, "file": None}


# ---------------------------------------------------------------------------
# 로그
# ---------------------------------------------------------------------------
def setup_logging() -> logging.Logger:
    S.log_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("mta")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fh = RotatingFileHandler(S.log_dir / "server.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


log = setup_logging()


# ---------------------------------------------------------------------------
# DB
# ---------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS kv (
  key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at INTEGER NOT NULL,
  device TEXT, deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, type TEXT NOT NULL, trip_id TEXT, title TEXT,
  conditions TEXT NOT NULL, status TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 5,
  cycle_minutes INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL,
  started_at INTEGER, finished_at INTEGER, next_run_at INTEGER, error TEXT,
  progress TEXT, ai_log TEXT
);
CREATE TABLE IF NOT EXISTS job_steps (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, seq INTEGER NOT NULL,
  key TEXT NOT NULL, label TEXT, provider TEXT, kind TEXT, direct_url TEXT,
  status TEXT NOT NULL DEFAULT 'pending', started_at INTEGER, finished_at INTEGER,
  ms INTEGER, http_status INTEGER, note TEXT, items TEXT
);
CREATE INDEX IF NOT EXISTS idx_steps_job ON job_steps(job_id, seq);
CREATE TABLE IF NOT EXISTS deals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, kind TEXT, title TEXT, price INTEGER,
  seller TEXT, url TEXT, observed_at INTEGER, condition TEXT, fingerprint TEXT
);
CREATE INDEX IF NOT EXISTS idx_deals_kind ON deals(kind, observed_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_deals_fp ON deals(fingerprint);
CREATE TABLE IF NOT EXISTS watches (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, url TEXT,
  target_price INTEGER, condition TEXT, active INTEGER NOT NULL DEFAULT 1, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS price_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT, watch_id TEXT NOT NULL, price INTEGER NOT NULL,
  source TEXT, observed_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT, url TEXT,
  fingerprint TEXT UNIQUE, created_at INTEGER NOT NULL, read_at INTEGER
);
CREATE TABLE IF NOT EXISTS api_usage (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, provider TEXT, model TEXT,
  usd REAL, krw REAL, note TEXT
);
CREATE TABLE IF NOT EXISTS errors (
  id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, endpoint TEXT, message TEXT
);
CREATE TABLE IF NOT EXISTS search_cache (
  fingerprint TEXT PRIMARY KEY, payload TEXT, created_at INTEGER NOT NULL, ttl INTEGER NOT NULL
);
"""


def _connect() -> sqlite3.Connection:
    S.db.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(S.db), timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA foreign_keys=ON")
    return c


@contextmanager
def db():
    c = _connect()
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init_db() -> None:
    S.backup_dir.mkdir(parents=True, exist_ok=True)
    S.log_dir.mkdir(parents=True, exist_ok=True)
    with db() as c:
        c.executescript(SCHEMA)
        # 재부팅·비정상 종료 후 작업 복구: running → queued, running 단계 → pending
        c.execute("UPDATE jobs SET status='queued' WHERE status='running'")
        c.execute("UPDATE job_steps SET status='pending' WHERE status='running'")
    log.info("DB 준비 완료: %s", S.db)


def db_size() -> int:
    try:
        total = S.db.stat().st_size
        for suf in ("-wal", "-shm"):
            p = Path(str(S.db) + suf)
            if p.exists():
                total += p.stat().st_size
        return total
    except Exception:
        return 0


def log_error(endpoint: str, message: str) -> None:
    try:
        with db() as c:
            c.execute("INSERT INTO errors(at, endpoint, message) VALUES(?,?,?)", (int(time.time() * 1000), endpoint, message[:800]))
            c.execute("DELETE FROM errors WHERE id NOT IN (SELECT id FROM errors ORDER BY id DESC LIMIT 200)")
    except Exception:
        pass
    log.error("%s %s", endpoint, message[:300])


# ---------------------------------------------------------------------------
# 인증 · 공통
# ---------------------------------------------------------------------------
def _token_ok(request: Request, x_mta_token: str | None, authorization: str | None) -> bool:
    if not S.token:
        return True
    given = (x_mta_token or "").strip()
    if not given and authorization and authorization.lower().startswith("bearer "):
        given = authorization[7:].strip()
    import hmac
    return hmac.compare_digest(given, S.token)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "-"


def lan_ips() -> list[str]:
    """폰에서 접속할 때 쓸 이 PC의 LAN 아이피 (실패하면 빈 목록)."""
    ips: list[str] = []
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        s.connect(("8.8.8.8", 80))
        ips.append(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            ip = info[4][0]
            if ":" not in ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except Exception:
        pass
    return ips


def require_auth(request: Request, x_mta_token: str | None = None, authorization: str | None = None) -> None:
    if not _token_ok(request, x_mta_token, authorization):
        log.warning("인증 실패 %s %s", _client_ip(request), request.url.path)
        raise HTTPException(status_code=401, detail="인증 토큰이 필요합니다. 앱 설정의 서버 토큰과 .env 의 MTA_TOKEN 이 같아야 합니다.")


# ---------------------------------------------------------------------------
# 동기화
# ---------------------------------------------------------------------------
SECRET_KEYS = {"mta:ai:key", "mta:srv:token", "mta:srv:token_test"}


def sync_push(body: dict) -> dict:
    device = str(body.get("deviceId") or "unknown")[:80]
    items = body.get("items") or []
    deleted = body.get("deleted") or []
    if not isinstance(items, list) or not isinstance(deleted, list):
        raise HTTPException(status_code=400, detail="items/deleted 는 배열이어야 합니다.")
    if len(items) > 5000:
        raise HTTPException(status_code=413, detail="한 번에 보낼 수 있는 항목은 5,000개까지입니다.")
    accepted, conflicts, refused = [], [], []
    now_ms = int(time.time() * 1000)
    with db() as c:
        for it in items:
            key = str(it.get("key") or "")
            if not key.startswith("mta:"):
                refused.append({"key": key, "reason": "mta: 로 시작하는 키만 동기화합니다"})
                continue
            if key in SECRET_KEYS:
                refused.append({"key": key, "reason": "비밀 키는 동기화·백업하지 않습니다"})
                continue
            raw = json.dumps(it.get("value"), ensure_ascii=False)
            if len(raw.encode("utf-8")) > 1_500_000:
                refused.append({"key": key, "reason": "항목이 너무 큽니다(1.5MB 초과)"})
                continue
            ts = int(it.get("updatedAt") or now_ms)
            row = c.execute("SELECT value, updated_at, deleted FROM kv WHERE key=?", (key,)).fetchone()
            if row and row["updated_at"] > ts:
                conflicts.append({
                    "key": key, "serverUpdatedAt": row["updated_at"], "clientUpdatedAt": ts,
                    "serverValue": None if row["deleted"] else json.loads(row["value"]),
                    "serverDeleted": bool(row["deleted"]),
                })
                continue
            c.execute(
                "INSERT INTO kv(key, value, updated_at, device, deleted) VALUES(?,?,?,?,0) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, device=excluded.device, deleted=0",
                (key, raw, ts, device),
            )
            accepted.append({"key": key, "updatedAt": ts})
        for d in deleted:
            key = str(d.get("key") or "")
            if not key.startswith("mta:") or key in SECRET_KEYS:
                refused.append({"key": key, "reason": "삭제 표시할 수 없는 키입니다"})
                continue
            ts = int(d.get("updatedAt") or now_ms)
            row = c.execute("SELECT updated_at FROM kv WHERE key=?", (key,)).fetchone()
            if row and row["updated_at"] > ts:
                conflicts.append({"key": key, "serverUpdatedAt": row["updated_at"], "clientUpdatedAt": ts})
                continue
            c.execute(
                "INSERT INTO kv(key, value, updated_at, device, deleted) VALUES(?,?,?,?,1) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, device=excluded.device, deleted=1",
                (key, "null", ts, device),
            )
            accepted.append({"key": key, "updatedAt": ts, "deleted": True})
        total = c.execute("SELECT COUNT(*) n FROM kv WHERE deleted=0").fetchone()["n"]
    return {"ok": True, "serverTime": now_ms, "deviceId": device, "accepted": accepted,
            "conflicts": conflicts, "refused": refused, "serverKeys": total}


def sync_pull(since: int, limit: int = 5000) -> dict:
    now_ms = int(time.time() * 1000)
    with db() as c:
        rows = c.execute(
            "SELECT key, value, updated_at, deleted FROM kv WHERE updated_at > ? ORDER BY updated_at ASC LIMIT ?",
            (int(since or 0), limit),
        ).fetchall()
    items, deleted = [], []
    for r in rows:
        if r["deleted"]:
            deleted.append({"key": r["key"], "updatedAt": r["updated_at"]})
        else:
            try:
                items.append({"key": r["key"], "value": json.loads(r["value"]), "updatedAt": r["updated_at"]})
            except Exception:
                continue
    return {"ok": True, "serverTime": now_ms, "since": since, "items": items,
            "deleted": deleted, "hasMore": len(rows) >= limit}


# ---------------------------------------------------------------------------
# 작업 큐
# ---------------------------------------------------------------------------
def _progress(job_id: str) -> dict:
    with db() as c:
        steps = c.execute("SELECT * FROM job_steps WHERE job_id=? ORDER BY seq", (job_id,)).fetchall()
        deals = c.execute("SELECT kind, COUNT(*) n FROM deals WHERE job_id=? GROUP BY kind", (job_id,)).fetchall()
    total = len(steps) or 1
    cnt = {"ok": 0, "mock": 0, "skipped": 0, "blocked": 0, "failed": 0, "pending": 0, "running": 0}
    current = None
    for s in steps:
        st = s["status"]
        if st in ("http_error", "network", "timeout"):
            cnt["failed"] += 1
        elif st in cnt:
            cnt[st] += 1
        if st == "running":
            current = s["label"]
    done = cnt["ok"] + cnt["mock"]
    finished = done + cnt["skipped"] + cnt["blocked"] + cnt["failed"]
    pct = min(100, round(finished / total * 100))
    dk = {d["kind"]: d["n"] for d in deals}
    return {
        "totalSteps": total, "doneSteps": done, "skippedSteps": cnt["skipped"],
        "blockedSteps": cnt["blocked"], "failedSteps": cnt["failed"], "pendingSteps": cnt["pending"] + cnt["running"],
        "percent": pct, "currentSite": current,
        "collectedFlights": dk.get("flight", 0), "collectedStays": dk.get("stay", 0),
        "analyzedBlogs": sum(1 for s in steps if s["kind"] == "blog" and s["status"] == "ok"),
        "analyzedReviews": 0, "deduped": 0,
        "currentAi": None, "aiSwitches": [],
        "mapStatus": next((s["status"] for s in steps if s["provider"] == "overpass"), None),
        "budgetStatus": next((s["status"] for s in steps if s["key"] == "budget"), None),
    }


def create_job(body: dict) -> dict:
    typ = str(body.get("type") or "deal-watch")
    if typ not in ("deal-watch", "search"):
        raise HTTPException(status_code=400, detail="type 은 deal-watch 또는 search 입니다.")
    cond = body.get("conditions") or {}
    if not isinstance(cond, dict):
        raise HTTPException(status_code=400, detail="conditions 는 객체여야 합니다.")
    dest = str(cond.get("destination") or "").strip()
    if typ == "deal-watch" and not dest and not cond.get("anyDestination"):
        raise HTTPException(status_code=400, detail="목적지를 입력하거나 '목적지 상관없음'을 선택해 주세요.")
    if cond.get("start") and cond.get("end") and str(cond["end"]) < str(cond["start"]):
        raise HTTPException(status_code=400, detail="귀국일이 출발일보다 빠릅니다.")
    jid = "job_" + uuid.uuid4().hex[:12]
    now = int(time.time() * 1000)
    steps = search_engine.build_steps(cond)
    title = str(body.get("title") or (f"{dest or '목적지 미정'} 특가 감시"))
    cycle = max(0, int(body.get("cycleMinutes") or 0))
    with db() as c:
        c.execute(
            "INSERT INTO jobs(id,type,trip_id,title,conditions,status,priority,cycle_minutes,created_at,progress,ai_log) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (jid, typ, body.get("tripId"), title, json.dumps(cond, ensure_ascii=False), "queued",
             int(body.get("priority") or 5), cycle, now, json.dumps({}), json.dumps([])),
        )
        for i, st in enumerate(steps):
            c.execute(
                "INSERT INTO job_steps(job_id,seq,key,label,provider,kind,direct_url,status) VALUES(?,?,?,?,?,?,?,?)",
                (jid, i, st["key"], st.get("label"), st.get("provider"), st.get("kind"), st.get("direct_url"), "pending"),
            )
    log.info("작업 등록 %s (%s, 단계 %d)", jid, title, len(steps))
    return {"ok": True, "id": jid, "steps": len(steps), "status": "queued"}


def list_jobs(status: str | None = None) -> dict:
    q = "SELECT * FROM jobs"
    args: tuple = ()
    if status:
        q += " WHERE status=?"
        args = (status,)
    q += " ORDER BY created_at DESC LIMIT 200"
    with db() as c:
        rows = c.execute(q, args).fetchall()
    items = []
    for r in rows:
        p = _progress(r["id"])
        prog = json.loads(r["progress"] or "{}")
        p.update(prog)
        p["aiSwitches"] = json.loads(r["ai_log"] or "[]")
        items.append({
            "id": r["id"], "type": r["type"], "tripId": r["trip_id"], "title": r["title"],
            "status": r["status"], "priority": r["priority"], "cycleMinutes": r["cycle_minutes"],
            "createdAt": r["created_at"], "startedAt": r["started_at"], "finishedAt": r["finished_at"],
            "nextRunAt": r["next_run_at"], "error": r["error"],
            "conditions": json.loads(r["conditions"]), "progress": p,
        })
    return {"ok": True, "items": items, "count": len(items)}


def job_detail(job_id: str) -> dict:
    with db() as c:
        j = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not j:
            raise HTTPException(status_code=404, detail="작업을 찾지 못했습니다.")
        steps = c.execute("SELECT * FROM job_steps WHERE job_id=? ORDER BY seq", (job_id,)).fetchall()
        deals = c.execute("SELECT * FROM deals WHERE job_id=? ORDER BY price ASC LIMIT 100", (job_id,)).fetchall()
    return {
        "ok": True,
        "job": {"id": j["id"], "type": j["type"], "title": j["title"], "status": j["status"],
                "priority": j["priority"], "cycleMinutes": j["cycle_minutes"],
                "createdAt": j["created_at"], "startedAt": j["started_at"], "finishedAt": j["finished_at"],
                "nextRunAt": j["next_run_at"], "error": j["error"],
                "conditions": json.loads(j["conditions"]), "progress": _progress(job_id)},
        "steps": [{"seq": s["seq"], "key": s["key"], "label": s["label"], "provider": s["provider"],
                   "kind": s["kind"], "status": s["status"], "httpStatus": s["http_status"],
                   "ms": s["ms"], "note": s["note"], "directUrl": s["direct_url"],
                   "items": json.loads(s["items"] or "[]")} for s in steps],
        "deals": [dict(d) for d in deals],
    }


def job_action(job_id: str, action: str, value: Any = None) -> dict:
    now = int(time.time() * 1000)
    with db() as c:
        j = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not j:
            raise HTTPException(status_code=404, detail="작업을 찾지 못했습니다.")
        if action == "pause":
            if j["status"] not in ("queued", "running"):
                raise HTTPException(status_code=409, detail=f"'{j['status']}' 상태에서는 일시정지할 수 없습니다.")
            c.execute("UPDATE jobs SET status='paused' WHERE id=?", (job_id,))
        elif action == "resume":
            if j["status"] not in ("paused",):
                raise HTTPException(status_code=409, detail="일시정지된 작업만 재개할 수 있습니다.")
            c.execute("UPDATE jobs SET status='queued', error=NULL WHERE id=?", (job_id,))
        elif action == "cancel":
            if j["status"] in ("done", "canceled"):
                raise HTTPException(status_code=409, detail="이미 끝난 작업입니다.")
            c.execute("UPDATE jobs SET status='canceled', finished_at=? WHERE id=?", (now, job_id))
        elif action in ("retry", "retry_failed"):
            if action == "retry_failed":
                c.execute("UPDATE job_steps SET status='pending', note=NULL, http_status=NULL WHERE job_id=? AND status IN ('http_error','network','timeout','blocked')", (job_id,))
            else:
                c.execute("UPDATE job_steps SET status='pending', note=NULL, http_status=NULL, started_at=NULL, finished_at=NULL, ms=NULL WHERE job_id=?", (job_id,))
            left = c.execute("SELECT COUNT(*) n FROM job_steps WHERE job_id=? AND status!='pending'", (job_id,)).fetchone()["n"]
            if not left:
                c.execute("UPDATE job_steps SET status='pending' WHERE job_id=?", (job_id,))
            c.execute("UPDATE jobs SET status='queued', error=NULL, finished_at=NULL WHERE id=?", (job_id,))
        elif action == "priority":
            try:
                pr = int(value)
            except Exception:
                raise HTTPException(status_code=400, detail="우선순위는 숫자입니다.")
            c.execute("UPDATE jobs SET priority=? WHERE id=?", (max(1, min(9, pr)), job_id))
        elif action == "interval":
            try:
                cm = max(0, int(value))
            except Exception:
                raise HTTPException(status_code=400, detail="주기는 분 단위 숫자입니다.")
            c.execute("UPDATE jobs SET cycle_minutes=?, next_run_at=? WHERE id=?", (cm, (now + cm * 60000) if cm else None, job_id))
        else:
            raise HTTPException(status_code=400, detail="알 수 없는 action 입니다.")
    return {"ok": True, "id": job_id, "status": _job_status(job_id)}


def _job_status(job_id: str) -> str:
    with db() as c:
        r = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()
    return r["status"] if r else "missing"


def _alert(kind: str, title: str, body: str, url: str, fingerprint: str, conn: sqlite3.Connection | None = None) -> bool:
    def _insert(c: sqlite3.Connection) -> bool:
        try:
            c.execute(
                "INSERT INTO alerts(id,kind,title,body,url,fingerprint,created_at) VALUES(?,?,?,?,?,?,?)",
                ("al_" + uuid.uuid4().hex[:10], kind, title[:200], body[:2000], url, fingerprint, int(time.time() * 1000)),
            )
            return True
        except sqlite3.IntegrityError:
            return False
    if conn is not None:
        return _insert(conn)
    with db() as c:
        return _insert(c)


def process_job(job_id: str) -> None:
    """작업 하나를 단계별로 실행합니다. 각 단계 결과는 즉시 DB에 저장됩니다."""
    with _job_lock:
        _active_job["id"] = job_id
    try:
        with db() as c:
            j = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if not j or j["status"] != "queued":
                return
            c.execute("UPDATE jobs SET status='running', started_at=? WHERE id=?", (int(time.time() * 1000), job_id))
        cond = json.loads(j["conditions"])
        state: dict[str, Any] = {}
        ai_log: list = []
        deadline = time.time() + S.job_max_seconds

        while True:
            with db() as c:
                cur = c.execute("SELECT status FROM jobs WHERE id=?", (job_id,)).fetchone()["status"]
            if cur != "running":
                log.info("작업 %s 중단(%s)", job_id, cur)
                return
            if time.time() > deadline:
                with db() as c:
                    c.execute("UPDATE jobs SET status='paused', error='시간 한도 초과 — 재개하면 이어서 실행합니다' WHERE id=?", (job_id,))
                return
            with db() as c:
                step = c.execute("SELECT * FROM job_steps WHERE job_id=? AND status='pending' ORDER BY seq LIMIT 1", (job_id,)).fetchone()
            if not step:
                break
            key = step["key"]
            with db() as c:
                c.execute("UPDATE job_steps SET status='running', started_at=? WHERE id=?", (int(time.time() * 1000), step["id"]))
            t0 = time.time()
            sd = {"key": key, "label": step["label"], "provider": step["provider"],
                  "kind": step["kind"], "direct_url": step["direct_url"] or ""}
            if S.test_mode and key in (cond.get("simulateFail") or []):
                out = {"status": "http_error", "note": "테스트 모드에서 실패를 흉내낸 단계입니다(모의).", "items": [], "http_status": 503}
            elif key == "ai_local":
                out = _job_ai_step(cond, state, ai_log)
            else:
                try:
                    out = search_engine.run_step(sd, cond, state)
                except Exception as e:  # 단계 하나 실패가 작업 전체를 죽이지 않게
                    out = {"status": "network", "note": "단계 실행 중 오류: " + str(e)[:200], "items": []}
                    log_error("job/" + job_id, f"{key}: {e}")
            ms = int((time.time() - t0) * 1000)
            with db() as c:
                c.execute(
                    "UPDATE job_steps SET status=?, finished_at=?, ms=?, http_status=?, note=?, items=? WHERE id=?",
                    (out.get("status", "ok"), int(time.time() * 1000), ms, out.get("http_status"),
                     str(out.get("note") or "")[:1000], json.dumps(out.get("items") or [], ensure_ascii=False)[:400000], step["id"]),
                )
                # 가격은 중복 제거 단계의 결과만 저장합니다(같은 페이지의 같은 가격을 두 번 넣지 않음).
                if key == "dedupe":
                    for d in (out.get("items") or []):
                        if isinstance(d, dict) and d.get("price"):
                            kind = d.get("kind") or step["kind"]
                            if kind not in ("flight", "stay", "activity", "rentcar"):
                                continue  # 블로그·지도·관광안내 페이지의 금액은 상품 가격이 아니므로 저장하지 않음
                            fp = f"{job_id}|{kind}|{d.get('seller')}|{d.get('price')}|{str(d.get('title'))[:40]}"
                            c.execute("INSERT OR IGNORE INTO deals(job_id,kind,title,price,seller,url,observed_at,condition,fingerprint) VALUES(?,?,?,?,?,?,?,?,?)",
                                      (job_id, kind, str(d.get("title"))[:200], int(d["price"]), d.get("seller"),
                                       d.get("url"), int(time.time() * 1000), json.dumps(cond, ensure_ascii=False)[:1000], fp))
                prog = _progress(job_id)
                if key == "dedupe":
                    m = search_engine.re.search(r"중복 (\d+)건", str(out.get("note") or ""))
                    prog["deduped"] = int(m.group(1)) if m else 0
                prog["aiSwitches"] = ai_log
                c.execute("UPDATE jobs SET progress=?, ai_log=? WHERE id=?", (json.dumps(prog, ensure_ascii=False), json.dumps(ai_log, ensure_ascii=False), job_id))
            # 감시 상품 비교는 쓰기 트랜잭션이 끝난 뒤 별도 연결로 처리합니다(잠금 방지).
            if key == "dedupe":
                for d in (out.get("items") or []):
                    if isinstance(d, dict) and d.get("price"):
                        _match_watch(int(d["price"]), d.get("kind") or step["kind"], d.get("seller"), d.get("url"))
            if step["provider"] not in ("internal", None):
                time.sleep(max(0.0, S.step_delay))
        with db() as c:
            row = c.execute("SELECT cycle_minutes, conditions, title FROM jobs WHERE id=?", (job_id,)).fetchone()
            finished = int(time.time() * 1000)
            if row["cycle_minutes"]:
                c.execute("UPDATE jobs SET status='scheduled', finished_at=?, next_run_at=? WHERE id=?",
                          (finished, finished + row["cycle_minutes"] * 60000, job_id))
            else:
                c.execute("UPDATE jobs SET status='done', finished_at=? WHERE id=?", (finished, job_id))
            c.execute("UPDATE jobs SET progress=? WHERE id=?", (json.dumps(_progress(job_id), ensure_ascii=False), job_id))
        _job_notifications(job_id)
        log.info("작업 완료 %s", job_id)
    except Exception as e:
        log_error("job/" + job_id, str(e))
        with db() as c:
            c.execute("UPDATE jobs SET status='paused', error=? WHERE id=? AND status!='canceled'", (str(e)[:500], job_id))
    finally:
        _active_job["id"] = None


def _job_ai_step(cond: dict, state: dict, ai_log: list) -> dict:
    if not cond.get("localAi"):
        return {"status": "skipped", "note": "로컬 AI 사용이 꺼져 있어 이 단계를 건너뜁니다."}
    st = ollama_status(timeout=3)
    if not st["reachable"]:
        ai_log.append({"at": int(time.time() * 1000), "to": "자체 정리", "reason": "Ollama 미연결: " + st["note"]})
        return {"status": "skipped", "note": "Ollama가 실행 중이 아닙니다 — 로컬 AI 없이 수집 결과만 저장합니다."}
    if state.get("ai_used"):
        ai_log.append({"at": int(time.time() * 1000), "to": "건너뜀", "reason": "이미 AI 분석을 마쳤습니다(반복 호출 방지)"})
        return {"status": "skipped", "note": "이미 분석 완료"}
    model = S.ollama_model or (st["models"][0] if st["models"] else "")
    if not model:
        return {"status": "skipped", "note": "설치된 Ollama 모델이 없습니다."}
    pois = state.get("pois", [])[:15]
    prompt = ("다음 여행 후보 장소 목록을 중복 없이 분류하고, 각 장소를 한 줄로 요약해줘. "
              "확인되지 않은 가격·평점은 만들지 말고 '미확인'으로 표시해.\n" + json.dumps(pois, ensure_ascii=False)[:6000])
    out = ollama_generate(model, prompt, timeout=180)
    if not out.get("ok"):
        ai_log.append({"at": int(time.time() * 1000), "to": "자체 정리", "reason": out.get("detail", "호출 실패")})
        return {"status": "network", "note": "로컬 AI 호출 실패 — 수집 결과는 그대로 저장했습니다.", "items": []}
    state["ai_used"] = True
    ai_log.append({"at": int(time.time() * 1000), "to": f"Ollama {model}", "reason": "로컬 요약 성공"})
    return {"status": "ok", "note": f"Ollama {model} 요약 완료", "items": [{"model": model, "summary": out.get("response", "")[:4000]}]}


def _match_watch(price: int, kind: str | None, seller: str | None, url: str | None) -> None:
    with db() as c:
        rows = c.execute("SELECT * FROM watches WHERE active=1 AND kind=?", (kind,)).fetchall()
        for w in rows:
            c.execute("INSERT INTO price_history(watch_id,price,source,observed_at) VALUES(?,?,?,?)",
                      (w["id"], price, seller or "", int(time.time() * 1000)))
            hist = c.execute("SELECT MIN(price) mn, COUNT(*) n FROM price_history WHERE watch_id=?", (w["id"],)).fetchone()
            if w["target_price"] and price <= int(w["target_price"]):
                _alert("target", f"목표가 도달 · {w['title']}",
                       f"{seller or '판매처'}에서 {price:,}원 — 목표가 {int(w['target_price']):,}원 이하입니다.",
                       url or w["url"] or "", f"target|{w['id']}|{price // 1000}", c)
            elif hist["n"] > 1 and hist["mn"] and price <= hist["mn"]:
                _alert("drop", f"가격 하락 · {w['title']}",
                       f"{seller or '판매처'} {price:,}원 — 추적 중 최저가입니다.",
                       url or w["url"] or "", f"drop|{w['id']}|{price // 1000}", c)


def _job_notifications(job_id: str) -> None:
    with db() as c:
        j = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not j:
            return
        cond = json.loads(j["conditions"])
        best = c.execute("SELECT kind, MIN(price) p FROM deals WHERE job_id=? AND kind IN ('flight','stay') GROUP BY kind", (job_id,)).fetchall()
    if not best:
        _alert("job", f"작업 완료 · {j['title']}",
               "판매처 페이지에서 실제 가격을 읽지 못했습니다. 화면의 '접근 제한' 사유와 직접 검색 링크를 확인하세요.",
               "", f"job|{job_id}")
        return
    parts = []
    for b in best:
        parts.append(f"{'항공권' if b['kind']=='flight' else '숙소' if b['kind']=='stay' else b['kind']} 최저 {b['p']:,}원")
        target = cond.get("targetFlight") if b["kind"] == "flight" else cond.get("targetStay")
        if target and b["p"] <= int(target):
            _alert("target", f"목표가 발견 · {j['title']}", f"{b['kind']} {b['p']:,}원 (목표 {int(target):,}원)", "", f"target|{job_id}|{b['kind']}|{b['p'] // 1000}")
    _alert("job", f"작업 완료 · {j['title']}",
           " · ".join(parts) + " — 판매처 첫 화면에 노출된 가격이라 입력한 날짜·인원 조건이 적용되지 않았습니다.", "", f"job|{job_id}")


# ---------------------------------------------------------------------------
# 알림 · 감시 · 가격
# ---------------------------------------------------------------------------
def list_alerts(unread_only: bool = False) -> dict:
    q = "SELECT * FROM alerts" + (" WHERE read_at IS NULL" if unread_only else "") + " ORDER BY created_at DESC LIMIT 200"
    with db() as c:
        rows = c.execute(q).fetchall()
        unread = c.execute("SELECT COUNT(*) n FROM alerts WHERE read_at IS NULL").fetchone()["n"]
    return {"ok": True, "unread": unread, "items": [dict(r) for r in rows]}


def create_watch(body: dict) -> dict:
    kind = str(body.get("kind") or "flight")
    if kind not in ("flight", "stay", "activity", "rentcar"):
        raise HTTPException(status_code=400, detail="kind 는 flight/stay/activity/rentcar 입니다.")
    title = str(body.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="감시할 상품 이름을 입력해 주세요.")
    wid = "w_" + uuid.uuid4().hex[:10]
    with db() as c:
        c.execute("INSERT INTO watches(id,kind,title,url,target_price,condition,active,created_at) VALUES(?,?,?,?,?,?,1,?)",
                  (wid, kind, title[:200], body.get("url"), int(body.get("targetPrice") or 0) or None,
                   json.dumps(body.get("condition") or {}, ensure_ascii=False), int(time.time() * 1000)))
    return {"ok": True, "id": wid}


def list_watches() -> dict:
    with db() as c:
        rows = c.execute("SELECT * FROM watches ORDER BY created_at DESC").fetchall()
        out = []
        for w in rows:
            h = c.execute("SELECT COUNT(*) n, MIN(price) mn, MAX(price) mx FROM price_history WHERE watch_id=?", (w["id"],)).fetchone()
            last = c.execute("SELECT price, observed_at, source FROM price_history WHERE watch_id=? ORDER BY id DESC LIMIT 1", (w["id"],)).fetchone()
            first = c.execute("SELECT price, observed_at FROM price_history WHERE watch_id=? ORDER BY id ASC LIMIT 1", (w["id"],)).fetchone()
            out.append({
                "id": w["id"], "kind": w["kind"], "title": w["title"], "url": w["url"],
                "targetPrice": w["target_price"], "active": bool(w["active"]), "createdAt": w["created_at"],
                "first": dict(first) if first else None, "last": dict(last) if last else None,
                "min": h["mn"], "max": h["mx"], "observations": h["n"],
                "changePct": (round((last["price"] - first["price"]) / first["price"] * 100, 1)
                              if first and last and first["price"] else None),
            })
    return {"ok": True, "items": out, "count": len(out)}


def list_deals(kind: str | None, limit: int = 100) -> dict:
    q = "SELECT * FROM deals" + (" WHERE kind=?" if kind else "") + " ORDER BY observed_at DESC, price ASC LIMIT ?"
    args = ((kind, limit) if kind else (limit,))
    with db() as c:
        rows = c.execute(q, args).fetchall()
    return {"ok": True, "items": [dict(r) for r in rows]}


# ---------------------------------------------------------------------------
# V3.4 — 항공권 초정가 센터: 관심 항공권 가격 이력 · 공식 특가 페이지 점검
# ---------------------------------------------------------------------------
FLIGHT_RE = re.compile(r"(할인|쿠폰|프로모션|특가|취항|할인코드|즉시할인|%~|원~)")


def _now_ms() -> int:
    return int(time.time() * 1000)


def flight_watch_upsert(body: dict) -> dict:
    """관심 항공권 등록/갱신 + (있으면) 실제 확인 가격 1건 기록.

    가격은 호출한 쪽(앱·사용자)이 실제로 확인한 값만 받습니다. 서버가 임의로 만들지 않습니다.
    """
    route = body.get("route") or {}
    if not isinstance(route, dict):
        raise HTTPException(status_code=400, detail="route 는 객체여야 합니다.")
    if not route.get("fromCode") or not route.get("toCode"):
        raise HTTPException(status_code=400, detail="출발·도착 공항 코드(fromCode/toCode)가 필요합니다.")
    if not route.get("start"):
        raise HTTPException(status_code=400, detail="출발일(start)이 필요합니다.")
    wid = str(body.get("id") or "").strip() or ("fw_" + uuid.uuid4().hex[:10])
    if not re.fullmatch(r"[A-Za-z0-9_\-]{3,40}", wid):
        raise HTTPException(status_code=400, detail="id 형식이 올바르지 않습니다.")
    title = str(body.get("title") or f"{route.get('from', '')}→{route.get('to', '')} {route.get('start', '')}").strip()[:200]
    target = int(body.get("targetPrice") or 0) or None
    price = body.get("price")
    cond = {
        "route": route,
        "fareType": route.get("fareType"),
        "cycleHours": body.get("cycleHours"),
        "until": body.get("until"),
        "source": body.get("source"),
    }
    with db() as c:
        row = c.execute("SELECT id FROM watches WHERE id=?", (wid,)).fetchone()
        if row:
            c.execute("UPDATE watches SET title=?, target_price=?, condition=? WHERE id=?",
                      (title, target, json.dumps(cond, ensure_ascii=False), wid))
        else:
            c.execute("INSERT INTO watches(id,kind,title,url,target_price,condition,active,created_at) VALUES(?,?,?,?,?,?,1,?)",
                      (wid, "flight", title, body.get("url"), target, json.dumps(cond, ensure_ascii=False), _now_ms()))
        added = False
        if price is not None:
            try:
                pv = int(float(price))
            except Exception:
                raise HTTPException(status_code=400, detail="price 는 숫자여야 합니다.")
            if pv <= 0 or pv > 100_000_000:
                raise HTTPException(status_code=400, detail="price 범위가 올바르지 않습니다.")
            c.execute("INSERT INTO price_history(watch_id, price, source, observed_at) VALUES(?,?,?,?)",
                      (wid, pv, str(body.get("source") or "")[:120] or None, _now_ms()))
            added = True
    return {"ok": True, "id": wid, "priceAdded": added}


def flight_watch_list(since: int = 0, limit: int = 60) -> dict:
    with db() as c:
        rows = c.execute("SELECT * FROM watches WHERE kind='flight' ORDER BY created_at DESC LIMIT ?",
                         (max(1, min(500, limit)),)).fetchall()
        out = []
        for w in rows:
            prices = c.execute(
                "SELECT price, source, observed_at FROM price_history WHERE watch_id=? AND observed_at>=? ORDER BY observed_at ASC LIMIT 2000",
                (w["id"], int(since or 0))).fetchall()
            cond = {}
            try:
                cond = json.loads(w["condition"] or "{}")
            except Exception:
                cond = {}
            vals = [p["price"] for p in prices]
            out.append({
                "id": w["id"], "title": w["title"], "targetPrice": w["target_price"],
                "createdAt": w["created_at"], "route": cond.get("route") or {},
                "fareType": cond.get("fareType"),
                "prices": [{"at": p["observed_at"], "price": p["price"], "source": p["source"]} for p in prices],
                "observations": len(vals),
                "min": min(vals) if vals else None,
                "max": max(vals) if vals else None,
                "avg": round(sum(vals) / len(vals)) if vals else None,
            })
    return {"ok": True, "items": out, "count": len(out)}


def flight_watch_add_price(wid: str, body: dict) -> dict:
    try:
        pv = int(float(body.get("price")))
    except Exception:
        raise HTTPException(status_code=400, detail="price 는 숫자여야 합니다.")
    if pv <= 0 or pv > 100_000_000:
        raise HTTPException(status_code=400, detail="price 범위가 올바르지 않습니다.")
    with db() as c:
        if not c.execute("SELECT id FROM watches WHERE id=?", (wid,)).fetchone():
            raise HTTPException(status_code=404, detail="관심 항공권을 찾지 못했습니다.")
        c.execute("INSERT INTO price_history(watch_id, price, source, observed_at) VALUES(?,?,?,?)",
                  (wid, pv, str(body.get("source") or "")[:120] or None, _now_ms()))
    return {"ok": True, "id": wid, "price": pv}


def flight_watch_delete(wid: str) -> dict:
    with db() as c:
        c.execute("DELETE FROM watches WHERE id=? AND kind='flight'", (wid,))
        c.execute("DELETE FROM price_history WHERE watch_id=?", (wid,))
    return {"ok": True}


def _deal_snippets(html: str, limit: int = 6) -> list[str]:
    text = re.sub(r"<script.*?</script>|<style.*?</style>", " ", html, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", "\n", text)
    text = re.sub(r"&nbsp;?", " ", text)
    out, seen = [], set()
    for line in text.splitlines():
        line = re.sub(r"\s+", " ", line).strip()
        if len(line) < 8 or len(line) > 160 or not FLIGHT_RE.search(line):
            continue
        if line in seen:
            continue
        seen.add(line)
        out.append(line)
        if len(out) >= limit:
            break
    return out


def flights_deals_check(urls: list[str], limit: int = 12) -> dict:
    """공식 특가 페이지를 robots.txt 허용 범위에서 한 번만 읽습니다.

    가격을 새로 만들지 않고, 페이지에 적힌 제목·문구만 그대로 돌려줍니다.
    """
    items = []
    for raw in urls[:max(1, min(20, limit))]:
        url = str(raw or "").strip()
        if not url:
            continue
        p = urllib.parse.urlparse(url)
        if p.scheme != "https" or not p.netloc:
            items.append({"url": url, "host": p.netloc or url, "status": "rejected",
                          "reason": "https 주소만 확인합니다", "snippets": []})
            continue
        if S.test_mode:
            items.append({"url": url, "host": p.netloc, "status": "test",
                          "reason": "테스트 모드 — 실제 페이지를 읽지 않았습니다", "title": "", "snippets": []})
            continue
        allowed, why = search_engine.robots_allowed(url)
        if not allowed:
            items.append({"url": url, "host": p.netloc, "status": "blocked", "reason": why, "snippets": []})
            continue
        st, body, final = search_engine.http_get(url, accept="text/html,application/xhtml+xml", timeout=15)
        if st == 0:
            items.append({"url": url, "host": p.netloc, "status": "network",
                          "reason": "접속 실패(네트워크·차단)", "snippets": []})
            continue
        if st in (401, 403, 429):
            items.append({"url": url, "host": p.netloc, "status": "blocked",
                          "reason": f"HTTP {st} — 자동 접근 제한(공식 페이지 직접 확인)", "snippets": []})
            continue
        if st >= 400:
            items.append({"url": url, "host": p.netloc, "status": "http_error",
                          "reason": f"HTTP {st}", "snippets": []})
            continue
        m = re.search(r"<title[^>]*>(.*?)</title>", body, re.S | re.I)
        title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", m.group(1))).strip()[:140] if m else ""
        items.append({"url": url, "host": p.netloc, "status": "allowed", "httpStatus": st,
                      "title": title, "finalUrl": final, "snippets": _deal_snippets(body)})
        time.sleep(0.6)  # 사이트별 예절 — 연속 요청 간격
    return {"ok": True, "mode": "test" if S.test_mode else "live", "checkedAt": _now_ms(), "items": items}


# ---------------------------------------------------------------------------
# 로컬 AI · OpenAI 프록시
# ---------------------------------------------------------------------------
def ollama_status(timeout: float = 3) -> dict:
    url = S.ollama_url + "/api/tags"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "MyTravelAI/3.3"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
        models = [m.get("name") for m in j.get("models", []) if m.get("name")]
        return {"reachable": True, "url": S.ollama_url, "models": models,
                "note": f"설치된 모델 {len(models)}개" if models else "모델 없음 — ollama pull 로 받으세요"}
    except Exception as e:
        return {"reachable": False, "url": S.ollama_url, "models": [],
                "note": "Ollama에 연결하지 못했습니다(설치/실행 여부 확인). " + str(e)[:120]}


def ollama_generate(model: str, prompt: str, system: str = "", timeout: float = 180) -> dict:
    if not model:
        st = ollama_status()
        if not st["models"]:
            return {"ok": False, "kind": "no_model", "detail": "Ollama 모델이 없습니다. README 의 모델 표를 보고 `ollama pull` 로 받으세요."}
        model = st["models"][0]
    body = json.dumps({"model": model, "prompt": prompt, "system": system, "stream": False,
                       "options": {"temperature": 0.3, "num_predict": 900}}).encode()
    req = urllib.request.Request(S.ollama_url + "/api/generate", data=body,
                                 headers={"Content-Type": "application/json", "User-Agent": "MyTravelAI/3.3"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            j = json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"ok": False, "kind": "unreachable", "detail": "Ollama 호출 실패: " + str(e)[:200]}
    return {"ok": True, "model": model, "response": j.get("response", ""),
            "evalCount": j.get("eval_count"), "ms": int((time.time() - t0) * 1000),
            "note": "로컬 AI 응답 — 인터넷 검색 결과가 아닙니다. 가격·영업시간은 별도 확인이 필요합니다."}


PRICE_PER_M = {"gpt-4o-mini": (0.15, 0.60), "gpt-4o": (2.50, 10.0), "gpt-5-mini": (0.25, 2.0),
               "gpt-4.1-mini": (0.40, 1.60), "gpt-4.1": (2.00, 8.00)}


def _month_usage_krw() -> float:
    start = datetime.now().replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp() * 1000
    with db() as c:
        r = c.execute("SELECT COALESCE(SUM(krw),0) s FROM api_usage WHERE at>=?", (int(start),)).fetchone()
    return float(r["s"])


def openai_proxy(payload: dict, client_key: str | None) -> dict:
    key = S.openai_key or ((client_key or "").strip() if S.allow_client_key else "")
    if not key:
        raise HTTPException(status_code=400, detail="서버에 OpenAI 키가 없습니다. .env 의 OPENAI_API_KEY 를 넣거나 요청 헤더 X-OpenAI-Key 로 보내세요.")
    model = str(payload.get("model") or "gpt-4o-mini")
    msgs = payload.get("messages") or []
    max_out = int(payload.get("max_tokens") or 700)
    in_chars = sum(len(str(m.get("content") or "")) for m in msgs if isinstance(m, dict))
    in_tok = max(1, in_chars // 4)
    pin, pout = PRICE_PER_M.get(model, (2.0, 8.0))
    est_usd = in_tok / 1_000_000 * pin + max_out / 1_000_000 * pout
    est_krw = est_usd * S.openai_usd_krw
    used = _month_usage_krw()
    if used + est_krw > S.openai_month_krw:
        with db() as c:
            c.execute("INSERT INTO api_usage(at,provider,model,usd,krw,note) VALUES(?,?,?,?,?,?)",
                      (int(time.time() * 1000), "openai", model, 0, 0, "예산 초과로 차단"))
        raise HTTPException(status_code=402, detail=f"월 예산({S.openai_month_krw:,.0f}원)을 넘어 요청을 차단했습니다. 사용 {used:,.0f}원 · 예상 {est_krw:,.2f}원")
    import httpx
    t0 = time.time()
    try:
        with httpx.Client(timeout=60) as cl:
            r = cl.post("https://api.openai.com/v1/chat/completions",
                        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                        json={**payload, "model": model})
    except Exception as e:
        raise HTTPException(status_code=502, detail="OpenAI 에 연결하지 못했습니다: " + str(e)[:200])
    try:
        j = r.json()
    except Exception:
        j = {"error": {"message": "응답을 해석하지 못했습니다"}}
    if r.status_code >= 400:
        msg = (j.get("error") or {}).get("message") or ""
        raise HTTPException(status_code=r.status_code, detail=f"OpenAI 오류 {r.status_code}: {msg[:300]}")
    usage = j.get("usage") or {}
    pt, ct = int(usage.get("prompt_tokens") or in_tok), int(usage.get("completion_tokens") or 0)
    usd = pt / 1_000_000 * pin + ct / 1_000_000 * pout
    krw = usd * S.openai_usd_krw
    with db() as c:
        c.execute("INSERT INTO api_usage(at,provider,model,usd,krw,note) VALUES(?,?,?,?,?,?)",
                  (int(time.time() * 1000), "openai", model, usd, krw, "프록시 호출"))
    j["_mta"] = {"model": model, "usd": round(usd, 6), "krw": round(krw, 3),
                 "monthKrw": round(used + krw, 3), "monthBudgetKrw": S.openai_month_krw,
                 "ms": int((time.time() - t0) * 1000)}
    return j


# ---------------------------------------------------------------------------
# 시스템 정보 · 백업
# ---------------------------------------------------------------------------
def _psutil():
    try:
        import psutil  # 무료 오픈소스
        return psutil
    except Exception:
        return None


def system_spec() -> dict:
    ps = _psutil()
    now = time.time()
    cpu = {"cores": os.cpu_count(), "percent": None, "freqMhz": None}
    mem = {"total": None, "available": None, "percent": None}
    disk = {"total": None, "free": None, "percent": None}
    if ps:
        try:
            cpu["percent"] = ps.cpu_percent(interval=0.25)
            f = ps.cpu_freq()
            cpu["freqMhz"] = round(f.current) if f else None
        except Exception:
            pass
        try:
            vm = ps.virtual_memory()
            mem = {"total": vm.total, "available": vm.available, "percent": vm.percent}
        except Exception:
            pass
        try:
            du = ps.disk_usage(str(BASE_DIR.anchor or "/"))
            disk = {"total": du.total, "free": du.free, "percent": du.percent}
        except Exception:
            pass
    gpu = {"available": False, "note": "NVIDIA GPU를 확인하지 못했습니다(GPU 없음 또는 드라이버 없음). 임의 수치를 표시하지 않습니다."}
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total,memory.used,utilization.gpu", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=4,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if out.returncode == 0 and out.stdout.strip():
            g = []
            for line in out.stdout.strip().splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 4:
                    g.append({"name": parts[0], "vramTotalMb": int(float(parts[1])), "vramUsedMb": int(float(parts[2])), "utilPercent": int(float(parts[3]))})
            gpu = {"available": bool(g), "items": g, "note": "nvidia-smi 실측"}
    except Exception:
        pass
    with db() as c:
        integrity = c.execute("PRAGMA integrity_check").fetchone()[0]
    st = ollama_status(timeout=2)
    return {
        "ok": True,
        "os": {"name": platform.system(), "release": platform.release(), "version": platform.version(), "machine": platform.machine()},
        "python": platform.python_version(),
        "hostname": socket.gethostname(),
        "cpu": cpu, "memory": mem, "disk": disk, "gpu": gpu,
        "db": {"path": str(S.db), "sizeBytes": db_size(), "integrity": integrity},
        "ollama": {"reachable": st["reachable"], "models": st["models"], "note": st["note"]},
        "uptimeSec": int(now - STARTED_AT),
        "measuredAt": int(now * 1000),
        "note": "측정하지 못한 값은 null 로 둡니다(임의 표시 없음).",
    }


def backup_now(reason: str = "manual") -> dict:
    S.backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%dT%H%M%S") + f"-{datetime.now().microsecond // 1000:03d}"
    db_file = S.backup_dir / f"travel_data-{ts}.db"
    json_file = S.backup_dir / f"travel_data-{ts}.json"
    src = _connect()
    try:
        dst = sqlite3.connect(str(db_file))
        with dst:
            src.backup(dst)
        dst.close()
    finally:
        src.close()
    with db() as c:
        kv = c.execute("SELECT key, value, updated_at, deleted FROM kv").fetchall()
        jobs = c.execute("SELECT * FROM jobs").fetchall()
        alerts = c.execute("SELECT * FROM alerts").fetchall()
        watches = c.execute("SELECT * FROM watches").fetchall()
    payload = {"app": APP_NAME, "version": APP_VERSION, "exportedAt": datetime.now().isoformat(timespec="seconds"),
               "reason": reason, "kv": [dict(r) for r in kv], "jobs": [dict(r) for r in jobs],
               "alerts": [dict(r) for r in alerts], "watches": [dict(r) for r in watches]}
    json_file.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    integrity = "미확인"
    try:
        chk = sqlite3.connect(str(db_file))
        integrity = chk.execute("PRAGMA integrity_check").fetchone()[0]
        chk.close()
    except Exception as e:
        integrity = "검사 실패: " + str(e)[:80]
    import hashlib
    sha = hashlib.sha256(db_file.read_bytes()).hexdigest()
    _last_backup.update({"at": int(time.time() * 1000), "file": db_file.name})
    _prune_backups()
    log.info("백업 완료 %s (%s)", db_file.name, integrity)
    return {"ok": True, "file": db_file.name, "json": json_file.name, "integrity": integrity,
            "sha256": sha, "bytes": db_file.stat().st_size, "reason": reason,
            "checkedAt": int(time.time() * 1000)}


def _prune_backups() -> None:
    files = sorted(S.backup_dir.glob("travel_data-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    for p in files[S.backup_keep:]:
        try:
            p.unlink()
            js = p.with_suffix(".json")
            if js.exists():
                js.unlink()
        except Exception:
            pass


def list_backups() -> dict:
    S.backup_dir.mkdir(parents=True, exist_ok=True)
    items = []
    for p in sorted(S.backup_dir.glob("travel_data-*"), key=lambda x: x.stat().st_mtime, reverse=True):
        if p.suffix not in (".db", ".json"):
            continue
        items.append({"name": p.name, "bytes": p.stat().st_size,
                      "at": int(p.stat().st_mtime * 1000), "kind": p.suffix[1:]})
    nxt = (datetime.now().replace(hour=S.backup_hour, minute=0, second=0, microsecond=0) + timedelta(days=1)).timestamp() * 1000 \
        if datetime.now().hour >= S.backup_hour else datetime.now().replace(hour=S.backup_hour, minute=0, second=0, microsecond=0).timestamp() * 1000
    return {"ok": True, "items": items, "keep": S.backup_keep, "backupHour": S.backup_hour,
            "lastBackup": _last_backup["at"], "nextBackupAt": int(nxt)}


def restore_backup(name: str) -> dict:
    name = os.path.basename(name)
    src_path = S.backup_dir / name
    if src_path.suffix != ".db" or not src_path.exists():
        raise HTTPException(status_code=404, detail="백업 파일을 찾지 못했습니다(백업 폴더의 .db 파일).")
    # 복원 원본을 먼저 열어 두고, 그 다음 안전 백업을 만듭니다(이름 충돌로 원본을 덮어쓰는 사고 방지).
    src = sqlite3.connect(str(src_path))
    try:
        ok = src.execute("PRAGMA integrity_check").fetchone()[0]
    except Exception as e:
        src.close()
        raise HTTPException(status_code=400, detail="백업 파일을 열지 못했습니다: " + str(e)[:120])
    if ok != "ok":
        src.close()
        raise HTTPException(status_code=400, detail="백업 파일 무결성 검사 실패 — 복원하지 않았습니다(기존 데이터 유지).")
    safety = backup_now("복원 전 자동 백업")
    try:
        dst = _connect()
        with dst:
            src.backup(dst)
        dst.close()
    finally:
        src.close()
    init_db()
    log.info("복원 완료 %s (보존: %s)", name, safety["file"])
    return {"ok": True, "restored": name, "safetyBackup": safety["file"]}


# ---------------------------------------------------------------------------
# FastAPI
# ---------------------------------------------------------------------------
def create_app() -> FastAPI:
    app = FastAPI(title=APP_NAME, version=APP_VERSION, docs_url="/api/docs", redoc_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=S.cors_origins if S.cors_origins != ["*"] else ["*"],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["*"],
    )

    @app.middleware("http")
    async def access_log(request: Request, call_next):
        t0 = time.time()
        try:
            response = await call_next(request)
        except HTTPException:
            raise
        except Exception as e:
            log_error(request.url.path, str(e))
            raise
        ms = int((time.time() - t0) * 1000)
        if request.url.path != "/api/health":
            log.info("%s %s %s %sms", _client_ip(request), request.method, request.url.path, ms)
        response.headers["X-MTA-Server"] = APP_VERSION
        return response

    def auth(request: Request, x_mta_token: str | None = None, authorization: str | None = None):
        require_auth(request, x_mta_token, authorization)

    # ---------- 상태 ----------
    @app.get("/", response_class=HTMLResponse)
    def home():
        with db() as c:
            kv = c.execute("SELECT COUNT(*) n FROM kv WHERE deleted=0").fetchone()["n"]
            jobs = c.execute("SELECT COUNT(*) n FROM jobs WHERE status IN ('queued','running')").fetchone()["n"]
        ips = lan_ips()
        loopback_only = S.host in ("127.0.0.1", "localhost")
        phone_rows = "".join("<li><code>http://%s:%s</code></li>" % (ip, S.port) for ip in ips) or \
            "<li>이 PC의 LAN 아이피를 찾지 못했습니다 (와이파이 연결 확인)</li>"
        upd = ("엔진 있음 (version.json)" if updater is not None else "없음 — ZIP을 다시 풀어 주세요")
        return f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{APP_NAME} {APP_VERSION}</title>
<style>body{{font-family:system-ui,-apple-system,'Malgun Gothic',sans-serif;max-width:640px;margin:40px auto;padding:0 18px;line-height:1.7;color:#111}}
code{{background:#f2f4f7;padding:2px 6px;border-radius:6px}}.k{{display:flex;justify-content:space-between;border-bottom:1px dashed #e3e6ea;padding:7px 0}}
h2{{font-size:15px;margin-top:26px}}ul{{padding-left:20px}}li{{margin:3px 0}}.warn{{background:#fff7e6;border:1px solid #ffe0a3;border-radius:8px;padding:10px 12px;font-size:14px}}</style>
<h1>{APP_NAME}</h1><p>버전 <b>{APP_VERSION}</b> · {BUILD_DATE} · 실행 중</p>
<div class="k"><span>동기화 항목</span><b>{kv}</b></div>
<div class="k"><span>대기·실행 중 작업</span><b>{jobs}</b></div>
<div class="k"><span>DB</span><code>{S.db}</code></div>
<div class="k"><span>자동 업데이트</span><b>{upd}</b></div>
<div class="k"><span>API 문서</span><a href="/api/docs">/api/docs</a></div>
<h2>📱 폰(아이폰)에서 접속</h2>
<p>아이폰 MY TRAVEL AI 앱 → <b>설정 → 개인 PC 서버</b> 에 아래 주소를 넣고 [연결 테스트]하세요. (접속 토큰이 있으면 같이 입력)</p>
<ul>{phone_rows}</ul>
{"<div class='warn'><b>지금은 이 PC에서만 접속됩니다.</b> 폰에서 보려면 서버 폴더의 <code>.env</code> 에서 <code>MTA_HOST=0.0.0.0</code> 으로 바꾸고 서버를 다시 켜세요.</div>" if loopback_only else ""}
<p style="font-size:14px;color:#555">집 밖에서 쓰려면 공유기 포트를 열지 말고 <b>Tailscale</b> 주소(100.x.y.z 또는 https 주소)를 사용하세요. 자세한 방법은 <code>README_설치안내.md</code> 4장에 있습니다.</p>
<p style="font-size:14px;color:#555">Windows 방화벽에서 막히면 관리자 PowerShell에서 1줄: <code>netsh advfirewall firewall add rule name="MY TRAVEL AI {S.port}" dir=in action=allow protocol=TCP localport={S.port}</code></p>
<h2>🔄 서버 업데이트</h2>
<p style="font-size:14px;color:#555">앱의 <b>설정 → 개인 PC 서버 → 🔄 PC 서버 업데이트</b> 버튼이나 폴더의 <b>update.bat</b> 으로 GitHub의 새 버전을 내려받아 바꿉니다. <code>data/·backups/·logs/·.env</code> 는 그대로 보존됩니다.</p>"""

    @app.get("/api/health")
    def health(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        authed = _token_ok(request, x_mta_token, authorization)
        st = ollama_status(timeout=2)
        try:
            pw = search_engine.pw_status() if hasattr(search_engine, "pw_status") else {"installed": _playwright_installed()}
        except Exception:
            pw = {"installed": _playwright_installed()}
        with db() as c:
            integrity = c.execute("PRAGMA integrity_check").fetchone()[0]
            running = c.execute("SELECT COUNT(*) n FROM jobs WHERE status='running'").fetchone()["n"]
            queued = c.execute("SELECT COUNT(*) n FROM jobs WHERE status='queued'").fetchone()["n"]
            unread = c.execute("SELECT COUNT(*) n FROM alerts WHERE read_at IS NULL").fetchone()["n"]
        return {
            "ok": True, "name": APP_NAME, "version": APP_VERSION, "apiVersion": API_VERSION,
            "buildDate": BUILD_DATE, "mode": "test" if S.test_mode else "live",
            "uptimeSec": int(time.time() - STARTED_AT),
            "startedAt": int(STARTED_AT * 1000), "serverTime": int(time.time() * 1000),
            "authRequired": bool(S.token), "authOk": authed,
            "db": {"ok": integrity == "ok", "integrity": integrity, "sizeBytes": db_size()},
            "playwright": pw, "ollama": {"reachable": st["reachable"], "models": len(st["models"]), "note": st["note"]},
            "jobs": {"running": running, "queued": queued}, "alertsUnread": unread,
            "cors": S.cors_origins,
            "update": {"engine": updater is not None,
                       "version": (updater.local_version() if updater is not None else APP_VERSION),
                       "repo": (updater.REPO if updater is not None else None),
                       "subdir": (updater.SUBDIR if updater is not None else None)},
            "lanUrls": ["http://%s:%s" % (ip, S.port) for ip in lan_ips()],
            "host": S.host,
        }

    @app.get("/api/system/spec")
    def spec(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return system_spec()

    @app.get("/api/server/version")
    def server_version():
        return {"ok": True, "version": APP_VERSION, "apiVersion": API_VERSION, "schemaVersion": SCHEMA_VERSION,
                "buildDate": BUILD_DATE, "python": platform.python_version(),
                "updateEngine": updater is not None,
                "note": "[🔄 PC 서버 업데이트] 버튼 또는 update.bat 으로 GitHub의 새 버전을 내려받아 바꿉니다(data·backups·.env 보존)."}

    # ---------- 자동 업데이트 (GitHub) ----------
    @app.get("/api/update/check")
    def update_check(request: Request, timeout: int = 12,
                     x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        if updater is None:
            raise HTTPException(status_code=500, detail="update.py 를 찾을 수 없습니다: %s" % _UPD_IMPORT_ERROR)
        res = updater.check(timeout=max(4, min(30, int(timeout or 12))))
        res["serverVersion"] = APP_VERSION
        return res

    @app.post("/api/update")
    def update_apply(request: Request, force: bool = False, dry_run: bool = False,
                     x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        if not S.allow_admin:
            raise HTTPException(status_code=403, detail="관리 기능이 꺼져 있습니다(MTA_ALLOW_ADMIN=0).")
        if updater is None:
            raise HTTPException(status_code=500, detail="update.py 를 찾을 수 없습니다: %s" % _UPD_IMPORT_ERROR)
        res = updater.apply(force=bool(force), dry_run=bool(dry_run),
                            timeout_version=15, timeout_zip=240)
        res["serverVersion"] = APP_VERSION
        if res.get("ok") and res.get("updated") and not res.get("dryRun"):
            res["restarting"] = True
            res["message"] = (res.get("message") or "") + " 서버를 자동으로 다시 시작합니다(run_server.bat이 3초 뒤 재시작)."
            _request_shutdown("restart", 42)
        return res

    @app.get("/api/errors")
    def errors(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        with db() as c:
            rows = c.execute("SELECT * FROM errors ORDER BY id DESC LIMIT 50").fetchall()
        return {"ok": True, "items": [dict(r) for r in rows]}

    # ---------- 동기화 ----------
    @app.post("/api/sync/push")
    async def sync_push_ep(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        body = await request.json()
        return sync_push(body)

    @app.get("/api/sync/pull")
    def sync_pull_ep(request: Request, since: int = 0, limit: int = 5000,
                     x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return sync_pull(since, max(1, min(10000, limit)))

    @app.get("/api/sync/status")
    def sync_status(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        with db() as c:
            r = c.execute("SELECT COUNT(*) n, MAX(updated_at) m FROM kv WHERE deleted=0").fetchone()
            d = c.execute("SELECT COUNT(*) n FROM kv WHERE deleted=1").fetchone()["n"]
        return {"ok": True, "keys": r["n"], "tombstones": d, "lastWriteAt": r["m"]}

    # ---------- 작업 ----------
    @app.post("/api/jobs")
    async def jobs_create(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return create_job(await request.json())

    @app.get("/api/jobs")
    def jobs_list(request: Request, status: str | None = None,
                  x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return list_jobs(status)

    @app.get("/api/jobs/{job_id}")
    def jobs_detail(job_id: str, request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return job_detail(job_id)

    @app.post("/api/jobs/{job_id}/action")
    async def jobs_action(job_id: str, request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        body = await request.json()
        return job_action(job_id, str(body.get("action") or ""), body.get("value"))

    # ---------- 알림 · 감시 · 가격 ----------
    @app.get("/api/alerts")
    def alerts(request: Request, unread: int = 0,
               x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return list_alerts(bool(unread))

    @app.post("/api/alerts/read")
    async def alerts_read(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        body = await request.json()
        ids = body.get("ids") or []
        with db() as c:
            if ids:
                c.executemany("UPDATE alerts SET read_at=? WHERE id=?", [(int(time.time() * 1000), i) for i in ids])
            else:
                c.execute("UPDATE alerts SET read_at=? WHERE read_at IS NULL", (int(time.time() * 1000),))
        return {"ok": True}

    @app.post("/api/watch")
    async def watch_create(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return create_watch(await request.json())

    @app.get("/api/watch")
    def watch_list(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return list_watches()

    @app.delete("/api/watch/{wid}")
    def watch_del(wid: str, request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        with db() as c:
            c.execute("DELETE FROM watches WHERE id=?", (wid,))
            c.execute("DELETE FROM price_history WHERE watch_id=?", (wid,))
        return {"ok": True}

    @app.get("/api/deals")
    def deals(request: Request, kind: str | None = None, limit: int = 100,
              x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return list_deals(kind, max(1, min(1000, limit)))

    # ---------- V3.4 항공권 초특가 센터 ----------
    @app.post("/api/flights/watch")
    async def flight_watch_post(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return flight_watch_upsert(await request.json())

    @app.get("/api/flights/watch")
    def flight_watch_get(request: Request, since: int = 0, limit: int = 60,
                         x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return flight_watch_list(since, limit)

    @app.post("/api/flights/watch/{wid}/price")
    async def flight_watch_price(wid: str, request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return flight_watch_add_price(wid, await request.json())

    @app.delete("/api/flights/watch/{wid}")
    def flight_watch_del(wid: str, request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return flight_watch_delete(wid)

    @app.get("/api/flights/deals")
    def flights_deals(request: Request, urls: str = "", limit: int = 12,
                      x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        parts = [u.strip() for u in urllib.parse.unquote(urls).split(",") if u.strip()]
        if not parts:
            raise HTTPException(status_code=400, detail="urls 에 공식 페이지 주소를 쉼표로 구분해 넣어 주세요.")
        return flights_deals_check(parts, limit)

    # ---------- 검색 ----------
    @app.get("/api/search/sources")
    def search_sources(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return {"ok": True, "mode": "test" if S.test_mode else "live",
                "items": search_engine.site_catalog({}),
                "note": "robots.txt 와 이용약관을 지키며, 자동 접근이 막힌 사이트는 '차단'으로 표시하고 직접 링크를 줍니다."}

    @app.post("/api/search")
    async def search_now_ep(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        body = await request.json()
        return search_engine.search_now(str(body.get("kind") or "all"), body.get("conditions") or {})

    # ---------- AI ----------
    @app.get("/api/ai/status")
    def ai_status(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        st = ollama_status()
        return {"ok": True, "ollama": {**st, "configuredModel": S.ollama_model or None},
                "openai": {"serverKey": bool(S.openai_key), "allowClientKey": S.allow_client_key,
                           "monthBudgetKrw": S.openai_month_krw, "monthUsedKrw": round(_month_usage_krw(), 2),
                           "usdKrw": S.openai_usd_krw},
                "note": "키 값은 어떤 응답에도 포함하지 않습니다."}

    @app.get("/api/ai/ollama/models")
    def ollama_models(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        st = ollama_status()
        spec = system_spec()
        ram_gb = round((spec["memory"]["total"] or 0) / 1024 ** 3, 1)
        vram = None
        if spec["gpu"].get("items"):
            vram = round(spec["gpu"]["items"][0]["vramTotalMb"] / 1024, 1)
        rec = _recommend_models(ram_gb, vram)
        return {"ok": True, "installed": st["models"], "reachable": st["reachable"],
                "spec": {"ramGb": ram_gb, "vramGb": vram},
                "recommended": rec,
                "note": "메모리 사용량은 4비트 양자화 기준 추정입니다. RAM 32GB라도 CPU 추론은 느릴 수 있습니다."}

    @app.post("/api/ai/ollama")
    async def ollama_ep(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        body = await request.json()
        out = ollama_generate(str(body.get("model") or S.ollama_model), str(body.get("prompt") or ""),
                              str(body.get("system") or ""), timeout=float(body.get("timeout") or 180))
        if not out.get("ok"):
            raise HTTPException(status_code=503, detail=out["detail"])
        return {"ok": True, **out}

    @app.post("/api/proxy/openai")
    async def proxy_openai(request: Request, x_mta_token: str | None = Header(None),
                           authorization: str | None = Header(None), x_openai_key: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        body = await request.json()
        path = str(body.get("path") or "/v1/chat/completions")
        if path != "/v1/chat/completions":
            raise HTTPException(status_code=400, detail="이 프록시는 /v1/chat/completions 만 중계합니다.")
        payload = body.get("payload") or {}
        return openai_proxy(payload, x_openai_key)

    # ---------- 백업 ----------
    @app.get("/api/backups")
    def backups(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        return list_backups()

    @app.post("/api/backup")
    async def backup(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        body = {}
        try:
            body = await request.json()
        except Exception:
            pass
        return backup_now(str(body.get("reason") or "manual"))

    @app.post("/api/restore")
    async def restore(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        body = await request.json()
        return restore_backup(str(body.get("file") or ""))

    # ---------- 관리(시작은 불가 · 종료/재시작만) ----------
    @app.post("/api/admin/restart")
    def admin_restart(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        if not S.allow_admin:
            raise HTTPException(status_code=403, detail="관리 기능이 꺼져 있습니다(MTA_ALLOW_ADMIN=0).")
        _request_shutdown("restart", 42)
        return {"ok": True, "action": "restart", "note": "run_server.bat 이 5초 뒤 다시 시작합니다. 앱 연결이 잠시 끊깁니다."}

    @app.post("/api/admin/stop")
    def admin_stop(request: Request, x_mta_token: str | None = Header(None), authorization: str | None = Header(None)):
        auth(request, x_mta_token, authorization)
        if not S.allow_admin:
            raise HTTPException(status_code=403, detail="관리 기능이 꺼져 있습니다(MTA_ALLOW_ADMIN=0).")
        _request_shutdown("stop", 0)
        return {"ok": True, "action": "stop", "note": "서버를 종료합니다. 다시 켜려면 PC에서 start.bat 을 실행해야 합니다."}

    @app.on_event("startup")
    def _startup():
        init_db()
        if S.worker_enabled:
            threading.Thread(target=_worker_loop, name="mta-worker", daemon=True).start()
            threading.Thread(target=_scheduler_loop, name="mta-scheduler", daemon=True).start()
        log.info("%s %s 시작 %s:%s (mode=%s)", APP_NAME, APP_VERSION, S.host, S.port, "test" if S.test_mode else "live")

    return app


def _playwright_installed() -> bool:
    try:
        import importlib.util
        if importlib.util.find_spec("playwright") is None:
            return False
        home = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ms-playwright"
        return home.exists() and any(home.iterdir())
    except Exception:
        return False


def _recommend_models(ram_gb: float, vram_gb: float | None) -> list[dict]:
    # 4비트 양자화(Q4) 기준 대략치. 실제 속도·메모리는 모델·드라이버에 따라 달라짐.
    table = [
        {"model": "qwen2.5:3b", "params": "3B", "ramGb": 3.0, "vramGb": 2.5, "speed": "빠름", "use": "문장 다듬기·분류"},
        {"model": "llama3.2:3b", "params": "3B", "ramGb": 3.0, "vramGb": 2.5, "speed": "빠름", "use": "요약·간단 분류"},
        {"model": "gemma2:9b", "params": "9B", "ramGb": 7.5, "vramGb": 6.5, "speed": "보통", "use": "후기 요약·비교"},
        {"model": "qwen2.5:7b", "params": "7B", "ramGb": 6.0, "vramGb": 5.0, "speed": "보통", "use": "한국어 요약·정리"},
        {"model": "qwen2.5:14b", "params": "14B", "ramGb": 11.0, "vramGb": 10.0, "speed": "느림", "use": "긴 문서 분석"},
        {"model": "qwen2.5:32b", "params": "32B", "ramGb": 22.0, "vramGb": 20.0, "speed": "매우 느림(CPU)", "use": "정밀 분석(권장하지 않음)"},
    ]
    out = []
    for m in table:
        fits_ram = ram_gb >= m["ramGb"] + 2  # OS·앱 여유 2GB
        fits_vram = vram_gb is not None and vram_gb >= m["vramGb"]
        out.append({**m, "fitsRam": fits_ram, "fitsVram": fits_vram,
                    "advice": ("GPU 가속 가능" if fits_vram else ("CPU 추론 가능(느림)" if fits_ram else "이 PC에는 무리"))})
    return out


def _worker_loop() -> None:
    log.info("작업 워커 시작")
    while True:
        try:
            with db() as c:
                row = c.execute("SELECT id FROM jobs WHERE status='queued' ORDER BY priority ASC, created_at ASC LIMIT 1").fetchone()
            if row:
                process_job(row["id"])
            else:
                time.sleep(2)
        except Exception as e:
            log_error("worker", str(e))
            time.sleep(5)


def _scheduler_loop() -> None:
    log.info("스케줄러 시작")
    while True:
        try:
            now = int(time.time() * 1000)
            with db() as c:
                due = [r["id"] for r in c.execute(
                    "SELECT id FROM jobs WHERE status='scheduled' AND next_run_at IS NOT NULL AND next_run_at<=?", (now,)).fetchall()]
                for jid in due:
                    # 주기 작업만 단계를 처음부터 다시 돕니다(일시정지 후 재개는 그대로 이어서).
                    c.execute("UPDATE job_steps SET status='pending', note=NULL, http_status=NULL, started_at=NULL, finished_at=NULL, ms=NULL WHERE job_id=?", (jid,))
                    c.execute("UPDATE jobs SET status='queued', error=NULL, finished_at=NULL WHERE id=?", (jid,))
            today = datetime.now().date()
            have = any(datetime.fromtimestamp(p.stat().st_mtime).date() == today and p.name.startswith("travel_data-")
                       for p in S.backup_dir.glob("travel_data-*.db"))
            if not have and datetime.now().hour >= S.backup_hour:
                backup_now("daily")
            time.sleep(30)
        except Exception as e:
            log_error("scheduler", str(e))
            time.sleep(30)


def _request_shutdown(reason: str, code: int) -> None:
    STOP_REQUESTED["reason"] = reason
    STOP_REQUESTED["code"] = code
    if reason == "stop":
        try:
            (BASE_DIR / "stop.flag").write_text(datetime.now().isoformat(), encoding="utf-8")
        except Exception:
            pass
    global _uvicorn_server
    if _uvicorn_server is not None:
        threading.Timer(0.6, lambda: setattr(_uvicorn_server, "should_exit", True)).start()


app = create_app()


# ---------------------------------------------------------------------------
# 실행 (uvicorn)
# ---------------------------------------------------------------------------
def run() -> int:
    import uvicorn
    global _uvicorn_server
    cfg = uvicorn.Config(app, host=S.host, port=S.port, log_level="info", access_log=False)
    _uvicorn_server = uvicorn.Server(cfg)
    _uvicorn_server.run()
    return int(STOP_REQUESTED["code"] or 0)


def cli_status() -> int:
    url = f"http://127.0.0.1:{S.port}/api/health"
    try:
        req = urllib.request.Request(url, headers={"X-MTA-Token": S.token, "User-Agent": "MyTravelAI/3.3"})
        with urllib.request.urlopen(req, timeout=5) as r:
            j = json.loads(r.read().decode("utf-8"))
        print(f"● 서버 실행 중  {j['name']} {j['version']}  (가동 {j['uptimeSec']}초)")
        print(f"  주소   http://127.0.0.1:{S.port}")
        print(f"  DB     {'정상' if j['db']['ok'] else '확인 필요'} · {j['db']['sizeBytes']/1024:.0f}KB")
        print(f"  Playwright {'설치됨' if j['playwright'].get('installed') else '미설치(선택)'} · Ollama {'연결됨' if j['ollama']['reachable'] else '미연결(선택)'}")
        print(f"  작업   실행 {j['jobs']['running']} / 대기 {j['jobs']['queued']} · 안 읽은 알림 {j['alertsUnread']}")
        return 0
    except Exception as e:
        print(f"○ 서버가 응답하지 않습니다 (http://127.0.0.1:{S.port}) — start.bat 으로 실행하세요.")
        print(f"  원인: {str(e)[:160]}")
        return 1


def cli_stop() -> int:
    url = f"http://127.0.0.1:{S.port}/api/admin/stop"
    req = urllib.request.Request(url, data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "X-MTA-Token": S.token, "User-Agent": "MyTravelAI/3.3"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            print("종료 요청을 보냈습니다:", r.status)
        return 0
    except Exception as e:
        print("종료 요청 실패(이미 꺼져 있을 수 있습니다):", str(e)[:160])
        return 1


def main(argv: list[str]) -> int:
    if "--init-db" in argv:
        init_db()
        print("DB 초기화 완료:", S.db)
        return 0
    if "--status" in argv:
        return cli_status()
    if "--stop" in argv:
        return cli_stop()
    if "--check" in argv:
        print(json.dumps(system_spec(), ensure_ascii=False, indent=1))
        return 0
    init_db()
    return run()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
