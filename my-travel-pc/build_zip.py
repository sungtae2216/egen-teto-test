#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MY TRAVEL AI PC서버 배포 패키지 빌드
====================================
1) my-travel-server/ 를 downloads/MY_TRAVEL_AI_V3.4_PC서버.zip 으로 패키징
   (data/, backups/, logs/, .env, .venv/, __pycache__/ 제외)
2) zip 내부 필수 파일·누출·.bat ASCII/CRLF·버전 일치 검사

  python build_zip.py
"""
import json
import os
import re
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
DOWNLOADS = os.path.abspath(os.path.join(ROOT, "..", "..", "downloads"))
ZIP_NAME = "MY_TRAVEL_AI_V3.4_PC서버.zip"
ZIP_PATH = os.path.join(DOWNLOADS, ZIP_NAME)
TOP = "MY_TRAVEL_AI_V3.4_PC서버"

EXCLUDE_DIRS = {"data", "backups", "logs", "__pycache__", ".venv", "_update_backup",
                "_update_tmp", ".git", ".pytest_cache"}
EXCLUDE_FILES = {".env", "stop.flag", "_update_state.json", "config.json"}
EXCLUDE_SUFFIXES = (".pyc", ".log", ".db", ".db-wal", ".db-shm")


def build():
    os.makedirs(DOWNLOADS, exist_ok=True)
    if os.path.exists(ZIP_PATH):
        os.remove(ZIP_PATH)
    n = 0
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
            for f in sorted(files):
                if f in EXCLUDE_FILES or f.endswith(EXCLUDE_SUFFIXES):
                    continue
                full = os.path.join(base, f)
                rel = os.path.relpath(full, ROOT).replace(os.sep, "/")
                z.write(full, TOP + "/" + rel)
                n += 1
    print("zip: %s (%d files, %.1f KB)" % (ZIP_PATH, n, os.path.getsize(ZIP_PATH) / 1024))
    return ZIP_PATH


def server_version():
    with open(os.path.join(ROOT, "server.py"), "r", encoding="utf-8") as f:
        m = re.search(r'APP_VERSION\s*=\s*"([^"]+)"', f.read())
    return m.group(1) if m else None


def verify(path):
    ok = True
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        bats = {n: z.read(n) for n in names if n.lower().endswith((".bat", ".ps1"))}
        ver = json.loads(z.read(TOP + "/version.json").decode("utf-8-sig"))
    need = [TOP + "/start.bat", TOP + "/update.bat", TOP + "/run_server.bat", TOP + "/install.bat",
            TOP + "/status.bat", TOP + "/stop.bat", TOP + "/server.py", TOP + "/update.py",
            TOP + "/search_engine.py", TOP + "/version.json", TOP + "/requirements.txt",
            TOP + "/.env.example", TOP + "/setup_autostart.ps1", TOP + "/remove_autostart.ps1",
            TOP + "/README_설치안내.md", TOP + "/test_server.py", TOP + "/test_update.py"]
    missing = [x for x in need if x not in names]
    print("files:", len(names))
    print("missing:", missing if missing else "none")
    ok = ok and not missing
    bad = [x for x in names if "/data/" in x or "/backups/" in x or "/logs/" in x
           or x.endswith("/.env") or x.endswith(".db") or "__pycache__" in x
           or x.endswith(".pyc") or "/_update_backup" in x or x.endswith("/stop.flag")]
    print("excluded leaks:", bad if bad else "none")
    ok = ok and not bad
    scripts_ok = True
    for n, raw in sorted(bats.items()):
        nonascii = sum(1 for b in raw if b > 127)
        crlf = raw.count(b"\r\n")
        lf = raw.count(b"\n")
        good = (nonascii == 0 and crlf == lf and crlf > 0)
        scripts_ok = scripts_ok and good
        print("script: %-26s ascii=%s crlf=%s lines=%d" % (n.replace(TOP + "/", ""), nonascii == 0,
                                                           crlf == lf, crlf))
    ok = ok and scripts_ok
    sv = server_version()
    same = str(ver.get("version")) == str(sv)
    print("version: server.py=%s version.json=%s -> %s" % (sv, ver.get("version"), "match" if same else "MISMATCH"))
    ok = ok and same
    return ok


if __name__ == "__main__":
    p = build()
    ok = verify(p)
    print("RESULT:", "OK" if ok else "CHECK REQUIRED")
