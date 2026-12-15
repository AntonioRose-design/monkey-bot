"""Application management for a verified local Android guest."""
import re
import subprocess
from pathlib import Path
from engine.adb_readiness import readiness


def _run(adb, port, *args):
    if not readiness(adb, port)["ready"]:
        raise RuntimeError("Android guest is not ready")
    return subprocess.run([adb, "-s", f"127.0.0.1:{port}", *args],
                          capture_output=True, text=True, check=True, timeout=180)


def install_apk(adb, port, apk):
    path = Path(apk).resolve(strict=True)
    if not path.is_file() or path.suffix.lower() != ".apk":
        raise ValueError("Select an APK file")
    result = _run(adb, port, "install", "-r", str(path))
    if "Success" not in result.stdout.splitlines():
        raise RuntimeError("APK installation not confirmed")
    return result.stdout


def launch_app(adb, port, package):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)+", package):
        raise ValueError("Invalid package name")
    result = _run(adb, port, "shell", "monkey", "-p", package,
                  "-c", "android.intent.category.LAUNCHER", "1")
    if "Events injected: 1" not in result.stdout:
        raise RuntimeError("Launcher event not confirmed")
    return result.stdout
