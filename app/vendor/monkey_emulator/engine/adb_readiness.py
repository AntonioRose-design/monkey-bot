"""Probe a specific local guest; never target a physical phone."""
import subprocess


def readiness(adb: str, port: int) -> dict:
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        raise ValueError("Invalid local guest port")
    serial = f"127.0.0.1:{port}"

    def run(*args):
        return subprocess.run([adb, *args], capture_output=True,
                              text=True, timeout=10, check=False)

    try:
        run("connect", serial)
        state = run("-s", serial, "get-state")
        if state.returncode or state.stdout.strip() != "device":
            return {"serial": serial, "ready": False, "reason": "adb_unavailable"}
        boot = run("-s", serial, "shell", "getprop", "sys.boot_completed")
        if boot.returncode or boot.stdout.strip() != "1":
            return {"serial": serial, "ready": False, "reason": "boot_pending"}
        package = run("-s", serial, "shell", "service", "check", "package")
        ready = package.returncode == 0 and package.stdout.strip() == "Service package: found"
        return {"serial": serial, "ready": ready,
                "reason": "ready" if ready else "package_service_pending"}
    except (OSError, subprocess.TimeoutExpired):
        return {"serial": serial, "ready": False, "reason": "probe_failed"}
