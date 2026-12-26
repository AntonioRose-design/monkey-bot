"""Safe host-side setup and lifecycle helpers for the bundled Monkey Emulator CLI."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import sys
from pathlib import Path
from urllib.parse import urlparse
from typing import Any

from .emulator_scanner import find_monkeybot_adb, probe_monkey_emulator
from .process_utils import popen_hidden, run_hidden

MONKEY_EMULATOR_ENGINE_COMMIT = "b5c88a8fd1c661b3c45e54ab3724d8bd02215ab9"
BUNDLED_ENGINE_ROOT = Path(__file__).resolve().parent / "vendor" / "monkey_emulator"
BUNDLED_ENGINE_RUNNER = BUNDLED_ENGINE_ROOT / "runner.py"
MAX_DISK_UPLOAD = 16 * 1024**3
MAX_APK_UPLOAD = 2 * 1024**3
_DISK_SUFFIXES = {".qcow2", ".img", ".raw", ".vmdk"}
_UPLOAD_ROOT = Path(os.environ.get("MONKEY_EMULATOR_UPLOAD_DIR", Path.home() / ".monkey-emulator" / "uploads")).expanduser()


def _cli_path() -> str:
    probe = probe_monkey_emulator()
    path = str(probe.get("cli_path") or "").strip()
    if not path:
        raise FileNotFoundError("Monkey Emulator CLI is not installed or discoverable on this host.")
    return path


def _run_cli_streaming(command: list[str], *, timeout: int,
                       progress_callback) -> dict[str, Any]:
    """Run the bundled CLI and forward flushed @@MONKEY_PROGRESS events."""
    import queue
    import threading
    import time

    process = popen_hidden(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
        close_fds=(os.name != "nt"),
    )
    if process.stdout is None or process.stderr is None:
        raise RuntimeError("Could not capture Monkey Emulator setup progress.")

    # Never back-pressure the pipe reader on a bounded Python queue: if the
    # callback is slow this can stop draining stdout, block the child on a full
    # pipe, and prevent both process exit and EOF delivery on Windows.
    messages: queue.Queue[str | None] = queue.Queue()
    stderr_chunks: list[str] = []

    def read_stdout() -> None:
        try:
            for line in process.stdout:
                messages.put(line)
        finally:
            messages.put(None)

    def read_stderr() -> None:
        stderr_chunks.append(process.stderr.read())

    stdout_thread = threading.Thread(target=read_stdout, name="monkey-emu-progress", daemon=True)
    stderr_thread = threading.Thread(target=read_stderr, name="monkey-emu-stderr", daemon=True)
    stdout_thread.start()
    stderr_thread.start()

    output: list[str] = []
    deadline = time.monotonic() + max(5, min(int(timeout), 7200))
    eof = False
    timed_out = False
    try:
        while not eof:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            try:
                line = messages.get(timeout=min(1.0, remaining))
            except queue.Empty:
                continue
            if line is None:
                eof = True
                continue
            if line.startswith("@@MONKEY_PROGRESS "):
                try:
                    event = json.loads(line[len("@@MONKEY_PROGRESS "):])
                    if callable(progress_callback):
                        progress_callback(
                            str(event.get("stage") or "setup"),
                            int(event.get("progress") or 0),
                            str(event.get("message") or "Working…"),
                        )
                except (TypeError, ValueError, json.JSONDecodeError):
                    output.append(line)
                except Exception:
                    # A UI progress listener must not terminate the host operation.
                    pass
            else:
                output.append(line)
    except BaseException:
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        # Killing the CLI closes its inherited stdout/stderr handles. Drain and
        # join both readers before closing streams so no test/client thread leaks.
        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)
        for stream in (process.stdout, process.stderr):
            try:
                stream.close()
            except (AttributeError, OSError):
                pass
        raise
    else:
        try:
            returncode = process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                process.kill()
            except OSError:
                pass
            try:
                returncode = process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                returncode = -1
        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)
        for stream in (process.stdout, process.stderr):
            try:
                stream.close()
            except (AttributeError, OSError):
                pass
    if timed_out:
        raise TimeoutError("Monkey Emulator setup timed out while streaming progress.")
    if stdout_thread.is_alive() or stderr_thread.is_alive():
        raise RuntimeError("Monkey Emulator progress readers did not stop after the CLI exited.")
    stderr = "".join(stderr_chunks).strip()
    stdout = "".join(output).strip()
    if returncode:
        detail = stderr or stdout or f"CLI exited with {returncode}"
        try:
            parsed = json.loads(detail)
            detail = parsed.get("error", detail) if isinstance(parsed, dict) else detail
        except ValueError:
            pass
        raise RuntimeError(str(detail)[:700])
    try:
        result = json.loads(stdout) if stdout else {}
    except ValueError as exc:
        raise RuntimeError("Monkey Emulator CLI returned invalid JSON after streaming setup progress.") from exc
    return result if isinstance(result, dict) else {"result": result}


def run_cli(command: str, *args: str, timeout: int = 240,
            progress_callback=None) -> dict[str, Any]:
    cli = _cli_path()
    cli_command = [sys.executable, cli] if Path(cli).suffix.lower() == ".py" else [cli]
    command_args = [*cli_command, command, *[str(value) for value in args]]
    try:
        if progress_callback is not None and command == "auto-provision-all":
            return _run_cli_streaming(
                [*command_args, "--stream-progress"],
                timeout=max(5, min(int(timeout), 7200)),
                progress_callback=progress_callback,
            )
        completed = run_hidden(
            command_args,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=max(5, min(int(timeout), 7200)), check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise TimeoutError(f"Monkey Emulator {command} timed out.") from exc
    except OSError as exc:
        raise RuntimeError(f"Could not start Monkey Emulator CLI: {exc}") from exc
    output = (completed.stdout or "").strip()
    if completed.returncode:
        detail = (completed.stderr or output or f"CLI exited with {completed.returncode}").strip()
        try:
            parsed = json.loads(detail)
            detail = parsed.get("error", detail) if isinstance(parsed, dict) else detail
        except ValueError:
            pass
        raise RuntimeError(str(detail)[:700])
    try:
        result = json.loads(output) if output else {}
    except ValueError as exc:
        raise RuntimeError("Monkey Emulator CLI returned invalid JSON.") from exc
    return result if isinstance(result, dict) else {"result": result}


def _add_path_directory(directory: Path) -> None:
    """Add an existing tool directory to this process PATH once."""
    try:
        if not directory.is_dir():
            return
        resolved = str(directory.resolve())
    except OSError:
        return
    entries = os.environ.get("PATH", "").split(os.pathsep)
    normalized = {os.path.normcase(os.path.abspath(item)) for item in entries if item}
    if os.path.normcase(os.path.abspath(resolved)) not in normalized:
        os.environ["PATH"] = resolved + (os.pathsep + os.environ["PATH"] if os.environ.get("PATH") else "")


def _qemu_paths() -> tuple[str | None, str | None]:
    if platform.system() == "Windows":
        program_files = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        directories = [program_files / "qemu", program_files / "QEMU",
                       Path(r"C:\Program Files\qemu"),
                       Path(r"C:\Program Files (x86)\qemu"),
                       Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "qemu"]
        local_app_data = Path(os.environ.get("LOCALAPPDATA", ""))
        winget_packages = local_app_data / "Microsoft" / "WinGet" / "Packages"
        if winget_packages.is_dir():
            directories.extend(sorted(winget_packages.glob("SoftwareFreedomConservancy.QEMU*")))
        for directory in directories:
            _add_path_directory(directory)
        qemu = next((str(p / "qemu-system-x86_64.exe") for p in directories if (p / "qemu-system-x86_64.exe").is_file()), None)
        qemu_img = next((str(p / "qemu-img.exe") for p in directories if (p / "qemu-img.exe").is_file()), None)
        return (qemu or shutil.which("qemu-system-x86_64.exe") or shutil.which("qemu-system-x86_64"),
                qemu_img or shutil.which("qemu-img.exe") or shutil.which("qemu-img"))
    qemu = next((str(p) for p in (Path("/usr/bin/qemu-system-x86_64"), Path("/usr/local/bin/qemu-system-x86_64")) if p.is_file()), None) or shutil.which("qemu-system-x86_64")
    qemu_img = next((str(p) for p in (Path("/usr/bin/qemu-img"), Path("/usr/local/bin/qemu-img")) if p.is_file()), None) or shutil.which("qemu-img")
    return qemu, qemu_img


def install_engine() -> dict[str, Any]:
    """Expose the vendored Monkey Emulator CLI without network or pip installation."""
    if not BUNDLED_ENGINE_RUNNER.is_file():
        raise RuntimeError("The bundled Monkey Emulator runtime is missing from this MonkeyBot installation.")
    return {"installed": True, "already_present": True, "bundled": True,
            "cli": str(BUNDLED_ENGINE_RUNNER), "source_commit": MONKEY_EMULATOR_ENGINE_COMMIT}


def _adb_path() -> str | None:
    """Reuse MonkeyBot's shared platform-tools / LDPlayer ADB discovery."""
    found = find_monkeybot_adb()
    if not found:
        return None
    _add_path_directory(Path(found).resolve().parent)
    return str(Path(found).resolve())


def install_qemu() -> dict[str, Any]:
    """Install system QEMU directly; the emulator Python runtime is already bundled."""
    engine = install_engine()
    qemu, qemu_img = _qemu_paths()
    system = platform.system()
    commands: list[list[str]] = []
    if not (qemu and qemu_img):
        if system == "Windows":
            if not shutil.which("winget"):
                raise RuntimeError("QEMU is missing and winget is unavailable. Install \"App Installer\" from the Microsoft Store (free), restart MonkeyBot, then tap 1. Install QEMU again.")
            commands.append(["winget", "install", "-e", "--id", "SoftwareFreedomConservancy.QEMU",
                             "--accept-source-agreements", "--accept-package-agreements",
                             "--silent", "--disable-interactivity"])
        elif system == "Linux":
            if not shutil.which("apt-get"):
                raise RuntimeError("Automatic QEMU setup supports Debian/Ubuntu/ChromeOS Linux hosts with apt-get.")
            prefix = [] if not hasattr(os, "geteuid") or os.geteuid() == 0 else ["sudo"]
            commands.append(prefix + ["apt-get", "install", "-y", "qemu-system-x86", "qemu-utils"])
        else:
            raise RuntimeError("Automatic QEMU setup supports Windows and Debian-family Linux only.")
    for command in commands:
        completed = run_hidden(command, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=1200, check=False)
        if completed.returncode:
            detail = completed.stderr or completed.stdout or f"Installer exited with {completed.returncode}"
            raise RuntimeError(str(detail)[-900:])
        qemu, qemu_img = _qemu_paths()
    if not qemu or not qemu_img:
        raise RuntimeError("The QEMU installer finished, but MonkeyBot still cannot find it. Restart MonkeyBot and tap Refresh prerequisites; if it still says missing, install QEMU free from qemu.org/download (Windows installer), then tap Refresh prerequisites. Monkey Emulator is not ready until QEMU says detected.")
    adb = _adb_path()
    return {"installed": True, "already_present": not commands, "engine": engine,
            "qemu": qemu, "qemu_img": qemu_img, "adb": adb, "commands": commands}



def register_host_heartbeat_agent(instance_id: str, *, base_url: str = "http://127.0.0.1:8000",
                                  api_token: str = "") -> dict[str, Any]:
    """Enroll a host monitor, persist its token in the OS vault and register its OS service."""
    selected = str(instance_id or "").strip()
    if not selected:
        raise ValueError("instance_id is required.")
    from scripts.instance_heartbeat import Config, install_service, secure_store_get, secure_store_set
    admin_token = str(api_token or os.environ.get("MONKEY_BOT_API_TOKEN", "")).strip()
    if not admin_token:
        return {
            "registered": False, "service_registered": False,
            "reason": "The authenticated local desktop session is unavailable; heartbeat auto-enrollment was not attempted.",
        }
    from urllib.request import Request, urlopen
    discovery = Request(
        base_url.rstrip("/") + "/api/instances/discover",
        data=b"{}",
        headers={"Authorization": f"Bearer {admin_token}",
                 "Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urlopen(discovery, timeout=45) as response:
            inventory = json.loads(response.read(2*1024*1024).decode("utf-8"))
        registered_row = next(
            (row for row in inventory.get("instances", [])
             if row.get("discovery_key") == f"monkeyemu:{selected}"),
            None,
        )
    except Exception as exc:
        return {
            "registered": False, "service_registered": False,
            "reason": f"Could not synchronize the verified guest into the local instance registry: {type(exc).__name__}.",
        }
    database_instance_id = str((registered_row or {}).get("id") or selected).strip()
    token = secure_store_get(f"heartbeat:{database_instance_id}")
    if not token:
        from urllib.parse import quote
        endpoint = base_url.rstrip("/") + "/api/instances/" + quote(database_instance_id, safe="") + "/heartbeat/auto-register"
        request = Request(
            endpoint,
            data=b'{"agent":"host","version":"2.0"}',
            headers={"Authorization": f"Bearer {admin_token}",
                     "Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=12) as response:
                registered = json.loads(response.read(2*1024*1024).decode("utf-8"))
        except Exception as exc:
            return {
                "registered": False, "service_registered": False,
                "reason": f"Heartbeat enrollment failed: {type(exc).__name__}.",
            }
        token = str(registered.get("heartbeat_token") or "").strip()
        database_instance_id = str(registered.get("instance_id") or database_instance_id)
        if not token:
            return {
                "registered": False, "service_registered": False,
                "reason": "MonkeyBot did not return a host heartbeat credential.",
            }
        try:
            secure_store_set(f"heartbeat:{database_instance_id}", token)
        except RuntimeError as exc:
            return {
                "registered": False, "service_registered": False,
                "reason": str(exc),
            }
    config = Config(base_url.rstrip("/"), database_instance_id, token)
    try:
        service = install_service(config)
    except Exception as exc:
        return {
            "registered": True, "service_registered": False,
            "credential_storage": "os-vault",
            "reason": f"Credential enrolled securely; background service registration failed: {type(exc).__name__}.",
        }
    return {
        "registered": True, "service_registered": True,
        "service": service, "credential_storage": "os-vault",
        "instance_id": database_instance_id,
        "runtime_instance_id": selected,
    }


def auto_provision_all(*, finalize: bool = False, progress_callback=None,
                       api_token: str = "") -> dict[str, Any]:
    """Install QEMU and run the bundled, verified Android-x86/Ant Legion setup flow."""
    if type(finalize) is not bool:
        raise ValueError("finalize must be a boolean.")

    last = {"stage": "starting", "progress": 0}

    def report(stage: str, progress: int, message: str) -> None:
        last["stage"] = stage
        last["progress"] = progress
        if callable(progress_callback):
            try:
                progress_callback(stage, progress, message)
            except Exception:
                pass

    def _forward(stage: str, progress: int, message: str) -> None:
        last["stage"] = stage
        last["progress"] = progress
        report(stage, progress, message)

    report("qemu", 8, "Checking QEMU and installing missing host tools.")
    host = install_qemu()
    report("android", 24, "QEMU is ready. Resolving the verified Android-x86 installer and provisioning the isolated guest disk.")
    result = run_cli(
        "auto-provision-all", *(["--finalize"] if finalize else []),
        timeout=7200, progress_callback=_forward,
    )
    readiness = result.get("readiness") or probe_monkey_emulator()
    stage = str(result.get("stage") or last["stage"] or "error")
    agents = None
    android_agent = None
    instance_id = str(result.get("instance_id") or "").strip()
    if stage == "ready" and result.get("runtime_verified") and instance_id:
        report("heartbeat", 91, "Android and Ant Legion passed runtime verification. Enrolling the host heartbeat and installing the background service.")
        agents = register_host_heartbeat_agent(instance_id, api_token=api_token)
        if agents.get("registered"):
            guest_rows = (readiness or {}).get("instances") or []
            guest = next((item for item in guest_rows if str(item.get("id") or "") == instance_id), None)
            adb_port = guest.get("adb_port") if isinstance(guest, dict) else None
            if adb_port:
                try:
                    android_agent = deploy_android_agent(
                        instance_id=str(agents.get("instance_id") or instance_id),
                        serial=f"127.0.0.1:{int(adb_port)}",
                        watchdog=True, api_token=api_token
                    )
                except Exception as exc:
                    android_agent = {
                        "success": False,
                        "reason": f"Android watchdog deployment failed: {type(exc).__name__}.",
                    }
            else:
                android_agent = {
                    "success": False,
                    "reason": "The verified guest did not expose an ADB port in the readiness report.",
                }
    _next_steps = {
        "android_base_ready": "Open MonkeyEmu-01, sign in to Google Play yourself and install Ant Legion (com.global.antgame) from the official store, then click 1-Click Auto-Setup again to verify it. MonkeyBot does not transfer APKs.",
        "android_boot_not_verified": "Android did not pass ADB boot verification. Click 1-Click Auto-Setup again to retry the boot check; no installed marker was written.",
        "game_not_verified": "Android booted but Ant Legion was not verified in the guest. Install/update it from the official Google Play Store inside MonkeyEmu-01, then click 1-Click Auto-Setup again.",
        "ready": "MonkeyEmu-01 is verified. Create or start your nest from Your instances.",
    }
    next_step = str(result.get("next_step") or _next_steps.get(stage) or
                    "Click 1-Click Auto-Setup again to continue from stage '" + stage + "'.")
    message = str(result.get("message") or
                  ("Provisioning and runtime verification completed." if stage == "ready" else next_step))
    success = stage == "ready" and bool(result.get("runtime_verified"))
    if success:
        report("complete", 100, message)
    else:
        # Never dress a needs-action/failed stage up as 100% complete.
        report(stage, min(int(last["progress"] or 0), 99), message)
    return {
        **result,
        "stage": stage,
        "message": message,
        "next_step": next_step,
        "error": None if success else message,
        "success": success,
        "host_setup": host,
        "readiness": readiness,
        "host_heartbeat": agents,
        "android_runtime_agent": android_agent,
    }


def deploy_android_agent(*, instance_id: str, serial: str | None = None,
                         watchdog: bool = True, api_token: str = "") -> dict[str, Any]:
    """Start the host-side ADB runtime agent for one verified Android guest.

    Android-x86, LDPlayer and BlueStacks images do not consistently ship Python or
    an Android Keystore client. The production-safe mode therefore monitors the
    guest over ADB from MonkeyBot Desktop; the heartbeat credential never enters
    the guest filesystem or shell history.
    """
    requested_instance_id = str(instance_id or "").strip()
    if not requested_instance_id:
        raise ValueError("instance_id is required.")
    selected_instance = requested_instance_id
    admin_token = str(api_token or os.environ.get("MONKEY_BOT_API_TOKEN", "")).strip()
    if admin_token:
        from urllib.request import Request, urlopen
        discovery = Request(
            "http://127.0.0.1:8000/api/instances/discover",
            data=b"{}",
            headers={"Authorization": f"Bearer {admin_token}",
                     "Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        try:
            with urlopen(discovery, timeout=45) as response:
                inventory = json.loads(response.read(2*1024*1024).decode("utf-8"))
            mapped = next(
                (row for row in inventory.get("instances", [])
                 if row.get("discovery_key") == f"monkeyemu:{requested_instance_id}"
                 or str(row.get("id") or "") == requested_instance_id),
                None,
            )
            if mapped and mapped.get("id"):
                selected_instance = str(mapped["id"])
        except Exception as exc:
            raise RuntimeError(
                f"Could not resolve the Android guest to its persistent instance record: {type(exc).__name__}."
            ) from exc
    adb = _adb_path()
    if not adb:
        raise FileNotFoundError("ADB was not found on this host.")
    try:
        devices = run_hidden([adb, "devices"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=12, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Could not query connected ADB devices.") from exc
    available = [
        line.split("\t", 1)[0].strip()
        for line in (devices.stdout or "").splitlines()[1:]
        if "\tdevice" in line
    ]
    selected = str(serial or "").strip()
    if selected and selected not in available:
        raise ValueError("The requested ADB serial is not connected and authorized.")
    if not selected:
        selected = next((item for item in available if item.startswith(("127.0.0.1:", "localhost:"))), "")
        if not selected and len(available) == 1:
            selected = available[0]
    if not selected:
        raise ValueError("Connect one Android guest over ADB or choose an explicit connected serial.")
    boot = run_hidden([adb, "-s", selected, "shell", "getprop", "sys.boot_completed"],
                      capture_output=True, text=True, encoding="utf-8", errors="replace",
                      timeout=12, check=False)
    if boot.returncode or (boot.stdout or "").strip() != "1":
        raise RuntimeError("The selected Android guest has not completed boot; runtime monitoring was not started.")
    package = run_hidden([adb, "-s", selected, "shell", "pm", "path", "com.global.antgame"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace",
                         timeout=12, check=False)
    if package.returncode or "package:" not in (package.stdout or ""):
        raise RuntimeError("Ant Legion (com.global.antgame) is not installed on the selected Android guest.")
    try:
        from scripts.instance_heartbeat import secure_store_get, secure_store_set
        token = secure_store_get(f"heartbeat:{selected_instance}")
        if not token:
            if not admin_token:
                raise RuntimeError("The host heartbeat must be auto-registered before Android monitoring can start.")
            from urllib.request import Request, urlopen
            import urllib.parse
            endpoint = "http://127.0.0.1:8000/api/instances/" + urllib.parse.quote(selected_instance, safe="") + "/heartbeat/auto-register"
            request = Request(endpoint, data=b'{"agent":"android-adb","version":"2.0"}',
                              headers={"Authorization": f"Bearer {admin_token}",
                                       "Content-Type": "application/json", "Accept": "application/json"},
                              method="POST")
            with urlopen(request, timeout=10) as response:
                registered = json.loads(response.read(2*1024*1024).decode("utf-8"))
            token = str(registered.get("heartbeat_token") or "")
            selected_instance = str(registered.get("instance_id") or selected_instance)
            if not token:
                raise RuntimeError("MonkeyBot did not return an Android monitor credential.")
            secure_store_set(f"heartbeat:{selected_instance}", token)
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("The host OS credential vault is unavailable; no plaintext Android-agent token was written.") from exc
    try:
        from scripts.instance_heartbeat import Config, install_service
        service = install_service(
            Config("http://127.0.0.1:8000", selected_instance, token),
            service_name="MonkeyBot Android Runtime Heartbeat",
            script_path=Path(__file__).resolve().parents[1] / "scripts" / "android_runtime_heartbeat.py",
            extra_args=["--adb-serial", selected, "--watchdog"] if watchdog else ["--adb-serial", selected],
        )
    except Exception as exc:
        raise RuntimeError(f"Could not register Android runtime agent service: {type(exc).__name__}.") from exc
    return {
        "success": True,
        "deployment_mode": "host-side-adb-monitor-service",
        "instance_id": selected_instance,
        "serial": selected,
        "service": service,
        "watchdog_enabled": bool(watchdog),
        "credential_storage": "os-vault",
        "message": "Android guest monitoring started on the host. ADB reads boot, package version, process, foreground and doze state; the heartbeat token stays in the host credential vault.",
    }


def provision_base(*, source_path: str | None = None, url: str | None = None,
                   sha256: str | None = None, manifest_url: str | None = None) -> dict[str, Any]:
    if sha256 not in (None, "") and (
        not isinstance(sha256, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", sha256)
    ):
        raise ValueError("Expected SHA-256 must contain exactly 64 hexadecimal characters.")
    if bool(source_path) == bool(url):
        raise ValueError("Provide exactly one local disk path or HTTPS disk URL.")
    args: list[str]
    if url:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError("Android disk downloads require a valid HTTPS URL.")
        if Path(parsed.path).suffix.lower() not in _DISK_SUFFIXES:
            raise ValueError("URL must point to a .qcow2, .img, .raw or .vmdk disk. ISO is installer media, not a bootable disk.")
        args = ["--url", url]
        if sha256:
            args.extend(["--sha256", sha256])
        if manifest_url:
            manifest = urlparse(manifest_url)
            if manifest.scheme != "https" or not manifest.hostname:
                raise ValueError("Android disk checksum manifests must use HTTPS.")
            args.extend(["--manifest-url", manifest_url])
        result = run_cli("fetch-base-image", *args, timeout=1800)
    else:
        path = Path(str(source_path)).expanduser().resolve(strict=True)
        if not path.is_file():
            raise ValueError("Local Android image must be a regular file.")
        if path.suffix.lower() == ".iso":
            raise ValueError("ISO is installer media and requires an initial Android installation onto a virtual disk.")
        if path.suffix.lower() not in _DISK_SUFFIXES:
            raise ValueError("Supported local disk files: .qcow2, .img, .raw and .vmdk.")
        args = ["--import", str(path)]
        if sha256:
            args.extend(["--sha256", sha256])
        result = run_cli("fetch-base-image", *args, timeout=1800)
    return {"success": True, "result": result, "readiness": probe_monkey_emulator()}


async def stage_upload(request, allowed_suffixes: set[str], max_bytes: int) -> tuple[Path, str, str]:
    filename = request.query_params.get("filename") or request.headers.get("x-file-name") or "upload.bin"
    filename = Path(str(filename).replace("\\", "/")).name
    suffix = Path(filename).suffix.lower()
    if suffix not in allowed_suffixes:
        raise ValueError("Unsupported upload type. Expected: " + ", ".join(sorted(allowed_suffixes)))
    _UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    fd, raw_path = tempfile.mkstemp(prefix="upload-", suffix=suffix, dir=str(_UPLOAD_ROOT))
    path = Path(raw_path)
    digest = hashlib.sha256()
    total = 0
    try:
        with os.fdopen(fd, "wb") as stream:
            async for chunk in request.stream():
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"Upload exceeds the {max_bytes // (1024**3)} GiB limit.")
                digest.update(chunk)
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        if total < 1024:
            raise ValueError("Uploaded file is empty or too small to be a valid disk/APK.")
        actual = digest.hexdigest()
        expected = request.headers.get("x-content-sha256", "").strip().lower()
        if expected and (not re.fullmatch(r"[a-f0-9]{64}", expected) or expected != actual):
            raise ValueError("Uploaded file SHA-256 does not match X-Content-SHA256.")
        return path, actual, filename
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def ensure_default_instance() -> dict[str, Any]:
    snapshot = run_cli("status", timeout=45)
    instances = snapshot.get("instances") or []
    item = next((entry for entry in instances if entry.get("name") == "MonkeyEmu-01"), None)
    if item is None:
        item = run_cli("create", "MonkeyEmu-01", "--vnc-port", "5901", "--display", "auto", timeout=180)
    return item


def install_apk(apk_path: str, instance_id: str | None = None) -> dict[str, Any]:
    item = ensure_default_instance()
    selected = str(instance_id or item.get("id") or "").strip()
    if not selected:
        raise RuntimeError("Could not create or locate MonkeyEmu-01.")
    status = run_cli("status", timeout=45)
    rows = status.get("instances") or []
    current = next((entry for entry in rows if str(entry.get("id")) == selected), None)
    if not current:
        raise RuntimeError("The selected Monkey Emulator instance does not exist.")
    if current.get("running") and not current.get("boot_verified"):
        raise RuntimeError("The Android guest process is running but Android boot is not verified. Restart or verify the guest before installing the APK.")
    if not current.get("running"):
        run_cli("start", selected, "--boot-timeout", "240", "--no-launch", timeout=390)
    result = run_cli("install-apk", selected, str(Path(apk_path).resolve(strict=True)), timeout=300)
    return {"success": True, "instance_id": selected, "result": result, "readiness": probe_monkey_emulator()}


def launch(name: str = "MonkeyEmu-01", adb_port: int = 16555, vnc_port: int = 5901, display: str = "auto", boot_timeout: int = 300) -> dict[str, Any]:
    if not re.fullmatch(r"[A-Za-z0-9 _.-]{1,48}", str(name or "")):
        raise ValueError("Instance name must be 1–48 safe characters.")
    if not 1024 <= int(adb_port) <= 65535 or not 5900 <= int(vnc_port) <= 65535:
        raise ValueError("ADB port must be 1024–65535 and VNC port 5900–65535.")
    # Managed guests never squat on the LDPlayer ADB range (5555-5643);
    # the runtime allocates the first free managed port at/above 16555.
    adb_port = max(16555, int(adb_port))
    if display not in {"auto", "gtk", "sdl", "vnc", "none"}:
        raise ValueError("Unsupported QEMU display mode.")
    result = run_cli("launch", "--name", name, "--adb-port", str(adb_port), "--vnc-port", str(vnc_port), "--display", display, "--boot-timeout", str(max(30, min(int(boot_timeout), 900))), timeout=max(240, int(boot_timeout) + 180))
    return {"success": True, "result": result, "readiness": probe_monkey_emulator()}
