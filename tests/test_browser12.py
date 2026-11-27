"""Tests for the v0.15 build: Fyrn's browsing in the real
Forge Browser window.

1. The single-instance show ping carries the start URL; a bare
   ping is byte-for-byte the old one.
2. Window jobs: the discovery file, the token-gated
   POST /window-job route on the app's local page server, and
   the job handler's validation and fencing.
3. The window-read CLI: against a running window, launching
   one when none is running, and failing plainly when the
   window path fails.

The pure tests run under plain python (no PySide6). The Qt
tests at the bottom run under the offscreen platform when
PySide6 is present and skip otherwise: they drive the real
window against a local test site.
"""

import http.server
import io
import json
import os
import stat
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from forge.browser import app as appmod
from forge.browser import cli as climod
from forge.browser import webui as webuimod

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
# The offscreen platform has no EGL display: without these flags
# QtWebEngine's GPU process aborts the test process on teardown
# (SIGABRT after a green run). Software rendering keeps the exit
# code honest; no test depends on the GPU.
os.environ.setdefault(
    "QTWEBENGINE_CHROMIUM_FLAGS",
    "--disable-gpu --disable-software-rasterizer "
    "--disable-gpu-compositing")
os.environ.setdefault("QT_OPENGL", "software")

try:
    from PySide6 import QtCore, QtWidgets
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWebEngineCore import QWebEngineProfile
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

PUBLIC_URL = "https://93.184.216.34/"  # a public IP literal: no DNS


def _no_allow_local(test):
    """Make sure the env allow-local switch is off for a test:
    the fence must refuse local addresses on its own."""
    saved = os.environ.pop("FORGE_BROWSER_ALLOW_LOCAL", None)
    def restore():
        if saved is not None:
            os.environ["FORGE_BROWSER_ALLOW_LOCAL"] = saved
    test.addCleanup(restore)


# ------------------------------------------------------------------
# 1. The show ping payload
# ------------------------------------------------------------------

class ShowPingBytesTests(unittest.TestCase):
    def test_bare_ping_is_the_old_bytes(self):
        self.assertEqual(appmod._show_ping_bytes(), b"show")
        self.assertEqual(appmod._show_ping_bytes(None), b"show")
        self.assertEqual(appmod._show_ping_bytes(""), b"show")

    def test_url_ping_is_one_line(self):
        payload = appmod._show_ping_bytes("https://example.org/x")
        self.assertTrue(payload.startswith(b"show\t"))
        self.assertTrue(payload.endswith(b"\n"))
        self.assertEqual(payload.count(b"\n"), 1)

    def test_words_ping_keeps_the_words(self):
        payload = appmod._show_ping_bytes("some search words")
        self.assertEqual(appmod._parse_show_ping(payload),
                         "some search words")

    def test_newlines_in_url_cannot_grow_a_second_line(self):
        payload = appmod._show_ping_bytes("https://x.test/\nshow")
        self.assertEqual(payload.count(b"\n"), 1)


class ParseShowPingTests(unittest.TestCase):
    def test_bare_ping_carries_nothing(self):
        self.assertIsNone(appmod._parse_show_ping(b"show"))
        self.assertIsNone(appmod._parse_show_ping(b""))
        self.assertIsNone(appmod._parse_show_ping(b"show\n"))

    def test_tab_and_space_forms(self):
        self.assertEqual(
            appmod._parse_show_ping(b"show\thttps://example.org/\n"),
            "https://example.org/")
        self.assertEqual(
            appmod._parse_show_ping(b"show https://example.org/"),
            "https://example.org/")

    def test_junk_carries_nothing(self):
        self.assertIsNone(appmod._parse_show_ping(b"hello"))
        self.assertIsNone(appmod._parse_show_ping(None))


class _StubPageServer:
    home_url = "http://127.0.0.1:9/"

    def search_url(self, query):
        return "http://127.0.0.1:9/search?q=" + query.replace(" ", "+")


class ResolvePingUrlTests(unittest.TestCase):
    def test_full_url_passes_through(self):
        self.assertEqual(
            appmod._resolve_ping_url("https://example.org/a",
                                     _StubPageServer()),
            "https://example.org/a")

    def test_bare_host_gets_its_scheme(self):
        self.assertEqual(
            appmod._resolve_ping_url("example.org/a",
                                     _StubPageServer()),
            "https://example.org/a")

    def test_words_go_to_the_search_page(self):
        self.assertEqual(
            appmod._resolve_ping_url("two words", _StubPageServer()),
            "http://127.0.0.1:9/search?q=two+words")


# ------------------------------------------------------------------
# 2a. The discovery file
# ------------------------------------------------------------------

class DiscoveryFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="forge-jobs-file-")
        self.addCleanup(self._cleanup)
        patch = mock.patch.dict(os.environ, {"HOME": self.tmp})
        patch.start()
        self.addCleanup(patch.stop)
        self.server = types.SimpleNamespace(port=18787,
                                            token="tok123")

    def _cleanup(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_write_reads_back_with_port_and_token(self):
        self.assertTrue(appmod.write_app_jobs_file(self.server))
        path = appmod.app_jobs_path()
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(data, {"port": 18787, "token": "tok123"})

    def test_file_is_0600(self):
        self.assertTrue(appmod.write_app_jobs_file(self.server))
        mode = stat.S_IMODE(os.stat(appmod.app_jobs_path()).st_mode)
        self.assertEqual(mode, 0o600)

    def test_rewrite_tightens_wide_perms(self):
        path = appmod.app_jobs_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("{}")
        os.chmod(path, 0o644)
        self.assertTrue(appmod.write_app_jobs_file(self.server))
        mode = stat.S_IMODE(os.stat(path).st_mode)
        self.assertEqual(mode, 0o600)

    def test_remove(self):
        self.assertTrue(appmod.write_app_jobs_file(self.server))
        appmod.remove_app_jobs_file()
        self.assertFalse(os.path.exists(appmod.app_jobs_path()))
        # Removing twice is fine.
        appmod.remove_app_jobs_file()

    def test_write_failure_is_false_not_a_crash(self):
        # ~/.forge as a plain file: the directory cannot be made.
        blocker = os.path.join(self.tmp, ".forge")
        with open(blocker, "w", encoding="utf-8") as handle:
            handle.write("not a directory")
        self.assertFalse(appmod.write_app_jobs_file(self.server))

    def test_run_app_wires_write_and_remove(self):
        source = os.path.join(os.path.dirname(
            os.path.abspath(appmod.__file__)), "app.py")
        with open(source, encoding="utf-8") as handle:
            text = handle.read()
        self.assertIn("write_app_jobs_file(server)", text)
        self.assertIn("remove_app_jobs_file()", text)
        self.assertIn("_take_single_instance(start_url)", text)


# ------------------------------------------------------------------
# 2b. The job handler: validation, fencing, the answer pass-through
# ------------------------------------------------------------------

class _FakeSignal:
    def __init__(self, answer):
        self.answer = answer
        self.jobs = []

    def emit(self, job):
        self.jobs.append(job)
        job["box"]["answer"] = self.answer
        job["done"].set()


class _FakeWindow:
    def __init__(self, answer=(200, {"state": "done", "result": {}})):
        self.window_job_requested = _FakeSignal(answer)


class WindowJobHandlerTests(unittest.TestCase):
    def setUp(self):
        _no_allow_local(self)
        self.server = types.SimpleNamespace(job_handler=None)
        self.window = _FakeWindow()
        appmod._install_window_jobs(self.server, self.window)
        self.handle = self.server.job_handler

    def test_non_object_refused(self):
        status, answer = self.handle(["not", "a", "dict"])
        self.assertEqual(status, 400)
        self.assertIn("error", answer)

    def test_only_open_type(self):
        status, answer = self.handle({"type": "research",
                                      "query": "x"})
        self.assertEqual(status, 400)
        self.assertIn("open", answer["error"])

    def test_missing_url_refused(self):
        status, answer = self.handle({"type": "open"})
        self.assertEqual(status, 400)
        self.assertIn("url", answer["error"])

    def test_non_http_refused(self):
        status, answer = self.handle(
            {"type": "open", "url": "file:///etc/passwd"})
        self.assertEqual(status, 400)

    def test_local_url_fenced(self):
        status, answer = self.handle(
            {"type": "open", "url": "http://127.0.0.1:9/x"})
        self.assertEqual(status, 400)
        self.assertIn("error", answer)
        self.assertEqual(self.window.window_job_requested.jobs, [])

    def test_public_url_reaches_the_window(self):
        status, answer = self.handle({"type": "open",
                                      "url": PUBLIC_URL})
        self.assertEqual(status, 200)
        self.assertEqual(answer["state"], "done")
        jobs = self.window.window_job_requested.jobs
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["url"], PUBLIC_URL)


# ------------------------------------------------------------------
# 2c. The route on the local page server
# ------------------------------------------------------------------

def _post(port, path, body, timeout=10):
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=body,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


class WindowJobRouteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = webuimod.LocalPageServer().start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def setUp(self):
        self.server.job_handler = None

    def _url(self, token=True):
        if token:
            return f"/window-job?token={self.server.token}"
        return "/window-job"

    def test_no_handler_is_503(self):
        status, answer = _post(self.server.port, self._url(),
                               b'{"type": "open", "url": "https://x/"}')
        self.assertEqual(status, 503)
        self.assertIn("error", answer)

    def test_missing_token_is_403(self):
        self.server.job_handler = lambda payload: (
            200, {"state": "done", "result": {}})
        status, answer = _post(self.server.port, self._url(False),
                               b'{"type": "open", "url": "https://x/"}')
        self.assertEqual(status, 403)
        self.assertIn("token", answer["error"])

    def test_wrong_token_is_403(self):
        self.server.job_handler = lambda payload: (
            200, {"state": "done", "result": {}})
        status, _answer = _post(
            self.server.port, "/window-job?token=nope",
            b'{"type": "open", "url": "https://x/"}')
        self.assertEqual(status, 403)

    def test_token_in_body_works(self):
        seen = {}

        def handler(payload):
            seen.update(payload)
            return 200, {"state": "done", "result": {"ok": True}}

        self.server.job_handler = handler
        body = json.dumps({"type": "open", "url": "https://x/",
                           "token": self.server.token}).encode()
        status, answer = _post(self.server.port, "/window-job", body)
        self.assertEqual(status, 200)
        self.assertEqual(answer["state"], "done")
        self.assertEqual(seen["url"], "https://x/")

    def test_job_passes_through(self):
        self.server.job_handler = lambda payload: (
            200, {"state": "done",
                  "result": {"final_url": payload["url"]}})
        status, answer = _post(
            self.server.port, self._url(),
            b'{"type": "open", "url": "https://example.org/"}')
        self.assertEqual(status, 200)
        self.assertEqual(answer["result"]["final_url"],
                         "https://example.org/")

    def test_bad_json_is_400(self):
        self.server.job_handler = lambda payload: (200, {})
        status, answer = _post(self.server.port, self._url(),
                               b"this is not json")
        self.assertEqual(status, 400)
        self.assertIn("error", answer)

    def test_handler_error_status_passes_through(self):
        self.server.job_handler = lambda payload: (
            400, {"error": "an open job needs a url"})
        status, answer = _post(self.server.port, self._url(),
                               b'{"type": "open"}')
        self.assertEqual(status, 400)
        self.assertEqual(answer["error"], "an open job needs a url")

    def test_unknown_post_path_is_404(self):
        status, answer = _post(self.server.port, "/nope", b"{}")
        self.assertEqual(status, 404)


# ------------------------------------------------------------------
# 3. The window-read CLI
# ------------------------------------------------------------------

_DONE_RESULT = {
    "final_url": "https://93.184.216.34/",
    "title": "Example Domain",
    "markdown": "# Example Domain\n\nThis domain is for examples.",
    "truncated": False,
    "markdown_path": "/tmp/page.md",
    "screenshot_path": "/tmp/shot.png",
}


class WindowReadCliTests(unittest.TestCase):
    def setUp(self):
        _no_allow_local(self)
        self.tmp = tempfile.mkdtemp(prefix="forge-window-read-")
        self.addCleanup(self._cleanup)
        patch = mock.patch.dict(os.environ, {"HOME": self.tmp})
        patch.start()
        self.addCleanup(patch.stop)
        self.server = webuimod.LocalPageServer().start()
        self.addCleanup(self.server.stop)
        self.launched = []

    def _cleanup(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_discovery(self, server=None):
        server = server or self.server
        path = os.path.join(self.tmp, ".forge", "app-jobs.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"port": server.port, "token": server.token},
                      handle)

    def _run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = climod.main(argv)
        return rc, out.getvalue(), err.getvalue()

    def test_reads_from_the_running_window(self):
        self.server.job_handler = lambda payload: (
            200, {"state": "done", "result": dict(_DONE_RESULT)})
        self._write_discovery()
        rc, out, _err = self._run_cli(
            ["window-read", PUBLIC_URL, "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["url"], PUBLIC_URL)
        self.assertEqual(data["final_url"], PUBLIC_URL)
        self.assertEqual(data["title"], "Example Domain")
        self.assertIn("Example Domain", data["markdown"])
        self.assertEqual(data["screenshot_path"], "/tmp/shot.png")
        self.assertEqual(data["markdown_path"], "/tmp/page.md")
        self.assertFalse(data["truncated"])

    def test_plain_output_like_fetch(self):
        self.server.job_handler = lambda payload: (
            200, {"state": "done", "result": dict(_DONE_RESULT)})
        self._write_discovery()
        rc, out, _err = self._run_cli(["window-read", PUBLIC_URL])
        self.assertEqual(rc, 0)
        self.assertIn("# Example Domain", out)
        self.assertIn("Source: https://93.184.216.34/", out)
        self.assertIn("This domain is for examples.", out)

    def test_failed_job_exits_nonzero_with_the_reason(self):
        self.server.job_handler = lambda payload: (
            200, {"state": "failed",
                  "error": "the page wants a login; its tab is "
                           "open in the window"})
        self._write_discovery()
        rc, _out, err = self._run_cli(
            ["window-read", PUBLIC_URL, "--json"])
        self.assertEqual(rc, 2)
        self.assertIn("the page wants a login", err)

    def test_local_url_refused_without_allow_local(self):
        self._write_discovery()
        rc, _out, err = self._run_cli(
            ["window-read", "http://127.0.0.1:9/x", "--json"])
        self.assertEqual(rc, 2)
        self.assertIn("Forge Browser:", err)

    def test_launches_the_window_when_none_is_running(self):
        def fake_launch(url):
            self.launched.append(url)
            self.server.job_handler = lambda payload: (
                200, {"state": "done", "result": dict(_DONE_RESULT)})
            self._write_discovery()

        with mock.patch.object(climod, "_launch_app_detached",
                               fake_launch):
            rc, out, _err = self._run_cli(
                ["window-read", PUBLIC_URL, "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.launched, [PUBLIC_URL])
        self.assertEqual(json.loads(out)["title"], "Example Domain")

    def test_window_that_never_comes_up_fails_plainly(self):
        with mock.patch.object(climod, "_launch_app_detached",
                               lambda url: self.launched.append(url)), \
                mock.patch.object(climod, "_WINDOW_LAUNCH_WAIT_S", 1):
            rc, _out, err = self._run_cli(
                ["window-read", PUBLIC_URL, "--json"])
        self.assertEqual(rc, 2)
        self.assertIn("could not be started", err)

    def test_stale_discovery_file_falls_back_to_launch(self):
        # A discovery file pointing at a dead port: the app is
        # gone, so window-read launches a fresh window.
        import socket
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        dead_port = sock.getsockname()[1]
        sock.close()
        path = os.path.join(self.tmp, ".forge", "app-jobs.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"port": dead_port, "token": "stale"}, handle)

        def fake_launch(url):
            self.launched.append(url)
            self.server.job_handler = lambda payload: (
                200, {"state": "done", "result": dict(_DONE_RESULT)})
            self._write_discovery()

        with mock.patch.object(climod, "_launch_app_detached",
                               fake_launch):
            rc, _out, _err = self._run_cli(
                ["window-read", PUBLIC_URL, "--json"])
        self.assertEqual(rc, 0)
        self.assertEqual(self.launched, [PUBLIC_URL])


# ------------------------------------------------------------------
# Qt: the real window, driven against a local test site
# ------------------------------------------------------------------

_PAGE_HTML = """<!doctype html><html><head>
<title>Window Job Test Page</title></head><body>
<h1>Window Job Test Page</h1>
<p>A window job read this page in the real browser window. The
point of the page is to be read: it carries a heading, several
paragraphs, and enough plain text that nothing about it looks
like a gate or a form.</p>
<p>Browsing in the window means the person can watch the tab
open, see the page land, and take the tab over at any moment,
because the tab is a real tab in their own browser, not a
picture of one sent from somewhere else.</p>
<p>When the read finishes, the tab stays open. The markdown
travels back to the program that asked; the page stays with
the person.</p>
</body></html>"""

_LOGIN_HTML = """<!doctype html><html><head>
<title>Sign in</title></head><body>
<form action="/login" method="post">
<label>User <input type="text" name="user"></label>
<label>Pass <input type="password" name="pw"></label>
<button type="submit">Sign in</button>
</form>
<p>Sign in to continue</p>
</body></html>"""


class _SiteHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/jump":
            self.send_response(302)
            self.send_header("Location", "/page")
            self.end_headers()
            return
        body = _LOGIN_HTML if self.path == "/login" else _PAGE_HTML
        raw = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class WindowJobQtTests(unittest.TestCase):
    window = None
    server = None
    app = None
    home = None
    site = None
    _patches = []

    @classmethod
    def setUpClass(cls):
        import shutil
        cls._shutil = shutil
        cls.home = tempfile.mkdtemp(prefix="forge-qt-home-v15-")
        cls._patches = [
            mock.patch.dict(os.environ, {
                "HOME": cls.home,
                "FORGE_BROWSER_ALLOW_LOCAL": "1"}),
        ]
        for patch in cls._patches:
            patch.start()
        cls.site = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), _SiteHandler)
        cls.site_port = cls.site.server_address[1]
        cls.site_thread = threading.Thread(
            target=cls.site.serve_forever, daemon=True)
        cls.site_thread.start()
        app = QtWidgets.QApplication.instance()
        if app is None:
            app = QtWidgets.QApplication([])
        cls.app = app
        cls.server = webuimod.LocalPageServer().start()
        profile = QWebEngineProfile("forge-qt-tests-v15")
        cls.window = appmod.create_window(
            cls.server, profile, cls.server.home_url)
        cls.window.resize(1200, 800)
        cls.window.show()
        cls._pump(1.0)

    @classmethod
    def tearDownClass(cls):
        if cls.window is not None:
            cls.window.close()
        if cls.server is not None:
            cls.server.stop()
        if cls.site is not None:
            cls.site.shutdown()
            cls.site.server_close()
        for patch in cls._patches:
            patch.stop()
        cls._shutil.rmtree(cls.home, ignore_errors=True)

    @classmethod
    def _pump(cls, seconds):
        end = time.time() + seconds
        while time.time() < end:
            cls.app.processEvents()
            time.sleep(0.05)

    @classmethod
    def _wait_for(cls, predicate, timeout=15.0):
        end = time.time() + timeout
        while time.time() < end:
            cls.app.processEvents()
            if predicate():
                return True
            time.sleep(0.05)
        cls.app.processEvents()
        return predicate()

    def _url(self, path):
        return f"http://127.0.0.1:{self.site_port}{path}"

    def _run_job(self, payload, timeout=60.0):
        box = {}

        def call():
            box["answer"] = self.server.job_handler(payload)

        thread = threading.Thread(target=call, daemon=True)
        thread.start()
        end = time.time() + timeout
        while thread.is_alive() and time.time() < end:
            self.app.processEvents()
            time.sleep(0.05)
        self.assertFalse(thread.is_alive(),
                         "the window job did not finish")
        return box["answer"]

    def test_job_reads_page_in_agent_tab(self):
        before = self.window.tabs.count()
        status, answer = self._run_job(
            {"type": "open", "url": self._url("/page")})
        self.assertEqual(status, 200)
        self.assertEqual(answer["state"], "done", answer)
        result = answer["result"]
        self.assertEqual(result["final_url"], self._url("/page"))
        self.assertEqual(result["title"], "Window Job Test Page")
        self.assertIn("A window job read this page",
                      result["markdown"])
        self.assertFalse(result["truncated"])
        # The files: full markdown and a real PNG screenshot.
        with open(result["markdown_path"], encoding="utf-8") as fh:
            self.assertIn("A window job read this page", fh.read())
        with open(result["screenshot_path"], "rb") as fh:
            self.assertEqual(fh.read(8), b"\x89PNG\r\n\x1a\n")
        # The tab: new, current, and marked as an agent tab.
        self.assertEqual(self.window.tabs.count(), before + 1)
        current = self.window.tabs.currentWidget()
        self.assertEqual(current.url().toString(),
                         self._url("/page"))
        index = self.window.tabs.currentIndex()
        self.assertTrue(
            self.window.tabs.tabText(index).startswith("🤖"),
            self.window.tabs.tabText(index))

    def test_job_reports_the_redirect_final_url(self):
        _status, answer = self._run_job(
            {"type": "open", "url": self._url("/jump")})
        self.assertEqual(answer["state"], "done", answer)
        self.assertEqual(answer["result"]["final_url"],
                         self._url("/page"))

    def test_barrier_job_fails_and_the_tab_stays_open(self):
        before = self.window.tabs.count()
        _status, answer = self._run_job(
            {"type": "open", "url": self._url("/login")})
        self.assertEqual(answer["state"], "failed", answer)
        self.assertIn("login", answer["error"])
        # The handoff: the tab is still there for the person.
        self.assertEqual(self.window.tabs.count(), before + 1)
        current = self.window.tabs.currentWidget()
        self.assertEqual(current.url().toString(),
                         self._url("/login"))

    def test_cli_window_read_against_the_real_window(self):
        self.assertTrue(appmod.write_app_jobs_file(self.server))
        box = {}
        out = io.StringIO()

        def call():
            with redirect_stdout(out):
                box["rc"] = climod.main(
                    ["window-read", self._url("/page"), "--json",
                     "--allow-local"])

        thread = threading.Thread(target=call, daemon=True)
        thread.start()
        end = time.time() + 60
        while thread.is_alive() and time.time() < end:
            self.app.processEvents()
            time.sleep(0.05)
        self.assertFalse(thread.is_alive(),
                         "window-read did not finish")
        self.assertEqual(box["rc"], 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["title"], "Window Job Test Page")
        self.assertIn("A window job read this page",
                      data["markdown"])
        self.assertTrue(os.path.isfile(data["screenshot_path"]))

    # -- the show ping against the real window --------------------

    def _ping(self, payload):
        name = "forge-browser-v15-tests"
        QLocalServer.removeServer(name)
        ping_server = QLocalServer()
        self.assertTrue(ping_server.listen(name))
        ping_server.newConnection.connect(
            lambda: appmod._handle_show_request(ping_server,
                                                self.window))
        try:
            sock = QLocalSocket()
            sock.connectToServer(name)
            self.assertTrue(sock.waitForConnected(2000))
            sock.write(payload)
            sock.waitForBytesWritten(2000)
            sock.disconnectFromServer()
            self._pump(0.5)
        finally:
            ping_server.close()
            QLocalServer.removeServer(name)

    def test_show_ping_with_url_opens_a_tab(self):
        before = self.window.tabs.count()
        self._ping(appmod._show_ping_bytes(self._url("/page")))
        self.assertTrue(self._wait_for(
            lambda: self.window.tabs.count() == before + 1))
        current = self.window.tabs.currentWidget()
        self.assertEqual(current.url().toString(),
                         self._url("/page"))

    def test_show_ping_with_words_opens_the_search_page(self):
        before = self.window.tabs.count()
        self._ping(appmod._show_ping_bytes("window job words"))
        self.assertTrue(self._wait_for(
            lambda: self.window.tabs.count() == before + 1))

        def on_search_page():
            current = self.window.tabs.currentWidget()
            return (current is not None
                    and "/search?q=" in current.url().toString())

        # The tab opens at once; its URL commits when the
        # search page starts loading, which can take a moment.
        self.assertTrue(self._wait_for(on_search_page,
                                       timeout=30.0))

    def test_bare_show_ping_opens_nothing(self):
        before = self.window.tabs.count()
        self._ping(b"show")
        self._pump(1.0)
        self.assertEqual(self.window.tabs.count(), before)


if __name__ == "__main__":
    unittest.main()
