"""Portable contract tests; native_suite() is an explicitly invoked host harness."""
from __future__ import annotations

import dataclasses
import sys
import unittest
from unittest.mock import patch

from sandbox_next import mp4 as m


def records(*rows):
    return m.canonical({"streams": list(rows)})


def video(i=0, w=320, h=180):
    return {"index": i, "codec_type": "video", "codec_name":"h264", "width":w, "height":h}


def audio(i=1):
    return {"index":i, "codec_type":"audio", "codec_name":"aac"}


def inputs(src):
    g = dict(owner="u", actor="a", project="demo", task="read", revision="r0",
             expires=300, operations=["read"], paths=["fixtures/test.mp4"])
    q = {k:g[k] for k in ("owner","actor","project","task","revision")}
    q.update(operation="read", path=g["paths"][0], sha256=m.digest(src))
    return g,q


class Policy:
    def __init__(self):
        self.allow = True
        self.calls = []
    def allows(self, binding, utc):
        self.calls.append((binding, utc))
        return self.allow


class Dummy:
    def __init__(self):
        self.meta = records(video())
        self.rgb = b"x"*m.FRAME_BYTES
        self.events = []
        self.guard_changes = {}
        self.end_changes = {}
        self.out_changes = {}
        self.fail_prepare = False
        self.fail_close = False
        self.after = lambda: None
        self.st = "ok"
    def prepare(self, job):
        self.events.append("prepare")
        if self.fail_prepare:
            raise OSError("private diagnostic")
    def observe(self, job, token):
        self.events.append("observe")
        base = m.Guard(job, token, m.TREE_BYTES,"aggregate-tree-hard",True,True,True,
                       True,True,True,True)
        return dataclasses.replace(base, **self.guard_changes)
    def invoke(self, job, phase, argv, src, limit):
        self.events.append(phase)
        assert argv[0] == ("ffprobe" if phase == "probe" else "ffmpeg")
        assert "pipe:0" in argv and "-protocol_whitelist" in argv
        assert m.digest(src) == job.input_sha
        assert limit == (m.PROBE_LIMIT if phase=="probe" else m.FRAME_BYTES*m.FRAMES)
        self.after()
        return dataclasses.replace(m.Output(job,phase,self.st,self.meta if phase=="probe"
                                             else self.rgb), **self.out_changes)
    def close(self, job):
        self.events.append("close")
        if self.fail_close:
            raise OSError("url or private filename")
    def ended(self, job, token):
        self.events.append("ended")
        return dataclasses.replace(m.End(job,token,True,True), **self.end_changes)


class Portable(unittest.TestCase):
    def setUp(self):
        self.src = b"\x00\x00\x00\x10ftypisom\x00\x00\x00\x00"
        self.g,self.q = inputs(self.src)
        self.a,self.p = Policy(), Dummy()
        for target, val in (("sys.platform","darwin"),("sandbox_next.mp4.time.time",lambda:100),
                            ("sandbox_next.mp4.time.monotonic_ns",lambda:1)):
            pm = patch(target, val)
            pm.start()
            self.addCleanup(pm.stop)
    def go(self, enabled=True):
        return m.decode(self.src,self.g,self.q,enabled=enabled,authority=self.a,boundary=self.p)
    def test_silent_exact_frame(self):
        result = self.go()
        self.assertEqual((result.audio_tracks,result.frames_rgb24),(0,(self.p.rgb,)))
        self.assertEqual(result.source_sha256, self.q["sha256"])
        self.assertEqual(self.p.events[-2:], ["close","ended"])
        self.assertEqual(len(set(x[0] for x in self.a.calls)),1)
    def test_inventory_audio_and_multiple_frames(self):
        self.p.meta = records(audio(0),video(1),audio(2))
        self.p.rgb += b"z"*m.FRAME_BYTES
        result = self.go()
        self.assertEqual(result.audio_tracks,2)
        self.assertEqual(len(result.frames_rgb24),2)
        self.assertEqual(result.frames_rgb24[-1],b"z"*m.FRAME_BYTES)
    def test_feature_off(self):
        with self.assertRaisesRegex(m.Refused,"unsupported"): self.go(False)
        self.assertFalse(self.p.events)
    def test_non_darwin(self):
        with patch("sys.platform","linux"), self.assertRaisesRegex(m.Refused,"unsupported"):
            self.go()
        self.assertFalse(self.p.events)
    def test_scope_and_revision(self):
        for k,v in (("actor","other"),("revision","r1"),("path","../fixture.mp4"),
                    ("operation","write"),("sha256","0"*64)):
            with self.subTest(k=k), patch.dict(self.q,{k:v}), self.assertRaises(m.Refused):
                self.go()
        self.assertFalse(self.p.events)
    def test_extra_grant_and_broad_grant(self):
        for key,val in (("extra",False),("paths", ["fixtures/test.mp4","private.mp4"]),
                        ("operations",["read","write"]),("expires",True)):
            with self.subTest(key=key), patch.dict(self.g,{key:val}), self.assertRaises(m.Refused):
                self.go()
        self.assertFalse(self.p.events)
    def test_no_owner_permission(self):
        self.a.allow = 1
        with self.assertRaisesRegex(m.Refused,"permission"): self.go()
        self.assertFalse(self.p.events)
    def test_expired(self):
        self.g["expires"] = 100
        with self.assertRaisesRegex(m.Refused,"permission"): self.go()
        self.assertFalse(self.p.events)
    def test_hash_changes_on_different_scope(self):
        self.go()
        initial = self.a.calls[-1][0]
        self.g["task"] = self.q["task"] = "new"
        self.go()
        self.assertNotEqual(initial,self.a.calls[-1][0])
    def test_bad_ftyp(self):
        self.src = b"not a video"
        self.q["sha256"] = m.digest(self.src)
        with self.assertRaisesRegex(m.InvalidMedia,"container"): self.go()
        self.assertFalse(self.p.events)
    def test_input_budget(self):
        self.src += b"x"*m.MAX_INPUT
        with self.assertRaisesRegex(m.Limit,"input-bytes"): self.go()
        self.assertFalse(self.p.events)
    def test_prepared_even_if_allocation_fault(self):
        self.p.fail_prepare=True
        with self.assertRaisesRegex(m.Refused,"boundary-unavailable"): self.go()
        self.assertEqual(self.p.events,["prepare","close","ended"])
    def test_tree_proof_required_before_probe(self):
        for key,val in (("ceiling",True),("ceiling",m.TREE_BYTES+1),("ceiling",0),
                        ("accounting","per-process"),("enforced",1),("sealed_membership",False),
                        ("independent_watchdog",False),("isolated_copy",False),("no_egress",False),
                        ("sanitized_runtime",False),("tools_pinned",False),("challenge","stale")):
            with self.subTest(key=key):
                self.p=Dummy();self.p.guard_changes[key]=val
                with self.assertRaisesRegex(m.Refused,"unverified-boundary"): self.go()
                self.assertNotIn("probe",self.p.events)
                self.assertEqual(self.p.events[-2:],["close","ended"])
    def test_stale_job_evidence(self):
        self.p.guard_changes["job"] = m.Job("other","bad","bad",1)
        with self.assertRaisesRegex(m.Refused,"unverified-boundary"):self.go()
        self.assertNotIn("probe",self.p.events)
    def test_revocation_after_probe_stops_frames(self):
        self.p.after = lambda: setattr(self.a,"allow",False)
        with self.assertRaisesRegex(m.Refused,"permission"):self.go()
        self.assertNotIn("frames",self.p.events)
        self.assertEqual(self.p.events[-2:],["close","ended"])
    def test_lost_guard_after_probe(self):
        self.p.after = lambda:self.p.guard_changes.update(enforced=False)
        with self.assertRaisesRegex(m.Refused,"unverified-boundary"):self.go()
        self.assertNotIn("frames",self.p.events)
    def test_observed_deadline(self):
        with patch("sandbox_next.mp4.time.monotonic_ns", side_effect=[1,2,m.TIME_NS+1]):
            with self.assertRaisesRegex(m.Limit,"time"): self.go()
        self.assertNotIn("probe",self.p.events)
        self.assertIn("ended",self.p.events)
    def test_excess_probe_bytes(self):
        self.p.meta = b" "* (m.PROBE_LIMIT+1)
        with self.assertRaisesRegex(m.Limit,"output-limit"):self.go()
        self.assertNotIn("frames",self.p.events)
    def test_invalid_or_duplicate_tracks(self):
        for raw in (b"{}",b"{",b'{"streams":[],"streams":[]}',records(audio()),
                    records(video(),video(1)),records(video(),audio(0)),records(video(True)),
                    records({"index":0,"codec_type":"subtitle"}),records(video(w=0)),
                    records(dict(video(),codec_name="unknown"))):
            with self.subTest(raw=raw):
                self.p.meta=raw
                with self.assertRaises(m.InvalidMedia):self.go()
        self.assertNotIn("frames",self.p.events)
    def test_huge_dimensions(self):
        self.p.meta = records(video(w=4000,h=4000))
        with self.assertRaisesRegex(m.Limit,"dimensions"):self.go()
        self.assertNotIn("frames",self.p.events)
    def test_partial_and_empty_frames(self):
        for raw in (b"",b"z"*(m.FRAME_BYTES+1)):
            self.p.rgb=raw
            with self.assertRaisesRegex(m.InvalidMedia,"incomplete-frame"):self.go()
            self.assertEqual(self.p.events[-2:],["close","ended"])
    def test_excess_frames(self):
        self.p.rgb=b"z"*(m.FRAMES*m.FRAME_BYTES+1)
        with self.assertRaisesRegex(m.Limit,"output-limit"):self.go()
    def test_decode_fault_classes(self):
        for status,exc in (("invalid-media",m.InvalidMedia),("time-limit",m.Limit),
                           ("tree-limit",m.Limit),("output-limit",m.Limit),("unexpected",m.Refused)):
            self.p.st=status
            with self.subTest(status=status), self.assertRaises(exc):self.go()
            self.assertEqual(self.p.events[-2:],["close","ended"])
    def test_stale_phase_receipt(self):
        self.p.out_changes["phase"]="frames"
        with self.assertRaisesRegex(m.Refused,"receipt"):self.go()
    def test_missing_termination_or_cleanup_evidence(self):
        for key,val in (("all_processes_gone",False),("temporary_data_removed",False),
                        ("challenge","stale")):
            self.p.end_changes={key:val}
            with self.assertRaisesRegex(m.CleanupUnknown,"quarantine"):self.go()
    def test_cleanup_fault_overrides_media_error(self):
        self.p.st="invalid-media";self.p.fail_close=True
        with self.assertRaisesRegex(m.CleanupUnknown,"quarantine"):self.go()
    def test_recheck_authority_after_cleanup(self):
        close = self.p.close
        def ended(job):
            close(job)
            self.a.allow=False
        self.p.close=ended
        with self.assertRaisesRegex(m.Refused,"permission"):self.go()


@dataclasses.dataclass(frozen=True)
class NativeCase:
    source: bytes
    grant: dict
    request: dict
    expected_sha: str
    frame_hashes: tuple[str,...] = ()
    audio_tracks: int = 0


def native_suite(cases, authority, boundary):
    """Owner supplies separate pinned real files and actual independent native adapters."""
    if sys.platform != "darwin" or type(cases) is not dict or set(cases) != {
            "silent","audio","corrupt","over-limit"}:
        raise m.Refused("native-fixtures-unavailable")
    if len({c.expected_sha for c in cases.values()}) != 4:
        raise m.Refused("distinct-fixtures-required")
    suite = unittest.TestSuite()
    for name in ("silent","audio","corrupt","over-limit"):
        c=cases[name]
        if (type(c) is not NativeCase or type(c.source) is not bytes or
            m.digest(c.source)!=c.expected_sha or c.request.get("sha256")!=c.expected_sha):
            raise m.Refused("native-fixture-pin")
        def check(name=name,c=c):
            tc=unittest.TestCase()
            def call():
                return m.decode(c.source,c.grant,c.request,authority=authority,
                                boundary=boundary,enabled=True)
            if name in ("silent","audio"):
                tc.assertTrue(1<=len(c.frame_hashes)<=m.FRAMES)
                tc.assertTrue(all(m.pin(x) for x in c.frame_hashes))
                tc.assertTrue(m.uint(c.audio_tracks,0 if name=="silent" else 1,0 if name=="silent" else 7))
                got=call()
                tc.assertEqual(got.audio_tracks,c.audio_tracks)
                tc.assertEqual(tuple(map(m.digest,got.frames_rgb24)),c.frame_hashes)
            elif name=="corrupt":
                # Require it to enter the secured decoder, not fail at the ftyp sniff.
                with tc.assertRaises(m.InvalidMedia) as err: call()
                tc.assertIn(str(err.exception),("decoder-rejected","inventory","incomplete-frame"))
            else:
                # Not a preflight input-size rejection or per-process flag.
                with tc.assertRaisesRegex(m.Limit,"^tree-limit$"): call()
        suite.addTest(unittest.FunctionTestCase(check,description="native MP4: "+name))
    return suite
