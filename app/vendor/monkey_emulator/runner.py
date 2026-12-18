"""Entry point for MonkeyBot's locally vendored Ant Legion emulator engine."""
from pathlib import Path
import sys

_ENGINE_ROOT = Path(__file__).resolve().parent
if str(_ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(_ENGINE_ROOT))

from engine.ant_legion_cli import main


if __name__ == "__main__":
    main()
