"""Single source of truth for MonkeyBot version labels.

Every user-visible version string (API metadata, health, desktop build
endpoint, UI pills/tags) reads from here so the universes never drift
into competing numbers again (Vision 6.0 vs 7.0, commit hashes as the
headline, etc.). Bump here only.
"""

APP_VERSION = "0.6.0"
VISION_VERSION = "7.0"
VISION_LABEL = f"Vision {VISION_VERSION}"
APP_LABEL = f"MonkeyBot v{APP_VERSION}"
