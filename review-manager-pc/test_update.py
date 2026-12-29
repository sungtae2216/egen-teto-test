#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
리뷰헌터 PRO PC서버 — 자동 업데이트 로직 테스트 (표준 라이브러리만)
=================================================================
  python test_update.py

검증
 1) 버전 비교(V1.2 / 1.10.0 / 같은 버전)
 2) 보존 규칙(data/·sessions/·config.json·state.json·.env·*.db)
 3) 로컬 mock GitHub(버전 파일 + main.zip)로 실제 내려받기·교체
 4) data/·config.json·sessions/·pw-profile 이 바이트 그대로 보존되는지
 5) 같은 버전이면 아무 것도 바꾸지 않음 / --force 는 다시 맞춤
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
SUBDIR = "review-manager-pc"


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
    """files: {relative path under review-manager-pc/: bytes}"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, data in files.items():
            z.writestr("egen-teto-test-main/%s/%s" % (SUBDIR, rel), data)
        # 다른 앱 폴더도 함께 (무시되어야 함)
        z.writestr("egen-teto-test-main/my-travel-pc/server.py", b"# other app")
    return buf.getvalue()


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = MockGitHub().start()
        os.environ["RHP_UPDATE_REPO"] = "sungtae2216/egen-teto-test"
        os.environ["RHP_UPDATE_BRANCH"] = "main"
        os.environ["RHP_UPDATE_SUBDIR"] = SUBDIR
        os.environ["RHP_UPDATE_RAW_BASE"] = cls.mock.base
        os.environ["RHP_UPDATE_ARCHIVE_URL"] = cls.mock.base + "/archive.zip"

    @classmethod
    def tearDownClass(cls):
        cls.mock.stop()

    # ---- 도우미: 임시 설치 폴더 ----
    def make_install(self, version="1.2.0"):
        d = tempfile.mkdtemp(prefix="rhpro-upd-")
        os.makedirs(os.path.join(d, "web", "icons"), exist_ok=True)
        os.makedirs(os.path.join(d, "data", "sessions"), exist_ok=True)
        os.makedirs(os.path.join(d, "data", "pw-profile"), exist_ok=True)
        files = {
            "server.py": b'APP_VERSION = "1.2.0"\n# old\n',
            "web/index.html": b"<html>old</html>",
            "web/icons/icon-192.png": b"PNGOLD",
            "web/local-only.css": b".x{}",
            "README.md": b"old readme",
        }
        for rel, data in files.items():
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "wb") as f:
                f.write(data)
        with open(os.path.join(d, "version.json"), "w", encoding="utf-8") as f:
            json.dump({"version": version, "app": "리뷰헌터 PRO PC서버"}, f)
        with open(os.path.join(d, "config.json"), "w", encoding="utf-8") as f:
            json.dump({"token": "SECRET_LOCAL_TOKEN", "port": 8787}, f)
        with open(os.path.join(d, "data", "state.json"), "w", encoding="utf-8") as f:
            json.dump({"revision": 7, "doc": {"applications": {"a": 1}}}, f)
        with open(os.path.join(d, "data", "sessions", "revu.json"), "w", encoding="utf-8") as f:
            json.dump({"cookies": [{"name": "SESS", "value": "KEEP_ME"}]}, f)
        with open(os.path.join(d, "data", "pw-profile", "Cookies"), "wb") as f:
            f.write(b"SQLite format 3\x00PROFILE_KEEP")
        with open(os.path.join(d, ".env"), "w", encoding="utf-8") as f:
            f.write("MTA_TOKEN=keep\n")
        # 최신 update.py 를 설치 폴더에 복사 (실제 배포 구조와 동일)
        shutil.copy2(os.path.join(HERE, "update.py"), os.path.join(d, "update.py"))
        return d

    def load_module(self, install_dir):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "rh_update_%d" % abs(hash(install_dir)), os.path.join(install_dir, "update.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    # ---- 1) 버전 비교 ----
    def test_version_compare(self):
        import update as u
        self.assertEqual(u.compare_versions("1.2.0", "1.1.0"), 1)
        self.assertEqual(u.compare_versions("1.10.0", "1.9.9"), 1)
        self.assertEqual(u.compare_versions("V3.4", "V3.4.0"), 0)
        self.assertEqual(u.compare_versions("V3.4.1", "V3.4"), 1)
        self.assertEqual(u.compare_versions("1.2.0", "1.2.0"), 0)
        self.assertEqual(u.compare_versions("", "1.0"), -1)
        # V1.3: V1.2 PC서버에서 1.3.0 으로, 1.3.0 에서 닫힌창 핫픽스 1.3.1 로 올라가는 경로
        self.assertEqual(u.compare_versions("1.3.0", "1.2.0"), 1)
        self.assertEqual(u.compare_versions("1.3", "1.3.0"), 0)
        self.assertEqual(u.compare_versions("1.3.1", "1.3.0"), 1)
        self.assertEqual(u.compare_versions("1.3", "1.3.1"), -1)
        # 1.3.1 → 렌더 핫픽스 1.3.2 → 레뷰·무신사 확장 1.4.0
        self.assertEqual(u.compare_versions("1.3.2", "1.3.1"), 1)
        self.assertEqual(u.compare_versions("1.3.2", "1.3.2"), 0)
        self.assertEqual(u.compare_versions("1.4.0", "1.3.2"), 1)
        self.assertEqual(u.compare_versions("1.4", "1.4.0"), 0)
        # 1.4.0 → 대시보드 1.5.0 → 오인식 수정 1.5.1 → 14개 앱 통합 1.6.0
        self.assertEqual(u.compare_versions("1.5.0", "1.4.0"), 1)
        self.assertEqual(u.compare_versions("1.5", "1.5.0"), 0)
        self.assertEqual(u.compare_versions("1.5.1", "1.5.0"), 1)
        self.assertEqual(u.compare_versions("1.5.1", "1.5.1"), 0)
        self.assertEqual(u.compare_versions("1.6.0", "1.5.1"), 1)
        self.assertEqual(u.compare_versions("1.6", "1.6.0"), 0)

    # ---- 1-1) 저장소의 현재 버전(V1.6.0) ----
    def test_repo_version_is_1_6_0(self):
        import update as u
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "version.json"), "r", encoding="utf-8") as f:
            ver = json.load(f)
        self.assertEqual(ver.get("version"), "1.6.0")
        with open(os.path.join(here, "server.py"), "r", encoding="utf-8") as f:
            src = f.read()
        self.assertIn('APP_VERSION = "1.6.0"', src)
        with open(os.path.join(here, "web", "version.json"), "r", encoding="utf-8") as f:
            webver = json.load(f)
        self.assertEqual(webver.get("version"), "1.6.0")
        # 1.4.0 사용자가 [🔄 PC 서버 업데이트] 로 1.5.0 을 받는 경로
        self.mock.httpd.version_payload = {"version": "1.5.0", "notes": "내 대시보드·공지 수집"}
        old = self.make_install("1.4.0")
        mod = self.load_module(old)
        res = mod.check(timeout=5)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["updateAvailable"], res)
        self.assertEqual(res["local"], "1.4.0")
        self.assertEqual(res["remote"], "1.5.0")
        # 같은 버전이면 업데이트 없음
        install = self.make_install("1.5.0")
        mod2 = self.load_module(install)
        self.mock.httpd.version_payload = {"version": "1.5.0", "notes": "same"}
        res2 = mod2.check(timeout=5)
        self.assertTrue(res2["ok"], res2)
        self.assertFalse(res2["updateAvailable"], res2)
        shutil.rmtree(old, ignore_errors=True)
        shutil.rmtree(install, ignore_errors=True)

    # ---- 2) 보존 규칙 ----
    def test_protected_paths(self):
        import update as u
        for p in ("data/state.json", "data/sessions/revu.json", "data/pw-profile/Cookies",
                  "config.json", "state.json", ".env", "stop.flag", "logs/server.log",
                  "backups/x.db", "_update_backup/20260101/server.py", "web/x.pyc"):
            self.assertTrue(u.is_protected(p), p)
        for p in ("server.py", "update.py", "web/index.html", "web/version.json",
                  "README.md", "version.json", "start.bat"):
            self.assertFalse(u.is_protected(p), p)

    # ---- 3) check ----
    def test_check_newer_and_same(self):
        install = self.make_install("1.2.0")
        mod = self.load_module(install)
        self.mock.httpd.version_payload = {"version": "1.3.0", "notes": "new"}
        res = mod.check(timeout=5)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["updateAvailable"])
        self.assertEqual(res["local"], "1.2.0")
        self.assertEqual(res["remote"], "1.3.0")
        self.mock.httpd.version_payload = {"version": "1.2.0"}
        res2 = mod.check(timeout=5)
        self.assertTrue(res2["ok"])
        self.assertFalse(res2["updateAvailable"])

    def test_check_offline(self):
        install = self.make_install()
        mod = self.load_module(install)
        os.environ["RHP_UPDATE_RAW_BASE"] = "http://127.0.0.1:9"
        try:
            res = mod.check(timeout=2)
        finally:
            os.environ["RHP_UPDATE_RAW_BASE"] = self.mock.base
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("offline"))

    # ---- 4) 실제 적용 + 보존 ----
    def test_apply_preserves_user_data(self):
        install = self.make_install("1.2.0")
        keep = {
            "config.json": md5(os.path.join(install, "config.json")),
            "data/state.json": md5(os.path.join(install, "data", "state.json")),
            "data/sessions/revu.json": md5(os.path.join(install, "data", "sessions", "revu.json")),
            "data/pw-profile/Cookies": md5(os.path.join(install, "data", "pw-profile", "Cookies")),
            ".env": md5(os.path.join(install, ".env")),
        }
        self.mock.httpd.version_payload = {"version": "1.3.0", "notes": "자동 업데이트"}
        self.mock.httpd.archive_bytes = make_archive({
            "server.py": b'APP_VERSION = "1.3.0"\n# NEW\n',
            "web/index.html": b"<html>new</html>",
            "web/new-asset.js": b"console.log('new')",
            "web/version.json": json.dumps({"version": "1.3"}).encode(),
            "version.json": json.dumps({"version": "1.3.0"}).encode(),
            "README.md": b"new readme",
            # 압축에 들어 있어도(실수로 포함) 보존되어야 함
            "data/state.json": b'{"HACK":true}',
            "config.json": b'{"token":"FROM_ZIP"}',
        })
        mod = self.load_module(install)
        res = mod.apply(timeout_version=5, timeout_zip=20)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["updated"], res)
        self.assertEqual(res["from"], "1.2.0")
        self.assertEqual(res["to"], "1.3.0")
        # 파일 교체
        with open(os.path.join(install, "server.py"), "rb") as f:
            self.assertIn(b"NEW", f.read())
        with open(os.path.join(install, "web", "index.html"), "rb") as f:
            self.assertEqual(f.read(), b"<html>new</html>")
        self.assertTrue(os.path.isfile(os.path.join(install, "web", "new-asset.js")))
        # 보존 확인 (바이트 동일)
        for rel, digest in keep.items():
            self.assertEqual(md5(os.path.join(install, rel)), digest, rel)
        with open(os.path.join(install, "config.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["token"], "SECRET_LOCAL_TOKEN")
        # 버전 파일 갱신 + 상태 기록
        with open(os.path.join(install, "version.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["version"], "1.3.0")
        self.assertTrue(os.path.isfile(os.path.join(install, "_update_state.json")))
        # 백업 생성
        self.assertTrue(res.get("backupDir") and os.path.isdir(res["backupDir"]), res.get("backupDir"))
        self.assertTrue(os.path.isfile(os.path.join(res["backupDir"], "server.py")))
        # 재실행 → 이미 최신
        os.remove(os.path.join(install, "web", "new-asset.js"))
        res2 = mod.apply(timeout_version=5, timeout_zip=20)
        self.assertTrue(res2["ok"])
        self.assertFalse(res2["updated"])
        self.assertEqual(res2.get("reason"), "latest")
        self.assertFalse(os.path.isfile(os.path.join(install, "web", "new-asset.js")))
        shutil.rmtree(install, ignore_errors=True)

    def test_dry_run_and_force(self):
        install = self.make_install("1.3.0")
        self.mock.httpd.version_payload = {"version": "1.3.0"}
        self.mock.httpd.archive_bytes = make_archive({
            "server.py": b'APP_VERSION = "1.3.0"\n# DRYRUN\n',
            "version.json": json.dumps({"version": "1.3.0"}).encode(),
        })
        mod = self.load_module(install)
        res = mod.apply(dry_run=True, timeout_version=5, timeout_zip=20)
        self.assertTrue(res["ok"])
        with open(os.path.join(install, "server.py"), "rb") as f:
            self.assertNotIn(b"DRYRUN", f.read())
        res2 = mod.apply(force=True, timeout_version=5, timeout_zip=20)
        self.assertTrue(res2["updated"], res2)
        with open(os.path.join(install, "server.py"), "rb") as f:
            self.assertIn(b"DRYRUN", f.read())
        shutil.rmtree(install, ignore_errors=True)

    def test_bad_archive_keeps_files(self):
        install = self.make_install("1.2.0")
        before = md5(os.path.join(install, "server.py"))
        self.mock.httpd.version_payload = {"version": "1.4.0"}
        self.mock.httpd.archive_bytes = b"not a zip"
        mod = self.load_module(install)
        res = mod.apply(timeout_version=5, timeout_zip=10)
        self.assertFalse(res["ok"])
        self.assertEqual(md5(os.path.join(install, "server.py")), before)
        shutil.rmtree(install, ignore_errors=True)

    def test_archive_without_subdir(self):
        install = self.make_install("1.2.0")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("egen-teto-test-main/other/server.py", b"x")
        self.mock.httpd.version_payload = {"version": "1.5.0"}
        self.mock.httpd.archive_bytes = buf.getvalue()
        mod = self.load_module(install)
        res = mod.apply(timeout_version=5, timeout_zip=10)
        self.assertFalse(res["ok"])
        self.assertIn("폴더가 없습니다", res.get("error", ""))
        shutil.rmtree(install, ignore_errors=True)


if __name__ == "__main__":
    sys.path.insert(0, HERE)
    unittest.main(verbosity=2)
