"""Synthetic owner-probe fixtures only. Does not launch or enter a real worker."""
from dataclasses import replace
from hashlib import sha256
import unittest

from sandbox_next import isolation as iso


def h(raw):
    return sha256(raw).hexdigest()


class Authority:
    def __init__(self, grant):
        self.grant = grant
        self.calls = 0

    def current(self, p, now):
        self.calls += 1
        return self.grant


class Probe:
    def __init__(self, snap):
        self.snap = snap

    def sample(self, run, nonce):
        return replace(self.snap, nonce=nonce)


class IsolationTests(unittest.TestCase):
    def setUp(self):
        self.req = dict(owner="boss", actor="helper", project="tool", task="job",
                        revision="570b157", operation="compile", path="src/a.py")
        self.raw = b"x = 1\n"
        self.item = iso.Selected("src/a.py", len(self.raw), h(self.raw))
        self.orig, self.image, self.copy = iso.Node(1, 2), iso.Node(2, 1), iso.Node(3, 1)
        self.args = dict(run="run2", original=self.orig, runtime=self.image, image_sha256=h(b"image"),
                         seccomp_sha256=h(b"filter"), host_uid=60001, host_gid=60002, pipes=(21, 22, 23))
        self.plan = iso.build_policy(self.req, (self.item,), **self.args)
        self.grant = {k: self.req[k] for k in ("owner", "actor", "project", "task", "revision")}
        self.grant.update(expires=2000, operations=["compile"], paths=["src/"])
        self.a = Authority(self.grant)
        ns_names = ("mnt", "pid", "uts", "net", "ipc", "user", "cgroup", "time")
        host = tuple((name, i+30) for i, name in enumerate(ns_names))
        worker = tuple((name, i+100) for i, name in enumerate(ns_names))
        self.proc = iso.Proc(810, 40, worker, ((1000, 60001, 1),), ((1000, 60002, 1),),
                             (1000,)*4, (1000,)*4, (), (0,)*5, 1, 2, h(b"filter"),
                             (("LC_ALL", "C.UTF-8"),), tuple((i, "pipe", 21+i) for i in range(3)),
                             self.image, self.copy)
        self.rt = iso.Mount(200, 190, "/", self.image, "erofs", ("nodev", "ro", "nosuid"), "private")
        self.w = iso.Mount(201, 200, "/work", self.copy, "tmpfs", ("nodev", "nosuid", "rw", "noexec"), "private")
        def tree(dev):
            return (iso.Entry("src", "directory", iso.Node(dev, 11), 2, 0o700, 0, ""),
                    iso.Entry("src/a.py", "regular", iso.Node(dev, 12), 1, 0o600, len(self.raw), h(self.raw)))
        self.s = iso.Observation("run2", "", 1000, 8, ("run2", self.copy), (60001, 60002, 0o700), host, (810, 40), (self.proc,),
                                 (self.rt, self.w), h(b"image"), self.orig, tree(1), tree(3))

    def start(self, **kw):
        return iso.verify_start(self.plan, self.a, Probe(replace(self.s, **kw)), now=1000)

    def rejected(self, **kw):
        with self.assertRaises(iso.Denied):
            self.start(**kw)

    def test_owner_verified_start_and_tick(self):
        layout = iso.worker_layout(self.plan)
        self.assertEqual(layout.uid_map, (1000, 60001, 1))
        self.assertEqual(tuple(p for p, flags in layout.allowed_mounts), ("/", "/work"))
        b = self.start()
        self.assertEqual(self.a.calls, 2)
        b2 = iso.verify_during(self.plan, b, self.a, Probe(self.s), now=1001)
        self.assertEqual(b, b2)
        self.assertEqual(len(b.plan_sha256), 64)

    def test_import_only_pinned_regular_bytes(self):
        member = iso.Member("src/a.py", "regular", self.raw)
        self.assertEqual(iso.stage_inputs(self.plan, (member,)), (("src/a.py", self.raw),))
        for bad in ((), (member, member), (replace(member, data=b"x"),), (replace(member, name="src/b.py"),)):
            with self.subTest(bad=bad), self.assertRaises(iso.Denied):
                iso.stage_inputs(self.plan, bad)

    def test_unsafe_import_types_and_names(self):
        for kind in ("archive", "symlink", "hardlink", "fifo", "device", "socket", "directory"):
            with self.subTest(kind=kind), self.assertRaises(iso.Denied):
                iso.stage_inputs(self.plan, (iso.Member(self.item.path, kind, self.raw),))
        for name in ("../a", "src/../a.py", "/root", "src//a", "C:\\a", ".git/config", "a\x00b",
                     "credentials", "docker.sock", "src/token.pem"):
            with self.subTest(name=name), self.assertRaises(iso.Denied):
                iso.stage_inputs(self.plan, (iso.Member(name, "regular", self.raw),))

    def test_duplicate_ancestor_and_case_alias(self):
        for other in ("src", "src/a.py", "src/A.py", "SRC/b.py"):
            with self.subTest(other=other), self.assertRaises(iso.Denied):
                iso.build_policy(self.req, (self.item, replace(self.item, path=other)), **self.args)

    def test_pins_and_host_ids(self):
        for key, bad in (("image_sha256", "z"*64), ("seccomp_sha256", ""), ("host_uid", 0),
                         ("host_gid", True), ("runtime", self.orig), ("pipes", (1, 1, 2))):
            with self.subTest(key=key), self.assertRaises(iso.Denied):
                iso.build_policy(self.req, (self.item,), **(self.args | {key: bad}))

    def test_request_grant_and_scope(self):
        for key, bad in (("owner", "else"), ("actor", "else"), ("project", "else"), ("task", "else"),
                         ("revision", "else"), ("expires", 1000), ("expires", True),
                         ("operations", ["read"]), ("paths", ["src/ab"]), ("paths", ["../"])):
            self.a.grant = self.grant | {key: bad}
            with self.subTest(key=key):
                self.rejected()
        self.a.grant = None
        self.rejected()

    def test_revocation_during_observation(self):
        class Revoked(Probe):
            def sample(inner, run, nonce):
                self.a.grant = None
                return super().sample(run, nonce)
        with self.assertRaises(iso.Denied):
            iso.verify_start(self.plan, self.a, Revoked(self.s), now=1000)

    def test_missing_claimed_or_old_observation(self):
        for s in ({}, {"verified": True}, None, self.s):
            class Untrusted:
                def sample(inner, run, nonce):
                    return s
            with self.subTest(kind=type(s)), self.assertRaises(iso.Denied):
                iso.verify_start(self.plan, self.a, Untrusted(), now=1000)
        self.rejected(observed=997)
        self.rejected(observed=1001)
        self.rejected(run="neighbour")

    def test_independent_copy_allocation(self):
        self.rejected(copy_access=(60001, 60002, 0o777))
        self.rejected(copy_lease=("another-run", self.copy))
        self.rejected(copy_lease=("run2", self.orig))
        self.rejected(original=self.copy)
        self.rejected(mounts=(self.rt, replace(self.w, root=self.orig)))

    def test_reachable_mount_allowlist(self):
        for target in ("/run/docker.sock", "/host", "/dev", "/proc", "/var/run"):
            with self.subTest(target=target):
                self.rejected(mounts=(self.rt, self.w, replace(self.w, target=target, mount_id=205)))
        self.rejected(mounts=(self.rt,))
        self.rejected(mounts=(self.rt, replace(self.w, fstype="overlay")))
        self.rejected(mounts=(self.rt, replace(self.w, parent=300)))

    def test_readonly_and_private_flags(self):
        for flags in (("rw", "nosuid", "nodev"), ("ro", "nodev"), ("ro", "nosuid", "nodev", "bind")):
            self.rejected(mounts=(replace(self.rt, flags=flags), self.w))
        self.rejected(mounts=(self.rt, replace(self.w, flags=("rw", "nosuid", "nodev"))))
        self.rejected(mounts=(self.rt, replace(self.w, propagation="shared")))
        self.rejected(runtime_image=h(b"other"))

    def test_all_namespaces_and_all_processes(self):
        for i in range(len(self.proc.namespaces)):
            ns = list(self.proc.namespaces)
            ns[i] = self.s.host_ns[i]
            self.rejected(processes=(self.proc, replace(self.proc, pid=811, namespaces=tuple(ns))))
        self.rejected(processes=())
        self.rejected(processes=(replace(self.proc, namespaces=self.proc.namespaces[:-1]),))
        self.rejected(processes=(self.proc, self.proc))

    def test_capabilities_groups_and_filters(self):
        for fields in ({"uids": (0,)*4}, {"gids": (0,)*4}, {"groups": (0,)}, {"caps": (0, 0, 1, 0, 0)},
                       {"caps": (False,)*5}, {"no_new_privs": 0}, {"seccomp_mode": 0},
                       {"filter_sha256": h(b"unknown")}, {"uid_map": ((1000, 0, 1),)},
                       {"gid_map": ((1000, 60002, 2),)}):
            with self.subTest(fields=fields):
                self.rejected(processes=(replace(self.proc, **fields),))

    def test_ambient_fd_env_root_cwd(self):
        for fields in ({"fds": self.proc.fds+((3, "socket", 50),)}, {"fds": ((0, "pipe", 8),)+self.proc.fds[1:]},
                       {"env": (("TOKEN", "dummy"),)}, {"root": self.orig}, {"cwd": self.orig}):
            self.rejected(processes=(replace(self.proc, **fields),))

    def test_links_aliases_special_files(self):
        d, f = self.s.copy_entries
        for fields in ({"links": 2}, {"kind": "symlink"}, {"kind": "socket"}, {"node": self.orig},
                       {"node": d.node}, {"mode": 0o4755}, {"mode": 0o666}, {"size": True}):
            self.rejected(copy_entries=(d, replace(f, **fields)))
        self.rejected(copy_entries=(replace(d, kind="symlink"), f))
        self.rejected(original_entries=(self.s.original_entries[0], replace(f, node=iso.Node(1, 70), links=2)))

    def test_exact_source_and_initial_copy(self):
        for k in ("copy_entries", "original_entries"):
            d, f = getattr(self.s, k)
            for rows in ((d,), (f,), (d, f, f), (d, replace(f, sha256=h(b"other")))):
                with self.subTest(k=k):
                    self.rejected(**{k: rows})

    def test_changed_copy_does_not_change_original(self):
        b = self.start()
        d, f = self.s.copy_entries
        changed = replace(self.s, copy_entries=(d, replace(f, size=6, sha256=h(b"y = 2\n"))))
        self.assertEqual(iso.verify_during(self.plan, b, self.a, Probe(changed), now=1000), b)
        self.assertEqual(changed.original_entries, self.s.original_entries)
        d, f = self.s.original_entries
        with self.assertRaises(iso.Denied):
            iso.verify_during(self.plan, b, self.a, Probe(replace(changed, original_entries=(
                d, replace(f, size=6, sha256=h(b"y = 2\n"))))), now=1000)

    def test_drift_same_flags_replaced_mount_or_process(self):
        b = self.start()
        for fields in ({"mounts": (self.rt, replace(self.w, mount_id=202))}, {"epoch": 9},
                       {"leader": (810, 41), "processes": (replace(self.proc, start=41),)}):
            with self.subTest(fields=fields), self.assertRaises(iso.Denied):
                iso.verify_during(self.plan, b, self.a, Probe(replace(self.s, **fields)), now=1000)

    def test_grant_replacement_or_missing_binding(self):
        b = self.start()
        self.a.grant = self.grant | {"expires": 2001}
        for binding in (b, None, {}):
            with self.assertRaises(iso.Denied):
                iso.verify_during(self.plan, binding, self.a, Probe(self.s), now=1000)

    def test_probe_failure_redacts_details(self):
        class Unavailable:
            def sample(inner, run, nonce):
                raise OSError("sensitive probe details")
        with self.assertRaisesRegex(iso.Denied, "^evidence-unavailable$"):
            iso.verify_start(self.plan, self.a, Unavailable(), now=1000)


if __name__ == "__main__":
    unittest.main()
