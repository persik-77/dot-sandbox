"""Darwin tunnel-client prerequisite. No external tunnel is started."""
import shutil


def client():
    return shutil.which('tunnel-client')


def status():
    path = client()
    if not path:
        return {'available': False, 'reason': 'tunnel-client is not installed'}
    return {'available': True, 'path': path}
