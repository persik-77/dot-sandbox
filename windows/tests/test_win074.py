"""Windows port regression tests. Real OS checks plus synthetic fixtures."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from windows import attach, autopilot, autostart, clients, documents, existing, mcp, origin, preflight, provider, sandbox, update, vision, watcher
from windows.fixtures.serve_contract import start as start_contract
from windows.win_os import ExclusiveLock, atomic_write, ensure_private_dir, loopback_listeners, require_unique_loopback


class Win074Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="win074-"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_t01_atomic_write_unicode_spaces_crlf(self):
        folder = self.tmp / "dir with spaces" / "каталог"
        path = folder / "файл.txt"
        atomic_write(path, "привет\r\nline2\r\n")
        data = path.read_bytes()
        self.assertIn("привет".encode("utf-8"), data)
        self.assertTrue(path.exists())

    def test_t02_winerror32_retry_replace(self):
        path = self.tmp / "boundary"
        atomic_write(path, b"one")
        handle = open(path, "rb")
        try:
            # Holding the destination open makes replace fail with WinError 32 until closed.
            started = time.time()
            def closer():
                time.sleep(0.15)
                handle.close()
            threading.Thread(target=closer, daemon=True).start()
            atomic_write(path, b"two")
            self.assertGreaterEqual(time.time() - started, 0.1)
            self.assertEqual(path.read_bytes(), b"two")
        finally:
            if not handle.closed:
                handle.close()

    def test_t03_exclusive_lock(self):
        lock_path = self.tmp / "x.lock"
        first = ExclusiveLock(lock_path)
        first.acquire()
        second = ExclusiveLock(lock_path)
        with self.assertRaises(BlockingIOError):
            second.acquire()
        first.release()
        second.acquire()
        second.release()

    def test_t04_private_acl(self):
        path = ensure_private_dir(self.tmp / "private")
        from windows.win_os import private_ok
        self.assertTrue(private_ok(path))

    def test_t05_loopback_owner(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        port = sock.getsockname()[1]
        try:
            row = require_unique_loopback(port, pid=os.getpid())
            self.assertEqual(row["addr"], "127.0.0.1")
            self.assertEqual(len(loopback_listeners(port)), 1)
        finally:
            sock.close()

    def test_t06_preflight_and_wsl_class(self):
        data = preflight.collect()
        self.assertTrue(data["windows"])
        self.assertIn(data["wsl"]["reason"], ("stub_optional_component_missing", "no_distro", "usable"))
        self.assertTrue(data["fixtures"]["lock_exclusive"])
        self.assertTrue(data["fixtures"]["loopback_unique"])
        self.assertTrue(data["fixtures"]["spaces_unicode"])

    def test_t07_existing_persist_windows(self):
        path = existing.persist(self.tmp / "chat", "a" * 64)
        self.assertEqual(path.read_text(encoding="ascii"), "a" * 64)

    def _chrome(self):
        env = os.environ.get("DOT_WIN_CHROME")
        if env and Path(env).is_file():
            return env
        meta = Path(__file__).resolve().parents[3] / "cft" / "cft-meta.json"
        # tests live in <scratch>/work/windows/tests; chrome is <scratch>/cft
        scratch = Path(__file__).resolve().parents[3]
        for candidate in (
            scratch / "cft" / "cft-meta.json",
            Path(os.environ.get("DOT_WIN_CFT_META", "")),
        ):
            if candidate.is_file():
                return json.loads(candidate.read_text(encoding="utf-8"))["exe"]
        found = list(scratch.glob("cft/**/chrome.exe"))
        if found:
            return str(found[0])
        self.skipTest("Chrome for Testing missing")

    def _browser_provider(self):
        from windows.posix_compat import install
        install()
        os.environ["DOT_WIN_TEST_TRANSPORT"] = "1"
        httpd, https_port = start_contract(self.tmp / "certs")
        os.environ["DOT_WIN_TEST_HTTPS_PORT"] = str(https_port)
        home = self.tmp / "prov"
        provider.prepare_home(home)
        sys.path.insert(0, str(ROOT / "provider061"))
        import binding071
        from unittest.mock import patch
        self.local_url = f"http://127.0.0.1:{https_port}/dots/win074"
        origin_override = patch.object(binding071, "test_origin", return_value=self.local_url)
        origin_override.start()
        self.addCleanup(origin_override.stop)
        binding071.remember(home, self.local_url)
        state = provider.start(home, 0, chrome_exe=self._chrome())
        self.assertIn("provider061", provider.start.shared["transport_file"].replace("\\", "/"))
        self.assertEqual(provider.start.shared["submit"].__qualname__, "Browser._submit")
        return httpd, state

    def _chat(self, state, payload, key, timeout=60):
        req = urllib.request.Request(
            f"http://127.0.0.1:{state.port}/v1/chat/completions",
            data=json.dumps(payload).encode(),
        )
        req.add_header("Authorization", "Bearer " + state.key)
        req.add_header("Content-Type", "application/json")
        req.add_header("Idempotency-Key", key)
        req.add_header("X-Dot-Binding", "chat-" + key)
        with urllib.request.urlopen(req, timeout=timeout) as reply:
            return reply.status, reply.read()

    def test_t08_provider_models_stream_tools_idempotency(self):
        httpd, state = self._browser_provider()
        port = state.port
        key = state.key
        def call(path, payload=None, headers=None, timeout=60):
            data = None if payload is None else json.dumps(payload).encode()
            req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data)
            req.add_header("Authorization", "Bearer " + key)
            if headers:
                for k, v in headers.items():
                    req.add_header(k, v)
            if data:
                req.add_header("Content-Type", "application/json")
            with urllib.request.urlopen(req, timeout=timeout) as reply:
                return reply.status, reply.read()
        try:
            status, body = call("/v1/models")
            models = json.loads(body)["data"]
            import api071
            self.assertEqual({item["id"] for item in models}, set(api071.MODELS) | {api071.AUTO_MODEL})
            self.assertEqual(len(models), len(api071.MODELS) + 1)
            prompt = "READY"
            status, body = call("/v1/chat/completions", {
                "model": "astra-6.2-ultra",
                "messages": [{"role": "user", "content": prompt}],
            }, {"Idempotency-Key": "k1", "X-Dot-Binding": "chat-1"})
            first = json.loads(body)
            text = first["choices"][0]["message"]["content"]
            self.assertTrue(text.startswith("answer "))
            self.assertNotIn(prompt, text)
            self.assertFalse(text.startswith("FIXTURE:"))
            self.assertFalse(text.startswith("REPLY "))
            status, body = call("/v1/chat/completions", {
                "model": "astra-6.2-ultra",
                "messages": [{"role": "user", "content": prompt}],
            }, {"Idempotency-Key": "k1", "X-Dot-Binding": "chat-1"})
            self.assertEqual(json.loads(body)["id"], first["id"])
            status, body = call("/v1/chat/completions", {
                "model": "astra-6.2-high",
                "stream": True,
                "messages": [{"role": "user", "content": "stream please"}],
            }, {"Idempotency-Key": "k2", "X-Dot-Binding": "chat-stream"})
            self.assertIn(b"data: [DONE]", body)
            self.assertGreaterEqual(body.count(b"data: "), 3)
            status, body = call("/v1/chat/completions", {
                "model": "astra-6.2-max",
                "messages": [{"role": "user", "content": "please use a tool"}],
                "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}],
            }, {"Idempotency-Key": "k3", "X-Dot-Binding": "chat-2"})
            tool = json.loads(body)
            call_id = tool["choices"][0]["message"]["tool_calls"][0]["id"]
            status, body = call("/v1/chat/completions", {
                "model": "astra-6.2-max",
                "messages": [
                    {"role": "user", "content": "please use a tool"},
                    {"role": "assistant", "tool_calls": tool["choices"][0]["message"]["tool_calls"]},
                    {"role": "tool", "tool_call_id": call_id, "content": "ok"},
                ],
                "tools": [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}],
            }, {"Idempotency-Key": "k4", "X-Dot-Binding": "chat-2"})
            self.assertEqual(json.loads(body)["choices"][0]["message"]["content"], "continued")
            with self.assertRaises(Exception):
                call("/v1/chat/completions", {
                    "model": "astra-6.2-ultra",
                    "messages": [{"role": "user", "content": "HOLD"}],
                }, {"Idempotency-Key": "k5", "X-Dot-Binding": "chat-hold"}, timeout=8)
            with self.assertRaises(Exception):
                call("/v1/chat/completions", {
                    "model": "astra-6.2-ultra",
                    "messages": [{"role": "user", "content": "again"}],
                }, {"Idempotency-Key": "k6", "X-Dot-Binding": "chat-hold"}, timeout=8)
        finally:
            provider.stop(state)
            httpd.shutdown()
            httpd.server_close()

    def test_t09_clients_disposable(self):
        for name in clients.CLIENTS:
            path = clients.write_disposable(self.tmp / name, name, 18861)
            self.assertTrue(path.exists())
            self.assertNotIn(str(Path.home() / ".hermes"), str(path))

    def test_t10_sandbox_stage_and_refuse_host_exec(self):
        src = self.tmp / "proj"
        src.mkdir()
        (src / "sums.py").write_text("print(1)\n", encoding="utf-8")
        manifest = sandbox.stage_files(src, ["sums.py"], self.tmp / "stage")
        self.assertFalse(manifest["host_execution"])
        plan = sandbox.plan_wsl_copy(self.tmp / "stage")
        self.assertEqual(plan["forbidden_mount"], "/mnt/c")
        self.assertIn("--network=none", plan["docker_flags"])
        contract = sandbox.try_wsl_isolation()
        self.assertFalse(contract["host_execution"])
        if not contract["usable"]:
            self.assertFalse(contract.get("ran", False))

    def test_t11_autopilot_created_not_run(self):
        root = self.tmp / "ap"
        item = autopilot.start(root, "demo", "goal")
        self.assertEqual(item["state"], "CREATED")
        self.assertFalse(item["executed"])
        blocked = autopilot.run_blocked(root, item["task_id"])
        self.assertEqual(blocked["status"], "BLOCKED")

    def test_t12_autostart_xml_no_register(self):
        path = autostart.write_task(self.tmp / "task", sys.executable, "-c pass", str(self.tmp))
        self.assertTrue(autostart.validate(path))
        text = path.read_text(encoding="utf-8")
        self.assertIn("LogonTrigger", text)
        self.assertNotIn("HighestAvailable", text)

    def test_t13_update_rollback_fixture(self):
        fix = self.tmp / "fix"
        update.make_fixture(fix, "0.7.4win", "one\n")
        state = self.tmp / "sel"
        first = update.apply_fixture(fix, state)
        self.assertEqual(first["active"], "0.7.4win")
        update.make_fixture(fix, "0.7.4win2", "two\n")
        update.apply_fixture(fix, state)
        rolled = update.rollback_fixture(state)
        self.assertEqual(rolled["version"], "0.7.4win")

    def test_t14_watcher_hold(self):
        info = watcher.status()
        self.assertEqual(info["state"], "HOLD")
        self.assertFalse(info["windows_native"])
        self.assertIn("AT-SPI / D-Bus session", info["requires"])

    def test_t15_attach_rejects_missing_profile(self):
        with self.assertRaises(Exception):
            attach.Lease(self.tmp / "missing-profile")

    def test_t16_document_fixture(self):
        text = (ROOT / "windows" / "fixtures" / "document.txt").read_text(encoding="utf-8")
        self.assertIn("synthetic document fixture", text)
        extracted = documents.extract(ROOT / "windows" / "fixtures" / "document.txt")
        self.assertTrue(extracted["ok"])
        self.assertIn("synthetic document fixture", extracted["text"])

    def test_t17_mcp_probe_no_tunnel(self):
        info = mcp.probe()
        self.assertFalse(info["external_tunnel_started"])
        self.assertFalse(info["public_port"])
        if not info["wsl"]["usable"]:
            self.assertFalse(info["ready"])
            self.assertTrue(info["blocker"])

    def test_t18_provider_background_lifecycle(self):
        home = self.tmp / "provider"
        cli = ROOT / "tests" / "port074_local.py"
        from windows.posix_compat import install
        install()
        os.environ["DOT_WIN_PROVIDER_HOME"] = str(home)
        os.environ["DOT_WIN_TEST_TRANSPORT"] = "1"
        os.environ["DOT_WIN_CHROME"] = self._chrome()
        httpd, https_port = start_contract(self.tmp / "certs-bg")
        os.environ["DOT_WIN_TEST_HTTPS_PORT"] = str(https_port)
        provider.prepare_home(home)
        sys.path.insert(0, str(ROOT / "provider061"))
        import binding071
        from unittest.mock import patch
        self.local_url = f"http://127.0.0.1:{https_port}/dots/win074"
        origin_override = patch.object(binding071, "test_origin", return_value=self.local_url)
        origin_override.start()
        self.addCleanup(origin_override.stop)
        binding071.remember(home, self.local_url)
        try:
            first = provider.spawn_background(home, 0, cli)
            self.assertTrue(first.get("pid"))
            second = provider.spawn_background(home, 0, cli)
            self.assertTrue(second.get("reused"))
            self.assertEqual(int(second["pid"]), int(first["pid"]))
            key = (home / "key").read_text(encoding="utf-8").strip()
            req = urllib.request.Request(f"http://127.0.0.1:{first['port']}/health")
            req.add_header("Authorization", "Bearer " + key)
            with urllib.request.urlopen(req, timeout=5) as reply:
                self.assertEqual(reply.status, 200)
            stopped = provider.stop_background(home)
            self.assertTrue(stopped["stopped"])
        finally:
            os.environ.pop("DOT_WIN_PROVIDER_HOME", None)
            try:
                provider.stop_background(home)
            except Exception:
                pass
            httpd.shutdown()
            httpd.server_close()

    def test_t19_vision_png_header(self):
        shot = self.tmp / "x.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 40)
        info = vision.describe_screenshot(shot)
        self.assertTrue(info["ok"])
        self.assertFalse(info["live_dot"])

    def test_t20_origin_rules(self):
        self.assertTrue(origin.production_ok("https://chatgpt.com/dots/abc"))
        self.assertFalse(origin.production_ok("http://127.0.0.1:9/live_chat.html"))
        os.environ.pop("DOT_WIN_TEST_TRANSPORT", None)
        self.assertFalse(origin.allowed_page("http://127.0.0.1:9/live_chat.html"))
        sys.path.insert(0, str(ROOT / "provider061"))
        import binding071
        self.assertIsNone(binding071.DOT.fullmatch("http://127.0.0.1:9/dots/win074"))
        self.assertIsNone(binding071.DOT.fullmatch("https://evil.example/dots/x"))
        self.assertTrue(binding071.DOT.fullmatch("https://chatgpt.com/dots/win074"))

    def test_t21_vision_upload_readback(self):
        httpd, state = self._browser_provider()
        import io
        from PIL import Image
        buf_png = io.BytesIO()
        Image.new("RGB", (2, 2), (12, 34, 56)).save(buf_png, format="PNG")
        png = buf_png.getvalue()
        import base64
        payload = {
            "model": "astra-6.2-ultra",
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "look"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}},
            ]}],
        }
        req = urllib.request.Request(f"http://127.0.0.1:{state.port}/v1/chat/completions", data=json.dumps(payload).encode())
        req.add_header("Authorization", "Bearer " + state.key)
        req.add_header("Content-Type", "application/json")
        req.add_header("Idempotency-Key", "vis1")
        req.add_header("X-Dot-Binding", "chat-vis")
        try:
            with urllib.request.urlopen(req, timeout=60) as reply:
                body = json.loads(reply.read())
            text = body["choices"][0]["message"]["content"]
            self.assertIn("bytes ", text)
            self.assertRegex(text, r"bytes [0-9]+ [0-9a-f]{16}")
            self.assertNotIn("look", text)
        finally:
            provider.stop(state)
            httpd.shutdown()
            httpd.server_close()

    def test_t22_unavailable_backend_fails_closed(self):
        home = self.tmp / "nobrowser"
        previous_transport = os.environ.pop("DOT_WIN_TEST_TRANSPORT", None)
        previous_chrome = os.environ.get("DOT_WIN_CHROME")
        missing = str(self.tmp / "missing-chrome.exe")
        try:
            with self.assertRaises(Exception):
                provider.start(home, 0, chrome_exe=missing)
        finally:
            if previous_chrome is None:
                os.environ.pop("DOT_WIN_CHROME", None)
            else:
                os.environ["DOT_WIN_CHROME"] = previous_chrome
            if previous_transport is not None:
                os.environ["DOT_WIN_TEST_TRANSPORT"] = previous_transport

    def test_t23_wsl_execute_fails_closed_on_stub(self):
        src = self.tmp / "proj"
        src.mkdir()
        (src / "sums.py").write_text("print(1)\n", encoding="utf-8")
        sandbox.stage_files(src, ["sums.py"], self.tmp / "stage")
        result = sandbox.execute_task(self.tmp / "stage", "python -B sums.py")
        self.assertFalse(result["host_execution"])
        if not sandbox.wsl_contract()["usable"]:
            self.assertFalse(result["ran"])
            self.assertEqual(result["status"], "BLOCKED")
        blocked = autopilot.run_task(self.tmp / "ap2", stage_dir=self.tmp / "stage")
        if not sandbox.wsl_contract()["usable"]:
            self.assertEqual(blocked["status"], "BLOCKED")

    def test_t24_incremental_stream_before_completion(self):
        import http.client
        httpd, state = self._browser_provider()
        port = state.port
        payload = json.dumps({
            "model": "astra-6.2-high",
            "stream": True,
            "messages": [{"role": "user", "content": "stream please"}],
        }).encode()
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
        try:
            conn.request("POST", "/v1/chat/completions", body=payload, headers={
                "Authorization": "Bearer " + state.key,
                "Content-Type": "application/json",
                "Idempotency-Key": "stream-inc",
                "X-Dot-Binding": "chat-stream-inc",
            })
            reply = conn.getresponse()
            self.assertEqual(reply.status, 200)
            first = None
            saw_done = False
            buf = b""
            deadline = time.time() + 20
            while time.time() < deadline:
                piece = reply.read(1)
                if not piece:
                    break
                buf += piece
                if first is None and b"\n\n" in buf:
                    for line in buf.split(b"data: ")[1:]:
                        if b"\n\n" not in line:
                            continue
                        line = line.split(b"\n\n", 1)[0]
                        if not line or line == b"[DONE]":
                            continue
                        event = json.loads(line)
                        content = event["choices"][0]["delta"].get("content") or ""
                        if content:
                            first = content
                            self.assertLess(len(content), len("answer 0123456789abcdef"))
                            self.assertNotIn("[DONE]", buf.decode("utf-8", "replace"))
                            break
                if b"data: [DONE]" in buf:
                    saw_done = True
                    break
            self.assertIsNotNone(first)
            self.assertTrue(saw_done)
            assembled = ""
            for raw in buf.decode("utf-8").split("data: "):
                raw = raw.strip()
                if not raw or raw == "[DONE]":
                    continue
                event = json.loads(raw.split("\n", 1)[0])
                assembled += (event.get("choices") or [{}])[0].get("delta", {}).get("content") or ""
            self.assertTrue(assembled.startswith("answer "))
            self.assertNotEqual(first, assembled)
            self.assertNotIn("stream please", assembled)
        finally:
            conn.close()
            provider.stop(state)
            httpd.shutdown()
            httpd.server_close()

    def test_t25_history_isolation_and_unique_tab(self):
        httpd, state = self._browser_provider()
        try:
            status, body = self._chat(state, {
                "model": "astra-6.2-ultra",
                "messages": [{"role": "user", "content": "history-check"}],
            }, "hist1")
            text = json.loads(body)["choices"][0]["message"]["content"]
            self.assertTrue(text.startswith("answer "))
            self.assertNotIn("history-check", text)
            status, body = self._chat(state, {
                "model": "astra-6.2-ultra",
                "messages": [{"role": "user", "content": "second turn"}],
            }, "hist2")
            second = json.loads(body)["choices"][0]["message"]["content"]
            self.assertTrue(second.startswith("answer "))
            self.assertNotEqual(second, text)
            pages = [p for p in state.driver.context.pages if not p.is_closed()]
            self.assertEqual(len(pages), 1)
            self.assertEqual(pages[0].url, self.local_url)
        finally:
            provider.stop(state)
            httpd.shutdown()
            httpd.server_close()

    def test_t26_uncertain_one_submission_after_reconnect(self):
        httpd, state = self._browser_provider()
        home = state.home
        try:
            with self.assertRaises(Exception):
                self._chat(state, {
                    "model": "astra-6.2-ultra",
                    "messages": [{"role": "user", "content": "HOLD once"}],
                }, "hang1", timeout=8)
            self.assertTrue(any(home.glob("*")))
            count = self._submission_count(state)
            self.assertEqual(count, 1)
            provider.stop(state)
            state = provider.start(home, 0, chrome_exe=self._chrome())
            with self.assertRaises(Exception):
                self._chat(state, {
                    "model": "astra-6.2-ultra",
                    "messages": [{"role": "user", "content": "again"}],
                }, "hang2", timeout=8)
            self.assertEqual(self._submission_count(state), 1)
        finally:
            try:
                provider.stop(state)
            except Exception:
                pass
            httpd.shutdown()
            httpd.server_close()

    def _submission_count(self, state):
        import asyncio
        async def read():
            return await state.driver.page.evaluate("() => window.__dotSubmissions()")
        return asyncio.run_coroutine_threadsafe(read(), state.loop).result(10)

    def _page_eval(self, state, script):
        import asyncio
        async def read():
            return await state.driver.page.evaluate(script)
        return asyncio.run_coroutine_threadsafe(read(), state.loop).result(10)

    def test_t27_unicode_multiline_and_short_answer(self):
        httpd, state = self._browser_provider()
        try:
            status, body = self._chat(state, {
                "model": "astra-6.2-ultra",
                "messages": [{"role": "user", "content": "multi please\nвторая строка"}],
            }, "uni1")
            text = json.loads(body)["choices"][0]["message"]["content"]
            self.assertIn("строка один", text)
            self.assertIn("строка два", text)
            self.assertRegex(text, r"[0-9a-f]{16}")
            self.assertNotIn("вторая строка", text)
            status, body = self._chat(state, {
                "model": "astra-6.2-ultra",
                "messages": [{"role": "user", "content": "short"}],
            }, "short1")
            short = json.loads(body)["choices"][0]["message"]["content"]
            self.assertEqual(short, "ok")
        finally:
            provider.stop(state)
            httpd.shutdown()
            httpd.server_close()

    def test_t28_dom_interference_and_existing_chat(self):
        httpd, state = self._browser_provider()
        home = state.home
        try:
            status, body = self._chat(state, {
                "model": "astra-6.2-ultra",
                "messages": [{"role": "user", "content": "existing chat"}],
            }, "exist1")
            first = json.loads(body)["choices"][0]["message"]["content"]
            self.assertRegex(first, r"^answer [0-9a-f]{16}$")
            self._page_eval(state, """() => {
                const hidden = document.createElement('textarea');
                hidden.style.display = 'none';
                document.body.appendChild(hidden);
                const decoy = document.createElement('button');
                decoy.setAttribute('data-testid', 'send-button');
                decoy.style.display = 'none';
                decoy.textContent = 'Send';
                document.body.appendChild(decoy);
                const article = document.createElement('article');
                article.textContent = 'interference without a frame';
                document.getElementById('thread').appendChild(article);
                return true;
            }""")
            status, body = self._chat(state, {
                "model": "astra-6.2-ultra",
                "messages": [{"role": "user", "content": "after hidden interference"}],
            }, "exist1b")
            interfered = json.loads(body)["choices"][0]["message"]["content"]
            self.assertRegex(interfered, r"^answer [0-9a-f]{16}$")
            self.assertNotEqual(interfered, first)
            saved = (home / "browser-target071").read_text(encoding="ascii")
            self.assertEqual(saved, self.local_url)
            provider.stop(state)
            state = provider.start(home, 0, chrome_exe=self._chrome())
            self.assertEqual((home / "browser-target071").read_text(encoding="ascii"), saved)
            status, body = self._chat(state, {
                "model": "astra-6.2-ultra",
                "messages": [{"role": "user", "content": "existing chat again"}],
            }, "exist2")
            second = json.loads(body)["choices"][0]["message"]["content"]
            self.assertRegex(second, r"^answer [0-9a-f]{16}$")
            self.assertNotEqual(second, first)
            pages = [p for p in state.driver.context.pages if not p.is_closed()]
            self.assertEqual(len(pages), 1)
            before = self._submission_count(state)
            self._page_eval(state, """() => {
                const extra = document.createElement('textarea');
                extra.id = 'interference-visible';
                document.body.appendChild(extra);
                return true;
            }""")
            with self.assertRaises(Exception):
                self._chat(state, {
                    "model": "astra-6.2-ultra",
                    "messages": [{"role": "user", "content": "should not send"}],
                }, "exist3", timeout=8)
            self.assertEqual(self._submission_count(state), before)
        finally:
            try:
                provider.stop(state)
            except Exception:
                pass
            httpd.shutdown()
            httpd.server_close()

    def test_t29_cli_api_shared_browser(self):
        from windows.posix_compat import install
        install()
        os.environ["DOT_WIN_TEST_TRANSPORT"] = "1"
        os.environ["DOT_WIN_CHROME"] = self._chrome()
        httpd, https_port = start_contract(self.tmp / "certs-cli")
        os.environ["DOT_WIN_TEST_HTTPS_PORT"] = str(https_port)
        home = self.tmp / "provider"
        provider.prepare_home(home)
        sys.path.insert(0, str(ROOT / "provider061"))
        import binding071
        from unittest.mock import patch
        self.local_url = f"http://127.0.0.1:{https_port}/dots/win074"
        origin_override = patch.object(binding071, "test_origin", return_value=self.local_url)
        origin_override.start()
        self.addCleanup(origin_override.stop)
        binding071.remember(home, self.local_url)
        os.environ["DOT_WIN_PROVIDER_HOME"] = str(home)
        try:
            inst = provider.spawn_background(home, 0, ROOT / "tests" / "port074_local.py")
            self.assertIn("provider061", str(inst.get("transport", "")).replace("\\", "/"))
            self.assertEqual(inst.get("submit"), "Browser._submit")
            key = (home / "key").read_text(encoding="utf-8").strip()
            payload = json.dumps({
                "model": "astra-6.2-ultra",
                "messages": [{"role": "user", "content": "cli path"}],
            }).encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{inst['port']}/v1/chat/completions",
                data=payload,
            )
            req.add_header("Authorization", "Bearer " + key)
            req.add_header("Content-Type", "application/json")
            req.add_header("Idempotency-Key", "cli1")
            req.add_header("X-Dot-Binding", "chat-cli")
            with urllib.request.urlopen(req, timeout=60) as reply:
                text = json.loads(reply.read())["choices"][0]["message"]["content"]
            self.assertRegex(text, r"^answer [0-9a-f]{16}$")
            self.assertNotIn("cli path", text)
        finally:
            os.environ.pop("DOT_WIN_PROVIDER_HOME", None)
            try:
                provider.stop_background(home)
            except Exception:
                pass
            httpd.shutdown()
            httpd.server_close()

    def test_t30_production_rejects_local_origin(self):
        from windows.posix_compat import install
        install()
        sys.path.insert(0, str(ROOT / "provider061"))
        import binding071
        from windows.chrome_launch import launch_options
        home = self.tmp / "prod-origin"
        provider.prepare_home(home)
        with self.assertRaises(ValueError):
            binding071.remember(home, "https://127.0.0.1/dots/win074")
        with self.assertRaises(ValueError):
            binding071.remember(home, "http://127.0.0.1:9/dots/win074")
        (home / "browser-target071").write_text("http://127.0.0.1:9/live_chat.html", encoding="ascii")
        with self.assertRaises(ValueError):
            binding071.saved(home)
        previous = os.environ.pop("DOT_WIN_TEST_TRANSPORT", None)
        previous_port = os.environ.pop("DOT_WIN_TEST_HTTPS_PORT", None)
        try:
            options = launch_options()
            joined = " ".join(options["args"])
            self.assertNotIn("host-resolver-rules", joined)
            self.assertNotIn("ignore-certificate-errors", joined)
            self.assertNotIn("ignore_https_errors", options)
        finally:
            if previous is not None:
                os.environ["DOT_WIN_TEST_TRANSPORT"] = previous
            if previous_port is not None:
                os.environ["DOT_WIN_TEST_HTTPS_PORT"] = previous_port
        os.environ.pop("DOT_WIN_TEST_TRANSPORT", None)
        with self.assertRaises(Exception):
            provider.start(home, 0, chrome_exe=self._chrome())
        self.assertFalse((home / "instance.json").exists())

    def test_t31_existing_directory_acl_still_refused(self):
        inherited = self.tmp / "inherited"
        inherited.mkdir()
        from windows.win_os import ensure_private_dir, private_ok
        self.assertFalse(private_ok(inherited))
        with self.assertRaises(ValueError):
            ensure_private_dir(inherited)
        with self.assertRaises(ValueError):
            autopilot.start(inherited, "demo", "goal")

    def test_t32_status_without_instance(self):
        from windows import cli
        home = self.tmp / "provider"
        provider.prepare_home(home)
        previous = cli.win_root
        cli.win_root = lambda create=False: self.tmp
        try:
            import io
            from contextlib import redirect_stdout
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = cli.cmd_provider(["status"])
            self.assertEqual(code, 1)
            self.assertIn("provider not running", buf.getvalue())
            self.assertNotIn("KeyError", buf.getvalue())
        finally:
            cli.win_root = previous


if __name__ == "__main__":
    unittest.main(verbosity=2)
