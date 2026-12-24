"""Where each feature runs on each host. Unknown combinations are refused."""
from . import VMError

NATIVE, GUEST, NONE = 'native', 'vm', 'unavailable'
MATRIX = {
    'provider': {'windows': NATIVE, 'macos': NATIVE},
    'sandbox': {'windows': GUEST, 'macos': GUEST},
    'autopilot': {'windows': GUEST, 'macos': GUEST},
    'mcp': {'windows': GUEST, 'macos': GUEST},
    'mp4': {'windows': GUEST, 'macos': GUEST},
    'documents': {'windows': NATIVE, 'macos': GUEST},
    # The watcher needs Linux x86-64, X11 and AT-SPI. Unproven inside WSLg.
    'watcher': {'windows': NONE, 'macos': NONE},
}


def route(feature, host):
    try:
        return MATRIX[feature][host]
    except KeyError:
        raise VMError('unsupported', f'No route for {feature} on {host}') from None


def require_guest(feature, host):
    if route(feature, host) != GUEST:
        raise VMError('unsupported', f'{feature} does not run in the VM on {host}')
