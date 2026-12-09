#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MY TRAVEL AI PC서버 — 자동 업데이트 로직 테스트 (표준 라이브러리만)
==================================================================
  python test_update.py

검증
 1) 버전 비교(V3.4 / V3.4.1 / V3.10)
 2) 보존 규칙(data/·backups/·logs/·.env·*.db·.venv)
 3) 로컬 mock GitHub(version.json + main.zip)로 실제 내려받기·교체
 4) data/travel_data.db·backups·logs·.env 가 바이트 그대로 보존되는지
 5) 같은 버전이면 변경 없음 / --force 는 다시 맞춤 / dry-run 은 변경 없음
 6) 오프라인·잘못된 zip 이면 로컬 파일을 건드리지 않음
 7) 교체 전 백업(_update_backup/시각/) 생성
"""
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SUBDIR = "my-travel-pc"


def md5(path):
    with open(path, "rb") as f:
        return hashlib.md5(f.read()).hexdigest()


class _MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        raw = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?")[0]
        srv = self.server
        if path.endswith("/version.json"):
            sub = path.strip("/").split("/")[0]
            if sub == srv.subdir and srv.version_payload is not None:
                return self._send(200, json.dumps(srv.version_payload, ensure_ascii=False).encode("utf-8"))
            return self._send(404, b'{"error":"not found"}')
        if path == "/archive.zip":
            if srv.archive_bytes is None:
                return self._send(404, b"no archive")
            return self._send(200, srv.archive_bytes, "application/zip")
        return self._send(404, b"not found")


class MockGitHub(object):
    def __init__(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockHandler)
        self.httpd.daemon_threads = True
        self.httpd.version_payload = None
        self.httpd.archive_bytes = None
        self.httpd.subdir = SUBDIR
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base(self):
        return "http://127.0.0.1:%d" % self.httpd.server_address[1]

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass


def make_archive(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, data in files.items():
            z.writestr("egen-teto-test-main/%s/%s" % (SUBDIR, rel), data)
        z.writestr("egen-teto-test-main/review-manager-pc/server.py", b"# other app")
    return buf.getvalue()


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockGitHub().start()
        os.environ["MTA_UPDATE_REPO"] = "sungtae2216/egen-teto-test"
        os.environ["MTA_UPDATE_BRANCH"] = "main"
        os.environ["MTA_UPDATE_SUBDIR"] = SUBDIR
        os.environ["MTA_UPDATE_RAW_BASE"] = cls.mock.base
        os.environ["MTA_UPDATE_ARCHIVE_URL"] = cls.mock.base + "/archive.zip"

    @classmethod
    def tearDownClass(cls):
        cls.mock.stop()

    def make_install(self, version="V3.4.1"):
        d = tempfile.mkdtemp(prefix="mta-upd-")
        for sub in ("data", "backups", "logs", ".venv/Scripts"):
            os.makedirs(os.path.join(d, sub), exist_ok=True)
        files = {
            "server.py": b'APP_VERSION = "V3.4.1"\n# old\n',
            "search_engine.py": b"# old search\n",
            "requirements.txt": b"fastapi\n",
            "README.md": b"old",
        }
        for rel, data in files.items():
            with open(os.path.join(d, rel), "wb") as f:
                f.write(data)
        with open(os.path.join(d, "version.json"), "w", encoding="utf-8") as f:
            json.dump({"version": version, "app": "MY TRAVEL AI PC서버"}, f)
        with open(os.path.join(d, ".env"), "w", encoding="utf-8") as f:
            f.write("MTA_HOST=0.0.0.0\nMTA_TOKEN=SECRET_KEEP\n")
        with open(os.path.join(d, "data", "travel_data.db"), "wb") as f:
            f.write(b"SQLite format 3\x00DB_KEEP")
        with open(os.path.join(d, "backups", "travel_data-2026-12-09.db"), "wb") as f:
            f.write(b"SQLite format 3\x00BACKUP_KEEP")
        with open(os.path.join(d, "logs", "server.log"), "w", encoding="utf-8") as f:
            f.write("log line\n")
        with open(os.path.join(d, ".venv", "Scripts", "python.exe"), "wb") as f:
            f.write(b"MZVENV")
        shutil.copy2(os.path.join(HERE, "update.py"), os.path.join(d, "update.py"))
        return d

    def load_module(self, install_dir):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "mta_update_%d" % abs(hash(install_dir)), os.path.join(install_dir, "update.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_version_compare(self):
        import update as u
        self.assertEqual(u.compare_versions("V3.4.1", "V3.4"), 1)
        self.assertEqual(u.compare_versions("V3.10", "V3.9"), 1)
        self.assertEqual(u.compare_versions("V3.4", "V3.4.0"), 0)
        self.assertEqual(u.compare_versions("V3.4.1", "V3.4.1"), 0)

    def test_protected_paths(self):
        import update as u
        for p in ("data/travel_data.db", "backups/travel_data-2026-12-09.db", "logs/server.log",
                  ".env", "config.json", ".venv/Scripts/python.exe", "stop.flag", "x.db",
                  "_update_backup/1/server.py"):
            self.assertTrue(u.is_protected(p), p)
        for p in ("server.py", "update.py", "search_engine.py", "version.json",
                  "requirements.txt", "start.bat", "README.md"):
            self.assertFalse(u.is_protected(p), p)

    def test_check_and_apply_preserve(self):
        install = self.make_install("V3.4.1")
        keep = {
            ".env": md5(os.path.join(install, ".env")),
            "data/travel_data.db": md5(os.path.join(install, "data", "travel_data.db")),
            "backups/travel_data-2026-12-09.db": md5(os.path.join(install, "backups", "travel_data-2026-12-09.db")),
            "logs/server.log": md5(os.path.join(install, "logs", "server.log")),
            ".venv/Scripts/python.exe": md5(os.path.join(install, ".venv", "Scripts", "python.exe")),
        }
        self.mock.httpd.version_payload = {"version": "V3.4.2", "notes": "자동 업데이트"}
        self.mock.httpd.archive_bytes = make_archive({
            "server.py": b'APP_VERSION = "V3.4.2"\n# NEW\n',
            "search_engine.py": b"# NEW search\n",
            "requirements.txt": b"fastapi\nuvicorn\n",
            "version.json": json.dumps({"version": "V3.4.2"}).encode(),
            # 실수로 압축에 들어가도 보존되어야 하는 파일들
            "data/travel_data.db": b"SQLite format 3\x00FROM_ZIP",
            ".env": b"MTA_TOKEN=FROM_ZIP\n",
        })
        mod = self.load_module(install)
        chk = mod.check(timeout=5)
        self.assertTrue(chk["ok"], chk)
        self.assertTrue(chk["updateAvailable"])
        self.assertEqual(chk["local"], "V3.4.1")
        self.assertEqual(chk["remote"], "V3.4.2")

        res = mod.apply(timeout_version=5, timeout_zip=20)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["updated"], res)
        self.assertEqual(res["from"], "V3.4.1")
        self.assertEqual(res["to"], "V3.4.2")
        with open(os.path.join(install, "server.py"), "rb") as f:
            self.assertIn(b"NEW", f.read())
        with open(os.path.join(install, "search_engine.py"), "rb") as f:
            self.assertIn(b"NEW search", f.read())
        for rel, digest in keep.items():
            self.assertEqual(md5(os.path.join(install, rel)), digest, rel)
        with open(os.path.join(install, "version.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"], "V3.4.2")
        self.assertTrue(os.path.isfile(os.path.join(install, "_update_state.json")))
        self.assertTrue(res.get("backupDir") and os.path.isfile(os.path.join(res["backupDir"], "server.py")))
        # 다시 실행 → 이미 최신
        res2 = mod.apply(timeout_version=5, timeout_zip=20)
        self.assertTrue(res2["ok"])
        self.assertFalse(res2["updated"])
        self.assertEqual(res2.get("reason"), "latest")
        shutil.rmtree(install, ignore_errors=True)

    def test_dry_run_and_offline(self):
        install = self.make_install("V3.4.1")
        self.mock.httpd.version_payload = {"version": "V3.4.2"}
        self.mock.httpd.archive_bytes = make_archive({
            "server.py": b'APP_VERSION = "V3.4.2"\n# DRY\n',
            "version.json": json.dumps({"version": "V3.4.2"}).encode(),
        })
        mod = self.load_module(install)
        res = mod.apply(dry_run=True, timeout_version=5, timeout_zip=20)
        self.assertTrue(res["ok"])
        with open(os.path.join(install, "server.py"), "rb") as f:
            self.assertNotIn(b"DRY", f.read())
        res2 = mod.apply(force=True, timeout_version=5, timeout_zip=20)
        self.assertTrue(res2["updated"], res2)
        with open(os.path.join(install, "server.py"), "rb") as f:
            self.assertIn(b"DRY", f.read())

        os.environ["MTA_UPDATE_RAW_BASE"] = "http://127.0.0.1:9"
        try:
            off = mod.check(timeout=2)
        finally:
            os.environ["MTA_UPDATE_RAW_BASE"] = self.mock.base
        self.assertFalse(off["ok"])
        self.assertTrue(off.get("offline"))
        shutil.rmtree(install, ignore_errors=True)

    def test_bad_archive_keeps_files(self):
        install = self.make_install("V3.4.1")
        before = md5(os.path.join(install, "server.py"))
        self.mock.httpd.version_payload = {"version": "V3.4.3"}
        self.mock.httpd.archive_bytes = b"not a zip"
        mod = self.load_module(install)
        res = mod.apply(timeout_version=5, timeout_zip=10)
        self.assertFalse(res["ok"])
        self.assertEqual(md5(os.path.join(install, "server.py")), before)
        shutil.rmtree(install, ignore_errors=True)


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    unittest.main(verbosity=2)
