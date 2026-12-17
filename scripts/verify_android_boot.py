#!/usr/bin/env python3
"""Verify Android boot, ADB authorization and Ant Legion on one managed nest."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VENDOR_ROOT = ROOT / "app" / "vendor" / "monkey_emulator"
if VENDOR_ROOT.is_dir():
    sys.path.insert(0, str(VENDOR_ROOT))

from engine import ant_legion_runtime as runtime  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--instance-name", default="MonkeyEmu-01")
    parser.add_argument("--instance-id", default="")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--no-launch-game", action="store_true",
                        help="Verify package installation without bringing Ant Legion to foreground.")
    parser.add_argument("--start-if-stopped", action="store_true",
                        help="Start the selected managed guest before checking it.")
    args = parser.parse_args()

    try:
        if not 30 <= args.timeout <= 900:
            raise ValueError("--timeout must be between 30 and 900 seconds.")
        rows = runtime.list_instances()
        item = next((row for row in rows if (
            (args.instance_id and str(row.get("id")) == args.instance_id)
            or (not args.instance_id and str(row.get("name")) == args.instance_name)
        )), None)
        if item is None:
            raise RuntimeError("Managed nest was not found. Run Auto-Setup to create MonkeyEmu-01.")
        instance_id = str(item.get("id") or "")
        if not instance_id:
            raise RuntimeError("The selected managed nest has no instance ID.")

        if not item.get("running"):
            if not args.start_if_stopped:
                raise RuntimeError(
                    "The managed nest is stopped. Re-run with --start-if-stopped "
                    "to start it and verify Android."
                )
            boot = runtime.start(instance_id, boot_timeout=args.timeout, launch_game=False)
        else:
            boot = runtime.wait_for_boot(instance_id, timeout=args.timeout)

        if not boot.get("boot_verified"):
            raise RuntimeError("Android did not pass boot/ADB verification: " + str(boot.get("reason") or boot))

        current = runtime._find(instance_id)
        serial = "127.0.0.1:" + str(int(current["adb_port"]))
        device = runtime._adb(serial, "get-state", timeout=12)
        if device.returncode or (device.stdout or "").strip() != "device":
            raise RuntimeError("ADB is not authorized and online for " + serial + ".")
        package = runtime._adb(serial, "shell", "pm", "path", runtime.PACKAGE, timeout=15)
        if package.returncode or "package:" not in (package.stdout or ""):
            raise RuntimeError("Ant Legion package " + runtime.PACKAGE + " is not installed on the guest.")

        game = None
        if not args.no_launch_game:
            game = runtime.launch_ant_legion(instance_id, timeout=90)
            if not game.get("verified"):
                raise RuntimeError("Ant Legion did not pass foreground verification: " + str(game))
        report = {
            "ok": True,
            "instance_name": current.get("name"),
            "instance_id": instance_id,
            "adb_serial": serial,
            "adb_state": "device",
            "android_boot_verified": True,
            "package": runtime.PACKAGE,
            "package_installed": True,
            "game_foreground_verified": bool(game and game.get("verified")),
            "game": game,
            "message": "Android boot and authenticated ADB checks passed."
                + (" Ant Legion foreground verification passed." if game else ""),
        }
        print(json.dumps(report, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({
            "ok": False,
            "error": str(exc)[:700],
            "instance_name": args.instance_name,
        }, indent=2), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
