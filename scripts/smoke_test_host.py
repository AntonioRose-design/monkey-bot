"""Run the bundled Monkey Emulator non-destructive host smoke checks."""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.monkey_emulator_manager import smoke_test_host


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-heartbeats", action="store_true",
                        help="skip host/runtime heartbeat service health checks")
    parser.add_argument("--pretty", action="store_true",
                        help="pretty-print the diagnostic JSON")
    args = parser.parse_args(argv)
    result = smoke_test_host(skip_heartbeats=args.skip_heartbeats)
    print(json.dumps(result, indent=2 if args.pretty else None))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
