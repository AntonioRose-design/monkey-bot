"""Run the upstream Emulator unit suite against MonkeyBot's vendored engine."""
from pathlib import Path
import sys

VENDORED_ENGINE_ROOT = (
    Path(__file__).resolve().parents[2]
    / "app" / "vendor" / "monkey_emulator"
)
if not VENDORED_ENGINE_ROOT.is_dir():
    raise RuntimeError("Monkey Emulator vendored engine is missing from this checkout.")
sys.path.insert(0, str(VENDORED_ENGINE_ROOT))
