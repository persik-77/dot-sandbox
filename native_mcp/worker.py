"""Private Linux Python check process: no project import until after confinement."""
import ctypes as c
import errno
import importlib.abc
import importlib.util
import json
import os
import resource
import sys
import unittest


def confine():
    for key, limit in ((resource.RLIMIT_AS, 128 << 20), (resource.RLIMIT_CPU, 2),
                       (resource.RLIMIT_CORE, 0), (resource.RLIMIT_FSIZE, 0),
                       (resource.RLIMIT_NOFILE, 8)):
        resource.setrlimit(key, (limit, limit))
    libc = c.CDLL(None)
    # Also bound a sleeping child if its supervising process disappears.
    if libc.prctl(1, 9, 0, 0, 0) != 0 or os.getppid() != int(sys.argv[1]):
        raise RuntimeError
    sec = c.CDLL('libseccomp.so.2')
    if libc.prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        raise RuntimeError
    sec.seccomp_init.restype = c.c_void_p
    context = c.c_void_p(sec.seccomp_init(0x00050000 | errno.EPERM))
    if not context:
        raise RuntimeError
    # No open/stat, process creation, signals to peers, IPC, sockets, exec or io_uring.
    calls = ('read write close exit exit_group brk mmap munmap mprotect mremap madvise '
             'rt_sigaction rt_sigprocmask rt_sigreturn sigaltstack clock_gettime '
             'clock_nanosleep gettimeofday getpid gettid futex sched_yield getrandom')
    for name in calls.split():
        nr = sec.seccomp_syscall_resolve_name(name.encode())
        if nr < 0 or sec.seccomp_rule_add(context, 0x7fff0000, nr, 0) != 0:
            raise RuntimeError
    if sec.seccomp_load(context) != 0:
        raise RuntimeError


class Source(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, tree):
        self.tree = tree

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.tree:
            return importlib.util.spec_from_loader(fullname, self)

    def exec_module(self, module):
        name = module.__name__
        module.__file__ = name + '.py'
        exec(compile(self.tree[name], module.__file__, 'exec'), module.__dict__)


def main():
    try:
        check, tree = json.load(sys.stdin)
        os.close(0)
        confine()
    except Exception:
        return 125
    if check == 'compile':
        for path, text in tree.items():
            compile(text, path, 'exec')
        print('Compiled', len(tree))
        return 0
    modules = {path[:-3]: text for path, text in tree.items()}
    if check != 'unittest' or modules.keys() & sys.modules.keys():
        return 125
    sys.meta_path.insert(0, Source(modules))
    names = sorted(name for name in modules if name.startswith('test_'))
    tests = unittest.defaultTestLoader.loadTestsFromNames(names)
    if not tests.countTestCases():
        return 125
    result = unittest.TextTestRunner().run(tests)
    if not result.wasSuccessful():
        return 1
    return 0 if result.testsRun > len(result.skipped) else 125


if __name__ == '__main__':
    # Distinguish normal harness completion from a test calling exit(0).
    # This is not an attestation: project code controls the whole worker.
    status = main()
    sys.exit(42 if status == 0 else status)
