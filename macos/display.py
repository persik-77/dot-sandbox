"""Native macOS desktop. X11 and Xvfb are not used."""
import os


def choose(env=None):
    env = os.environ if env is None else env
    if any(env.get(key) for key in ('SSH_TTY', 'SSH_CLIENT', 'SSH_CONNECTION')):
        return 'ssh'
    return 'native'


def describe(env=None):
    mode = choose(env)
    if mode == 'ssh':
        raise RuntimeError('SSH session has no local macOS desktop')
    return 'native macOS desktop'
