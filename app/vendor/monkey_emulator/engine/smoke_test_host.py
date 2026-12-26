"""Non-destructive real-host smoke tests for Monkey Emulator + Ant Legion."""
from __future__ import annotations
import argparse, json, os, platform, shutil, socket, subprocess, sys, uuid
from pathlib import Path

from engine import ant_legion_runtime as runtime
from engine import bootstrap
from engine import unattended_install
from engine.qemu_launch import cpu_args


def _host_system() -> str:
    if os.name == "nt":
        return "Windows"
    if sys.platform == "darwin":
        return "Darwin"
    return "Linux"


def _exists(binary):
    return bool(binary and (Path(binary).is_file() or shutil.which(str(binary))))


def _run_hidden(args, **kwargs):
    if os.name == "nt":
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return subprocess.run(args, **kwargs)


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _heartbeat_service_checks():
    system = _host_system()
    services = [
        ("host_heartbeat", "MonkeyBot Host Heartbeat", "monkeybot-host-heartbeat.service", "com.monkeybot.monkeybot-host-heartbeat"),
        ("runtime_heartbeat", "MonkeyBot Android Runtime Heartbeat", "monkeybot-android-runtime-heartbeat.service", "com.monkeybot.monkeybot-android-runtime-heartbeat"),
    ]
    results = []
    for key, windows_name, linux_name, mac_name in services:
        try:
            if system == "Windows":
                result = _run_hidden(
                    ["schtasks.exe", "/Query", "/TN", windows_name, "/FO", "LIST"],
                    capture_output=True, text=True, timeout=10, check=False,
                )
                active = result.returncode == 0 and "running" in (result.stdout or "").lower()
                diagnostic = (result.stdout or result.stderr or "").strip()[-240:]
            elif system == "Linux":
                result = _run_hidden(
                    ["systemctl", "--user", "is-active", linux_name],
                    capture_output=True, text=True, timeout=10, check=False,
                )
                active = result.returncode == 0 and (result.stdout or "").strip() == "active"
                diagnostic = (result.stdout or result.stderr or "").strip()[-240:]
            elif system == "Darwin":
                result = _run_hidden(
                    ["launchctl", "list", mac_name],
                    capture_output=True, text=True, timeout=10, check=False,
                )
                active = result.returncode == 0
                diagnostic = (result.stdout or result.stderr or "").strip()[-240:]
            else:
                active, diagnostic = False, "Unsupported host operating system."
        except (OSError, subprocess.TimeoutExpired) as exc:
            active, diagnostic = False, str(exc)
        results.append({
            "name": key, "ok": active,
            "message": "Heartbeat service is active." if active else
                "Heartbeat service is not active. Complete verified Auto-Setup to enroll and start it.",
            "details": diagnostic,
        })
    return results


def _qemu_acceleration_probe(qemu):
    preferred = unattended_install.select_accelerator(qemu)
    attempts = [preferred] if preferred == "tcg" else [preferred, "tcg"]
    failures = []
    for accel in attempts:
        port = unattended_install._qmp_port()
        command = [
            qemu, "-nodefaults", "-no-user-config", "-machine", "q35",
            "-accel", accel, *cpu_args(), "-m", "64", "-S", "-display", "none",
            "-serial", "none", "-monitor", "none",
            "-qmp", f"tcp:127.0.0.1:{port},server=on,wait=off",
        ]
        process = None
        qmp = None
        try:
            process = unattended_install.popen_hidden(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, close_fds=os.name != "nt",
            )
            qmp = unattended_install._qmp_connect(port, process, timeout=12)
            qmp[2]("query-status")
            qmp[2]("quit")
            process.wait(timeout=12)
            if accel != preferred:
                warning = f"{preferred.upper()} is unavailable on this host; the TCG software fallback launched successfully."
            elif accel == "tcg":
                warning = "WHPX/KVM hardware acceleration is unavailable; the TCG software fallback launched successfully."
            else:
                warning = None
            return {"ok": True, "accelerator": accel, "preferred_accelerator": preferred,
                    "fallback_used": accel != preferred, "warning": warning}
        except Exception as exc:
            failures.append(f"{accel}: {type(exc).__name__}: {exc}")
            if process is not None and process.poll() is None:
                try:
                    if qmp:
                        qmp[2]("quit")
                    process.terminate()
                    process.wait(timeout=5)
                except Exception:
                    try:
                        process.kill()
                    except Exception:
                        pass
        finally:
            if qmp:
                try:
                    qmp[1].close()
                    qmp[0].close()
                except OSError:
                    pass
    return {"ok": False, "accelerator": None, "diagnostic": "; ".join(failures),
            "message": "QEMU could not launch with the detected accelerator or TCG fallback."}



def _verify_ant_legion_launch(preferred_instance_id: str) -> dict:
    """Check the scratch guest first, then existing managed overlays where the game is installed."""
    diagnostics = []
    try:
        candidates = runtime.list_instances()
    except Exception as exc:
        return {"verified": False, "reason": "Could not enumerate emulator instances: " + str(exc)}

    # Keep the short-lived smoke guest first, then prefer the default provisioned
    # profile. Game APKs are commonly installed in an instance overlay, not base.
    candidates = [
        item for item in candidates
        if str(item.get("id") or "") == preferred_instance_id
        or str(item.get("name") or "") == "MonkeyEmu-01"
        or item.get("runtime_verified") is True
        or item.get("game_foreground_verified") is True
        or item.get("ant_legion_installed") is True
    ]
    candidates = sorted(
        candidates,
        key=lambda item: (
            0 if str(item.get("id") or "") == preferred_instance_id else 1,
            0 if str(item.get("name") or "") == "MonkeyEmu-01" else 1,
        ),
    )
    seen = set()
    for row in candidates:
        instance_id = str(row.get("id") or "").strip()
        if not instance_id or instance_id in seen:
            continue
        seen.add(instance_id)
        was_running = bool(row.get("running"))
        started_by_test = False
        try:
            item = runtime._find(instance_id)
            if not item.get("running"):
                started_by_test = True
                boot = runtime.start(instance_id, boot_timeout=240, launch_game=False)
                if not boot.get("boot_verified"):
                    diagnostics.append({
                        "instance_id": instance_id,
                        "reason": "Android boot/ADB was not verified.",
                        "boot": boot,
                    })
                    continue
            elif not item.get("boot_verified"):
                boot = runtime.wait_for_boot(instance_id, timeout=180)
                if not boot.get("boot_verified"):
                    diagnostics.append({
                        "instance_id": instance_id,
                        "reason": "Running Android instance did not pass ADB boot verification.",
                        "boot": boot,
                    })
                    continue

            item = runtime._find(instance_id)
            serial = f"127.0.0.1:{int(item['adb_port'])}"
            if not runtime._package_installed(serial):
                diagnostics.append({
                    "instance_id": instance_id,
                    "reason": "com.global.antgame is not installed in this instance overlay.",
                })
                continue

            game = runtime.launch_ant_legion(instance_id, timeout=90)
            return {
                **game,
                "instance_id": instance_id,
                "adb_serial": serial,
                "used_existing_instance": instance_id != preferred_instance_id,
            }
        except (OSError, RuntimeError, TimeoutError, ValueError, KeyError) as exc:
            diagnostics.append({
                "instance_id": instance_id,
                "reason": f"{type(exc).__name__}: {exc}",
            })
        finally:
            if started_by_test and not was_running:
                try:
                    runtime.stop(instance_id)
                except Exception as exc:
                    diagnostics.append({
                        "instance_id": instance_id,
                        "cleanup_warning": f"Could not restore the instance to stopped state: {type(exc).__name__}.",
                    })

    return {
        "verified": False,
        "reason": "Ant Legion was not found in the booted base image or any existing instance overlay.",
        "next_step": "Install com.global.antgame from the official Google Play Store inside the guest (manual sign-in), then rerun the smoke test.",
        "diagnostics": diagnostics[:12],
    }

def run_smoke_test(*, check_heartbeats=True) -> dict:
    checks = []
    warnings = []

    qemu = bootstrap.locate_qemu()
    if not _exists(qemu):
        checks.append({
            "name": "qemu", "ok": False,
            "message": "QEMU is missing. Install it with Auto-Setup or install qemu-system-x86_64 and add it to PATH.",
        })
        return {"ok": False, "checks": checks, "warnings": warnings}

    try:
        version = _run_hidden([qemu, "--version"], capture_output=True, text=True, timeout=10, check=False)
        qemu_ok = version.returncode == 0
        qemu_detail = (version.stdout or version.stderr or "QEMU did not return a version.")[:240]
    except (OSError, subprocess.TimeoutExpired) as exc:
        qemu_ok, qemu_detail = False, str(exc)
    checks.append({"name": "qemu_binary", "ok": qemu_ok, "details": qemu_detail,
                   "message": "QEMU binary is executable." if qemu_ok else
                   "QEMU could not execute. Reinstall QEMU and verify its path."})
    if not qemu_ok:
        return {"ok": False, "checks": checks, "warnings": warnings}

    accel = _qemu_acceleration_probe(qemu)
    checks.append({"name": "qemu_acceleration", **accel})
    if accel.get("warning"):
        warnings.append(accel["warning"])
    if not accel["ok"]:
        return {"ok": False, "checks": checks, "warnings": warnings}

    adb = runtime.adb_binary()
    if not _exists(adb):
        checks.append({
            "name": "adb", "ok": False,
            "message": "Android Debug Bridge (ADB) is missing. Install Android platform-tools or expose the bundled LDPlayer/Android SDK adb.exe on PATH.",
        })
        return {"ok": False, "checks": checks, "warnings": warnings}
    checks.append({"name": "adb", "ok": True, "message": "ADB executable is available.", "path": adb})

    try:
        base = runtime.verify_base()
        checks.append({"name": "base_qcow2", "ok": True, "path": str(base),
                       "message": "Managed base QCOW2 checksum is valid."})
    except Exception as exc:
        checks.append({"name": "base_qcow2", "ok": False, "message": str(exc),
                       "next_step": "Run unattended Auto-Setup or import a bootable QCOW2 with its SHA-256 sidecar."})
        return {"ok": False, "checks": checks, "warnings": warnings}

    instance = None
    instance_folder = None
    boot = None
    game = None
    try:
        adb_port = _free_port()
        instance = runtime.create(
            "Host Smoke " + uuid.uuid4().hex[:6],
            adb_port=adb_port, vnc_port=None, display_mode="none",
        )
        instance_folder = Path(instance["disk"]).parent
        boot = runtime.start(instance["id"], boot_timeout=300, launch_game=False)
        if not boot.get("boot_verified"):
            checks.append({
                "name": "qcow2_adb_boot", "ok": False,
                "message": "The base QCOW2 did not complete Android boot and ADB authorization.",
                "details": boot,
                "next_step": "Check QEMU acceleration, firewall/loopback restrictions, the Android serial log and ADB authorization.",
            })
            return {"ok": False, "checks": checks, "warnings": warnings}
        checks.append({
            "name": "qcow2_adb_boot", "ok": True,
            "message": "Managed QCOW2 booted; localhost ADB is connected and Android reports boot completed.",
            "serial": f"127.0.0.1:{adb_port}",
        })

        game = _verify_ant_legion_launch(str(instance["id"]))
        game_ok = bool(game.get("verified"))
        checks.append({
            "name": "ant_legion", "ok": game_ok,
            "message": "com.global.antgame is installed and foreground launch was verified." if game_ok else
                "Ant Legion was not verified in the base image or an existing instance overlay.",
            "details": game,
        })
        if not game_ok:
            return {"ok": False, "checks": checks, "warnings": warnings}
    except Exception as exc:
        checks.append({
            "name": "guest_runtime", "ok": False, "message": str(exc),
            "next_step": "Check QEMU/ADB logs and rerun Auto-Setup after Android boot has been verified.",
        })
        return {"ok": False, "checks": checks, "warnings": warnings}
    finally:
        if instance:
            try:
                runtime.stop(instance["id"])
            except Exception:
                pass
        if instance_folder and instance_folder.exists():
            shutil.rmtree(instance_folder, ignore_errors=True)

    if check_heartbeats:
        heartbeat_checks = _heartbeat_service_checks()
        checks.extend(heartbeat_checks)
    else:
        warnings.append("Heartbeat service checks were explicitly skipped.")
    return {"ok": all(item.get("ok", False) for item in checks),
            "checks": checks, "warnings": warnings}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-heartbeats", action="store_true",
                        help="skip MonkeyBot host/runtime heartbeat service checks")
    parser.add_argument("--pretty", action="store_true", help="pretty-print JSON output")
    args = parser.parse_args(argv)
    result = run_smoke_test(check_heartbeats=not args.skip_heartbeats)
    print(json.dumps(result, indent=2 if args.pretty else None))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
