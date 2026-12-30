"""Defensive checks only: no worker, application, shell or real installation."""
from contextlib import contextmanager
import errno
from importlib.util import cache_from_source
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
import test_distribution_install as launcher
from watcher import runner


class Readiness(unittest.TestCase):
    def blocked_worker(self, fd, events, byte=None):
        worker = MagicMock()
        worker.stdout.fileno.return_value = fd
        worker.poll.return_value = None
        with (patch.object(runner.subprocess, "Popen", return_value=worker) as spawn,
              patch.object(runner.select, "poll") as poll,
              patch.object(runner.os, "read", return_value=byte) as read):
            poll.return_value.poll.return_value = events
            result = runner._check(b"inert", 5)
            spawn.assert_called_once()
            worker.kill.assert_called_once_with()
            worker.communicate.assert_not_called()
            if byte is None:
                read.assert_not_called()
            else:
                read.assert_called_once_with(fd, 1)
            return result

    def test_high_pipe_timeout_is_not_isolation_refusal(self):
        # Linux select() cannot represent this pipe number. A synthetic
        # poller provides no readiness event; no data may be transmitted.
        result = self.blocked_worker(2048, [])
        self.assertEqual(result, runner.Review("HOLD", "TIMED_OUT"))

    def test_poll_event_is_not_itself_a_readiness_byte(self):
        for events, byte in ((runner.select.POLLIN, b"!"), (runner.select.POLLHUP, b"")):
            with self.subTest(events=events):
                result = self.blocked_worker(1024, [(1024, events)], byte)
                self.assertEqual(result, runner.Review("HOLD", "NO_ISOLATION"))

    def test_invalid_or_unrelated_event_never_reads_or_transmits(self):
        for event in ((2048, runner.select.POLLNVAL), (2049, runner.select.POLLIN)):
            with self.subTest(event=event):
                result = self.blocked_worker(2048, [event])
                self.assertEqual(result, runner.Review("HOLD", "NO_ISOLATION"))
                self.assertEqual(runner.checker_issue(), "WAIT_READY_EIO")

    def test_normal_pipe_timeout_is_unchanged(self):
        with patch.object(runner.select, "select", return_value=([], [], [])):
            result = self.blocked_worker(8, [])
        self.assertEqual(result, runner.Review("HOLD", "TIMED_OUT"))

    def test_no_process_after_deadline_during_script_lookup(self):
        with (patch.object(runner.time, "monotonic", side_effect=[100.0, 106.0]),
              patch.object(runner.subprocess, "Popen", side_effect=PermissionError) as spawn):
            result = runner._check(b"inert", 5)
            spawn.assert_not_called()
        self.assertEqual(result, runner.Review("HOLD", "TIMED_OUT"))

    def test_spawn_denials_distinguishable_without_retries_or_private_text(self):
        for number in (errno.EAGAIN, errno.EPERM, errno.EMFILE, errno.ENOMEM):
            with (self.subTest(number=number),
                  patch.object(runner.subprocess, "Popen",
                               side_effect=OSError(number, "private text")) as spawn):
                result = runner._check(b"inert", 5)
                self.assertEqual(result, runner.Review("HOLD", "NO_ISOLATION"))
                self.assertEqual(runner.checker_issue(), "SPAWN_" + errno.errorcode[number])
                spawn.assert_called_once()
                self.assertEqual(spawn.call_args.args[0],
                                 [sys.executable, "-I", "-S", "-B",
                                  str(Path(runner.__file__).resolve()), "--isolated-profile"])
                self.assertEqual(spawn.call_args.kwargs["env"], {})
                self.assertIs(spawn.call_args.kwargs["shell"], False)
                self.assertIs(spawn.call_args.kwargs["close_fds"], True)
        self.assertEqual(runner._check(b"inert", 0), runner.Review("HOLD", "TIMED_OUT"))
        self.assertEqual(runner.checker_issue(), "BUDGET")


class Installer(unittest.TestCase):
    def fixture(self):
        # The existing fixture extracts only installer definitions; all
        # operations terminate in a dictionary. It has no host fallback.
        fixture = launcher.PrivateLauncher()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def test_preexisting_cache_for_required_sources_is_not_trusted(self):
        fixture = self.fixture()
        for relative in ("core.py", "autopilot/action_reservations.py", "autopilot/verification/__init__.py",
                         "autopilot/runtime/ledger.py"):
            entry = Path(cache_from_source(str(launcher.ROOT / relative)))
            fixture.dirs.add(entry.parent)
            with self.subTest(relative=relative), patch.dict(fixture.files, {entry: b"inert"}):
                fixture.run_plan(code=1)
        self.assertEqual(fixture.mutations, [])

    def test_unrelated_cache_does_not_replace_a_required_source(self):
        fixture = self.fixture()
        cache = launcher.ROOT / "__pycache__"
        fixture.dirs.add(cache)
        fixture.files[cache / "other.pyc"] = b"inert"
        fixture.run_plan()
        self.assertEqual(fixture.mutations, [])

    def test_non_directory_at_cache_path_is_refused_without_loading(self):
        fixture = self.fixture()
        fixture.files[launcher.ROOT / "autopilot" / "__pycache__"] = b"inert"
        fixture.run_plan(code=1)
        self.assertEqual(fixture.mutations, [])

    def test_short_write_never_publishes_partial_launcher(self):
        fixture = self.fixture()
        original = fixture.files.copy()

        @contextmanager
        def short(path, mode):
            with fixture.stream(path, mode) as stream:
                write = stream.write
                stream.write = lambda data: write(data[:3])
                yield stream

        fixture.os.fdopen = short
        fixture.run_plan(option="--apply", code=1)
        self.assertEqual(fixture.files, original)
        self.assertEqual([action for action, _ in fixture.mutations], ["create", "unlink"])


if __name__ == "__main__":
    unittest.main()
