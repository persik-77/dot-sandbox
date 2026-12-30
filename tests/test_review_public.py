"""A094 local checks: candidate's A048 with a fake port, plus an offline wire oracle.

No package manager, HTTP request, paid service, external client or real account.
The wire oracle handles a single, text-only choice in a controlled probe. It
also accepts already-sanitized observations passed in memory by a trusted
reviewer. Its own fixture tests are NOT measurements of the public Bridge.
"""
from hashlib import sha256
import json
import unittest

from autopilot import bridge_acceptance as bridge


class LifecycleFixture:
    """A record of calls to an imaginary target, not an installer or client."""

    blob = b"review46: synthetic public package"
    release = bridge.Release("review46", "1.0", sha256(blob).hexdigest(),
                             (("fixture.py", sha256(b"fixture").hexdigest()),))

    def __init__(self, models=("sample-one",), models_timeout=False):
        self.ids = models
        self.models_timeout = models_timeout
        self.calls = []
        self.probes = []
        self.state = "absent"
        self.reserved = set()

    def reserve(self, run_id, pin):
        if run_id in self.reserved:
            return False
        self.reserved.add(run_id)
        return True

    def inspect(self, request):
        self.calls.append(request)
        active = self.state == "started"
        present = self.state != "absent"
        return bridge.Snapshot(
            request.request_id, request.run_id, True, True, True, False, False,
            request.run_id if present else None,
            (self.release.distribution, self.release.version, self.release.artifact_sha256)
            if present else None, self.release.files if present else (), active,
            request.bind if active else None, request.auth_required if active else None,
        )

    def install(self, request, artifact):
        self.calls.append(request)
        self.state = "installed"
        return request.request_id

    def start(self, request):
        self.calls.append(request)
        self.state = "started"
        return request.request_id

    def stop(self, request):
        self.calls.append(request)
        self.state = "installed"
        return request.request_id

    def uninstall(self, request):
        self.calls.append(request)
        self.state = "absent"
        return request.request_id

    def models(self, request, *, authorized):
        self.calls.append(request)
        self.probes.append(authorized)
        if authorized and self.models_timeout:
            raise TimeoutError
        return bridge.Models(request.request_id, 200 if authorized else 401,
                             self.ids if authorized else ())

    def exercise(self):
        return bridge.check_clean_install(
            run_id="offline-r46", artifact=self.blob, release=self.release,
            signature=b"synthetic-marker", adapter=self, reserve=self.reserve,
            verify_signature=lambda msg, sig: (msg, sig) == (
                self.release.signed_message(), b"synthetic-marker"),
            clock_ms=lambda: len(self.calls),
        )


class ModelListContract(unittest.TestCase):
    def test_denial_and_success_are_distinct_offline_probes(self):
        port = LifecycleFixture(("model-A", "model-B"))
        result = port.exercise()
        self.assertEqual(port.probes, [False, True])
        self.assertEqual(result.model_count, 2)
        self.assertEqual((port.state, result.cleanup), ("absent", "PASSED"))
        self.assertTrue(all(c.offline and c.auth_required and c.bind == "127.0.0.1"
                            for c in port.calls))
        self.assertEqual(len(port.calls), len({c.request_id for c in port.calls}))

    def test_repeated_trial_does_not_repeat_the_probe(self):
        port = LifecycleFixture()
        port.exercise()
        before = len(port.calls)
        with self.assertRaises(bridge.InstallConflict):
            port.exercise()
        self.assertEqual(len(port.calls), before)

    def test_timeout_remains_incomplete_after_teardown(self):
        port = LifecycleFixture(models_timeout=True)
        with self.assertRaises(bridge.InstallTimeout) as raised:
            port.exercise()
        self.assertEqual(raised.exception.step, "models")
        self.assertEqual((raised.exception.cleanup, port.state), ("PASSED", "absent"))
        self.assertEqual(port.probes, [False, True])

    def test_empty_or_duplicated_catalogue_is_not_success(self):
        for ids in ((), ("sample", "sample")):
            with self.subTest(ids=ids):
                port = LifecycleFixture(ids)
                with self.assertRaises(bridge.InstallError):
                    port.exercise()
                self.assertEqual(port.state, "absent")


def require(ok):
    if not ok:
        raise ValueError("incomplete or inconsistent controlled-probe transcript")


def check_catalogue(payload):
    """For the controlled fixture require at least one distinct nonempty model ID."""
    require(isinstance(payload, dict) and payload.get("object") == "list")
    data = payload.get("data")
    require(isinstance(data, list) and data)
    ids = []
    for row in data:
        require(isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip())
        ids.append(row["id"])
    require(len(ids) == len(set(ids)))
    return tuple(ids)


def _choice(row, model, expected_type):
    require(isinstance(row, dict) and row.get("object") == expected_type)
    require(isinstance(row.get("id"), str) and row["id"].strip())
    require(row.get("model") == model)
    choices = row.get("choices")
    require(isinstance(choices, list) and len(choices) == 1)
    choice = choices[0]
    require(isinstance(choice, dict) and type(choice.get("index")) is int and choice["index"] == 0)
    return choice


def check_plain(row, model, text):
    """Expect a successful one-choice, known-text reply, no tools or truncation."""
    choice = _choice(row, model, "chat.completion")
    message = choice.get("message")
    require(isinstance(text, str) and text and isinstance(message, dict))
    require(message.get("role") == "assistant" and message.get("content") == text)
    require(choice.get("finish_reason") == "stop")


def check_sse(wire, model, text):
    """Strict probe profile: LF/CRLF, comments, data lines, stop and one [DONE].

    This checks framing and reassembly, never the timing of generation.
    A buffered reply emitted as a valid SSE sequence can pass this oracle.
    """
    require(isinstance(wire, bytes) and isinstance(text, str) and text)
    raw = wire.decode("utf-8").replace("\r\n", "\n")
    require(raw.endswith("\n\n"))
    seen_role = finished = done = False
    current_id = None
    content = []
    for frame in raw.split("\n\n"):
        values = []
        for line in frame.split("\n"):
            if not line or line.startswith(":"):
                continue
            require(line.startswith("data:"))
            values.append(line[5:].removeprefix(" "))
        if not values:
            continue
        value = "\n".join(values)
        require(not done)
        if value == "[DONE]":
            require(finished)
            done = True
            continue
        require(not finished)
        row = json.loads(value)
        choice = _choice(row, model, "chat.completion.chunk")
        if current_id is None:
            current_id = row["id"]
        require(row["id"] == current_id)
        delta = choice.get("delta")
        require(isinstance(delta, dict))
        if "role" in delta:
            require(delta["role"] == "assistant")
            seen_role = True
        part = delta.get("content")
        if part is not None:
            require(isinstance(part, str))
            content.append(part)
        require(choice.get("finish_reason") in (None, "stop"))
        finished = choice.get("finish_reason") == "stop"
    require(done and seen_role and "".join(content) == text)


class OfflineWireOracle(unittest.TestCase):
    """Self-tests of the reviewer, not implementation or integration coverage."""

    model = "sample-one"
    text = "Пример 42"

    @staticmethod
    def event(row):
        return ("data: " + json.dumps(row, ensure_ascii=False) + "\r\n\r\n").encode()

    def chunk(self, delta, finish=None, event_id="probe-1"):
        return self.event(dict(
            id=event_id, object="chat.completion.chunk", model=self.model,
            choices=[dict(index=0, delta=delta, finish_reason=finish)],
        ))

    def setUp(self):
        self.header = self.chunk({"role": "assistant", "content": ""})
        self.body = self.chunk({"content": "Пример "}) + self.chunk({"content": "42"})
        self.stop = self.chunk({}, "stop")
        self.end = b"data: [DONE]\r\n\r\n"

    def test_catalogue_and_ordinary_completion(self):
        ids = check_catalogue({"object": "list", "data": [{"id": self.model}]})
        row = dict(id="one", model=ids[0], object="chat.completion", choices=[
            {"index": 0, "finish_reason": "stop",
             "message": {"role": "assistant", "content": self.text}},
        ])
        check_plain(row, self.model, self.text)
        with self.assertRaises(ValueError):
            check_plain(row, "different-model", self.text)
        with self.assertRaises(ValueError):
            check_catalogue({"object": "list", "data": []})

    def test_unicode_and_comment_keepalive(self):
        wire = self.header + b": keepalive\r\n\r\n" + self.body + self.stop + self.end
        check_sse(wire, self.model, self.text)
        check_sse(wire.replace(b"\r\n", b"\n"), self.model, self.text)

    def test_unfinished_mixed_or_repeated_frames_are_not_complete(self):
        head = self.header + self.body
        for label, wire in {
            "no-terminal": head + self.stop,
            "no-finish": head + self.end,
            "no-answer": self.header + self.stop + self.end,
            "duplicate-terminal": head + self.stop + self.end * 2,
            "another-request": head + self.chunk({}, "stop", "probe-2") + self.end,
            "interrupted-frame": (head + self.stop + self.end)[:-4],
        }.items():
            with self.subTest(label=label), self.assertRaises(ValueError):
                check_sse(wire, self.model, self.text)


if __name__ == "__main__":
    unittest.main()
