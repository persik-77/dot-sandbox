"""Darwin Watcher contract. X11 and AT-SPI are Linux-only."""


def available():
    return False


def reason():
    return 'Watcher on Darwin has no X11 lane. Native Accessibility control is not implemented.'
