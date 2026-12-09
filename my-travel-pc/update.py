#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MY TRAVEL AI PC서버 — GitHub 자동 업데이트
=========================================
표준 라이브러리만 사용합니다. (pip install 불필요)

  python update.py --check          # 최신 버전 확인만 (JSON 출력)
  python update.py --apply          # 새 버전이 있으면 내려받아 교체
  python update.py --apply --force  # 같은 버전이어도 파일을 다시 맞춤
  python update.py --startup        # start.bat 용: 실패해도 조용히 넘어감(항상 exit 0)

동작
  1) https://raw.githubusercontent.com/{REPO}/{BRANCH}/{SUBDIR}/version.json 을 읽어
     로컬 version.json 과 비교합니다. (V3.4 / V3.4.1 같은 표기 모두 숫자로 비교)
  2) 새 버전이면 https://github.com/{REPO}/archive/refs/heads/{BRANCH}.zip 을 받아
     압축 안의 {SUBDIR}/ 폴더만 골라 이 폴더에 덮어씁니다.
     (zip 이 막히면 codeload.github.com 주소로 한 번 더 시도)
  3) 절대 보존: data/, sessions/(=data/sessions), backups/, logs/, config.json,
     state.json, .env, stop.flag, *.db, *.log, .venv/, __pycache__/
     -> 덮어쓰지도, 지우지도 않습니다.
  4) 교체 전 파일은 _update_backup/<시각>/ 에 백업하고, 도중에 실패하면 되돌립니다.

깃허브 주소 바꾸기(테스트/미러): 환경변수
  MTA_UPDATE_REPO, MTA_UPDATE_BRANCH, MTA_UPDATE_SUBDIR
  MTA_UPDATE_ARCHIVE_URL, MTA_UPDATE_RAW_BASE
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
import urllib.error
import urllib.request
import zipfile

APP_LABEL = "MY TRAVEL AI PC서버"
APP_DIR = os.path.dirname(os.path.abspath(__file__))

REPO = os.environ.get("MTA_UPDATE_REPO", "sungtae2216/egen-teto-test").strip()
BRANCH = os.environ.get("MTA_UPDATE_BRANCH", "main").strip() or "main"
SUBDIR = os.environ.get("MTA_UPDATE_SUBDIR", "my-travel-pc").strip().strip("/")

VERSION_FILE = os.path.join(APP_DIR, "version.json")
STATE_FILE = os.path.join(APP_DIR, "_update_state.json")
BACKUP_ROOT = os.path.join(APP_DIR, "_update_backup")

UA = "MyTravelAI-PC-Updater/1.2 (+https://github.com/%s)" % REPO

# ---- 절대 보존 규칙 ----------------------------------------------------------
PROTECTED_DIRS = {
    "data", "sessions", "backups", "logs", ".venv", "venv", "env", "backup_tmp",
    "__pycache__", ".git", "_update_backup", "_update_tmp",
}
PROTECTED_NAMES = {
    "config.json", "state.json", "state.backup.json", ".env", "stop.flag",
    "server.log", "error.log", "auto_apply.json", "auto_apply_log.json",
}
PROTECTED_SUFFIXES = (".pyc", ".pyo", ".db", ".db-wal", ".db-shm", ".sqlite", ".log")

REQUIRED_FILES = ("server.py", "version.json")


# ---------------------------------------------------------------------------
# 기본 유틸
# ---------------------------------------------------------------------------
def raw_url(path, subdir=None):
    base = os.environ.get("MTA_UPDATE_RAW_BASE")
    sub = SUBDIR if subdir is None else subdir
    if base:
        return "%s/%s/%s" % (base.rstrip("/"), sub, path.lstrip("/"))
    return "https://raw.githubusercontent.com/%s/%s/%s/%s" % (
        REPO, BRANCH, sub, path.lstrip("/"))


def archive_urls():
    one = os.environ.get("MTA_UPDATE_ARCHIVE_URL")
    if one:
        return [one]
    return [
        "https://github.com/%s/archive/refs/heads/%s.zip" % (REPO, BRANCH),
        "https://codeload.github.com/%s/zip/refs/heads/%s" % (REPO, BRANCH),
    ]


def http_get(url, timeout=15):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json, application/zip, */*",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def vtuple(v):
    """'V3.4.1' / '1.2.0' / '3.4' -> (3,4,1). 숫자만 뽑아 비교합니다."""
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "")))


def compare_versions(a, b):
    ta, tb = vtuple(a), vtuple(b)
    n = max(len(ta), len(tb))
    ta = ta + (0,) * (n - len(ta))
    tb = tb + (0,) * (n - len(tb))
    return (ta > tb) - (ta < tb)


def local_version():
    data = read_json(VERSION_FILE, {}) or {}
    return str(data.get("version") or "").strip()


def remote_manifest(timeout=12):
    url = raw_url("version.json") + "?t=%d" % int(time.time() * 1000)
    raw = http_get(url, timeout=timeout)
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict) or not str(data.get("version") or "").strip():
        raise ValueError("version.json 형식이 올바르지 않습니다")
    return data


def is_protected(relpath):
    parts = [p for p in str(relpath).replace("\\", "/").split("/") if p and p != "."]
    if not parts:
        return True
    low = [p.lower() for p in parts]
    for p in low:
        if p in PROTECTED_DIRS:
            return True
    name = low[-1]
    if name in PROTECTED_NAMES:
        return True
    if name.endswith(PROTECTED_SUFFIXES):
        return True
    return False


# ---------------------------------------------------------------------------
# 조회
# ---------------------------------------------------------------------------
def check(timeout=12):
    local = local_version()
    out = {
        "ok": True, "app": APP_LABEL, "repo": REPO, "subdir": SUBDIR,
        "local": local, "remote": None, "updateAvailable": False,
        "versionFile": VERSION_FILE, "checkedAt": int(time.time() * 1000),
    }
    try:
        remote = remote_manifest(timeout=timeout)
    except Exception as e:
        out.update({"ok": False, "offline": True,
                    "error": "GitHub 버전 정보를 읽지 못했습니다: %s" % _short(e),
                    "detail": _short(e, 300)})
        return out
    out["remote"] = str(remote.get("version"))
    out["notes"] = remote.get("notes")
    out["released"] = remote.get("released") or remote.get("releasedAt")
    out["updateAvailable"] = compare_versions(out["remote"], local) > 0
    if not local:
        out["updateAvailable"] = True
    return out


def _short(e, n=160):
    txt = str(e) or type(e).__name__
    return txt[:n]


# ---------------------------------------------------------------------------
# 내려받기 / 압축 풀기
# ---------------------------------------------------------------------------
def download_archive(dest_path, timeout=180):
    errors = []
    for url in archive_urls():
        try:
            raw = http_get(url, timeout=timeout)
            if raw[:2] != b"PK":
                raise ValueError("zip 이 아닌 응답(%d bytes)" % len(raw))
            with open(dest_path, "wb") as f:
                f.write(raw)
            return url, len(raw)
        except Exception as e:
            errors.append("%s -> %s" % (url, _short(e, 120)))
    raise RuntimeError("압축 파일을 받지 못했습니다: " + " | ".join(errors))


def extract_subdir(zip_path, stage_dir):
    """압축 안의 '<repo>-main/<SUBDIR>/' 만 stage_dir 로 풉니다."""
    names = []
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
        prefix = None
        for n in names:
            parts = n.split("/")
            if len(parts) >= 3 and parts[1] == SUBDIR:
                prefix = parts[0] + "/" + SUBDIR + "/"
                break
        if prefix is None:
            tops = sorted({n.split("/")[0] for n in names if "/" in n})[:5]
            raise RuntimeError("압축 안에 %s/ 폴더가 없습니다 (최상위: %s)" % (SUBDIR, ", ".join(tops)))
        count = 0
        for info in z.infolist():
            if info.is_dir() or not info.filename.startswith(prefix):
                continue
            rel = info.filename[len(prefix):]
            if not rel or rel.endswith("/"):
                continue
            rel = rel.replace("\\", "/")
            if rel.startswith("/") or ".." in rel.split("/"):
                continue                       # 경로 탈출 방지
            if is_protected(rel):
                continue
            dst = os.path.join(stage_dir, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with z.open(info) as src, open(dst, "wb") as out:
                shutil.copyfileobj(src, out)
            count += 1
    if count == 0:
        raise RuntimeError("압축에서 복사할 파일을 찾지 못했습니다")
    return count


def verify_stage(stage_dir):
    missing = [f for f in REQUIRED_FILES if not os.path.isfile(os.path.join(stage_dir, f))]
    if missing:
        raise RuntimeError("새 버전에 필수 파일이 없습니다: %s" % ", ".join(missing))


# ---------------------------------------------------------------------------
# 적용
# ---------------------------------------------------------------------------
def apply(force=False, timeout_version=12, timeout_zip=180, dry_run=False):
    local = local_version()
    res = {
        "ok": False, "app": APP_LABEL, "updated": False, "dryRun": bool(dry_run),
        "from": local, "to": None, "files": 0, "skipped": 0, "removed": 0,
        "backupDir": None, "source": None, "restartRequired": False,
        "protected": sorted(PROTECTED_DIRS), "appDir": APP_DIR,
    }
    try:
        remote = remote_manifest(timeout=timeout_version)
    except Exception as e:
        res.update({"error": "GitHub 버전 정보를 읽지 못했습니다: %s" % _short(e),
                    "offline": True, "detail": _short(e, 300)})
        return res

    target = str(remote.get("version") or "").strip()
    res["to"] = target
    res["notes"] = remote.get("notes")
    if not target:
        res["error"] = "원격 version.json 에 version 값이 없습니다"
        return res
    if not force and compare_versions(target, local) <= 0:
        res.update({"ok": True, "reason": "latest",
                    "message": "이미 최신 버전입니다 (%s)" % (local or "unknown")})
        return res

    tmp_dir = tempfile.mkdtemp(prefix="rhpro-update-")
    zip_path = os.path.join(tmp_dir, "main.zip")
    stage_dir = os.path.join(tmp_dir, "stage")
    os.makedirs(stage_dir, exist_ok=True)
    try:
        used_url, nbytes = download_archive(zip_path, timeout=timeout_zip)
        res["source"] = used_url
        res["downloadBytes"] = nbytes
        staged = extract_subdir(zip_path, stage_dir)
        verify_stage(stage_dir)
        if dry_run:
            res.update({"ok": True, "files": staged, "message": "모의 실행: %d개 파일을 교체할 예정" % staged})
            return res

        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup_dir = os.path.join(BACKUP_ROOT, stamp)
        changed, skipped, removed, backed = [], 0, [], 0

        for base, _dirs, files in os.walk(stage_dir):
            for fn in files:
                src = os.path.join(base, fn)
                rel = os.path.relpath(src, stage_dir).replace(os.sep, "/")
                if is_protected(rel):
                    skipped += 1
                    continue
                dst = os.path.join(APP_DIR, rel)
                if os.path.isfile(dst):
                    try:
                        with open(src, "rb") as a, open(dst, "rb") as b:
                            if a.read() == b.read():
                                continue
                    except Exception:
                        pass
                    bak = os.path.join(backup_dir, rel)
                    os.makedirs(os.path.dirname(bak), exist_ok=True)
                    shutil.copy2(dst, bak)
                    backed += 1
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                tmp_dst = dst + ".upd-tmp"
                shutil.copy2(src, tmp_dst)
                os.replace(tmp_dst, dst)
                changed.append(rel)

        # 로컬 version.json 을 새 버전으로 확정 (압축에 없더라도)
        try:
            cur = read_json(VERSION_FILE, {}) or {}
            if str(cur.get("version") or "") != target:
                cur["version"] = target
                cur["updatedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
                write_json(VERSION_FILE, cur)
                changed.append("version.json")
        except Exception:
            pass

        # 원격에서 없어진 파일 정리 (보호 대상 제외, .py/.html/.js/.css/.json 만)
        try:
            staged_set = set()
            for base, _d, files in os.walk(stage_dir):
                for fn in files:
                    staged_set.add(os.path.relpath(os.path.join(base, fn), stage_dir).replace(os.sep, "/"))
            for base, dirs, files in os.walk(APP_DIR):
                dirs[:] = [d for d in dirs if d.lower() not in PROTECTED_DIRS]
                for fn in files:
                    rel = os.path.relpath(os.path.join(base, fn), APP_DIR).replace(os.sep, "/")
                    if is_protected(rel) or rel in staged_set:
                        continue
                    if not rel.lower().endswith((".py", ".html", ".js", ".css", ".json", ".bat", ".md", ".txt", ".webmanifest", ".ps1")):
                        continue
                    if rel.startswith("web/"):
                        os.remove(os.path.join(base, fn))
                        removed.append(rel)
        except Exception:
            pass

        write_json(STATE_FILE, {
            "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "from": local, "to": target, "files": len(changed),
            "backedUp": backed, "removed": len(removed), "source": used_url,
        })
        res.update({
            "ok": True, "updated": True, "files": len(changed), "skipped": skipped,
            "removed": len(removed), "backupDir": backup_dir if backed else None,
            "restartRequired": True,
            "message": "%s → %s 업데이트 완료 (파일 %d개, 보존 %d개)" % (local or "?", target, len(changed), skipped),
            "changed": changed[:60],
        })
        return res
    except Exception as e:
        res.update({"ok": False, "error": _short(e, 220), "detail": traceback.format_exc()[-400:]})
        return res
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv):
    ap = argparse.ArgumentParser(description="%s 자동 업데이트" % APP_LABEL)
    ap.add_argument("--check", action="store_true", help="버전 확인만")
    ap.add_argument("--apply", action="store_true", help="새 버전 적용")
    ap.add_argument("--force", action="store_true", help="같은 버전이어도 파일 맞춤")
    ap.add_argument("--dry-run", action="store_true", help="내려받기·비교만, 파일 교체 없음")
    ap.add_argument("--startup", action="store_true",
                    help="start.bat 용: 어떤 실패에도 멈추지 않음(항상 exit 0)")
    ap.add_argument("--quiet", action="store_true", help="JSON 대신 한 줄 요약만")
    ap.add_argument("--local", action="store_true", help="로컬 버전만 출력")
    a = ap.parse_args(argv)

    if a.local:
        print(json.dumps({"ok": True, "local": local_version(), "appDir": APP_DIR}, ensure_ascii=False))
        return 0
    if a.apply or a.startup:
        res = apply(force=a.force, dry_run=a.dry_run,
                    timeout_version=(5 if a.startup else 12),
                    timeout_zip=(60 if a.startup else 180))
    else:
        res = check(timeout=(5 if a.startup else 12))

    if a.quiet or a.startup:
        if res.get("ok") and res.get("updateAvailable") is True:
            print("[update] 새 버전 %s 이 있습니다 (현재 %s)" % (res.get("remote"), res.get("local")))
        elif res.get("ok") and res.get("updated"):
            print("[update] %s" % res.get("message"))
        elif res.get("ok"):
            print("[update] %s" % (res.get("message") or "이미 최신 버전입니다 (%s)" % res.get("local")))
        else:
            print("[update] 건너뜀 — %s" % (res.get("error") or "확인 실패"))
    else:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    if a.startup:
        return 0
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
