"""Headless framebuffer, local QMP and internal QCOW2 checkpoint helpers.

QMP is restricted to IPv4 loopback or a managed private link-local veth. Screenshot and checkpoint names are
generated/validated inside the managed runtime tree; callers cannot request an
arbitrary host path or execute arbitrary HMP commands.
"""
from __future__ import annotations

import json
import os
import re
import socket
import ipaddress
import time
from pathlib import Path
from typing import Any

from engine import ant_legion_runtime as runtime


_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$")
_INSTANCE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_MAX_FRAME_BYTES = 24 * 1024 * 1024


class QMPError(RuntimeError):
    """QEMU's loopback QMP monitor rejected or timed out a command."""


def _instance(instance_id: str) -> dict[str, Any]:
    if not _INSTANCE_RE.fullmatch(str(instance_id or "")):
        raise ValueError("Invalid managed instance ID.")
    item = runtime._find(instance_id)
    if not item.get("running"):
        raise RuntimeError("The managed QEMU guest is not running.")
    port = item.get("qmp_port")
    if type(port) is not int or not 1024 <= port <= 65535:
        raise RuntimeError("This guest was not launched with a managed QMP monitor; stop and start it once to enable Ghost Framebuffer controls.")
    return item


class QMPClient:
    """Minimal QMP client supporting JSON commands and filtering asynchronous events."""

    def __init__(self, host: str, port: int, *, timeout: float = 4.0):
        try:
            address = socket.gethostbyname(host)
        except OSError as exc:
            raise QMPError("QMP host must resolve to a private managed control address.") from exc
        try:
            parsed_address = ipaddress.IPv4Address(address)
        except ValueError as exc:
            raise ValueError("QMP must use an IPv4 managed control address.") from exc
        if not (parsed_address.is_loopback or parsed_address.is_link_local) or type(port) is not int or not 1024 <= port <= 65535:
            raise ValueError("QMP must use loopback or the private link-local veth address and a valid port.")
        self.host = address
        self.port = port
        self.timeout = max(0.5, min(float(timeout), 10.0))
        self.sock: socket.socket | None = None
        self.reader = None

    def __enter__(self):
        try:
            self.sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            self.sock.settimeout(self.timeout)
            self.reader = self.sock.makefile("r", encoding="utf-8", newline="\n")
            greeting = json.loads(self.reader.readline())
            if "QMP" not in greeting:
                raise QMPError("QEMU returned an invalid QMP greeting.")
            self.execute("qmp_capabilities")
            return self
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.close()
            raise QMPError("Could not establish the managed QMP connection: " + str(exc)[:220]) from exc

    def close(self):
        if self.reader is not None:
            try:
                self.reader.close()
            except OSError:
                pass
            self.reader = None
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def __exit__(self, *_exc):
        self.close()

    def execute(self, command: str, arguments: dict[str, Any] | None = None) -> Any:
        if command not in {
            "qmp_capabilities", "query-status", "human-monitor-command",
            "stop", "cont", "screendump", "query-block",
        }:
            raise ValueError("QMP command is not in the Ghost Runtime allowlist.")
        if command == "human-monitor-command":
            if not isinstance(arguments, dict) or set(arguments) != {"command-line"}:
                raise ValueError("QMP human-monitor command arguments are not allowed.")
            hmp = str(arguments.get("command-line") or "").strip()
            allowed_hmp = (
                re.fullmatch(r'info snapshots', hmp) is not None
                or re.fullmatch(r'savevm [A-Za-z0-9][A-Za-z0-9_-]{0,31}', hmp) is not None
                or re.fullmatch(r'loadvm [A-Za-z0-9][A-Za-z0-9_-]{0,31}', hmp) is not None
                or re.fullmatch(r'screendump "[A-Za-z0-9_ ./:-]{1,512}"', hmp) is not None
            )
            if not allowed_hmp:
                raise ValueError("QMP human-monitor command is not in the Ghost Runtime allowlist.")
        if self.sock is None or self.reader is None:
            raise QMPError("QMP client is not connected.")
        payload: dict[str, Any] = {"execute": command}
        if arguments:
            payload["arguments"] = arguments
        try:
            self.sock.sendall((json.dumps(payload, separators=(",", ":")) + "\r\n").encode("utf-8"))
            while True:
                line = self.reader.readline()
                if not line:
                    raise QMPError("QMP connection closed before a command response.")
                response = json.loads(line)
                if "event" in response:
                    continue
                if "error" in response:
                    raise QMPError(str(response["error"])[:350])
                if "return" in response:
                    return response["return"]
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise QMPError("QMP command failed: " + str(exc)[:220]) from exc


def _monitor(instance: dict[str, Any]) -> QMPClient:
    return QMPClient(str(instance.get("qmp_host") or "127.0.0.1"), int(instance["qmp_port"]))


def query_status(instance_id: str) -> dict[str, Any]:
    item = _instance(instance_id)
    with _monitor(item) as qmp:
        result = qmp.execute("query-status")
    if not isinstance(result, dict):
        raise QMPError("QMP returned malformed guest status.")
    return {"instance_id": instance_id, **result}


def set_guest_paused(instance_id: str, paused: bool) -> dict[str, Any]:
    """Pause or resume one managed guest without terminating its QEMU process."""
    item = _instance(instance_id)
    with _monitor(item) as qmp:
        status = qmp.execute("query-status")
        running = bool(status.get("running")) if isinstance(status, dict) else False
        if paused and running:
            qmp.execute("stop")
        elif not paused and not running:
            qmp.execute("cont")
        refreshed = qmp.execute("query-status")
    item["suspended_by_governor"] = bool(paused)
    item["governor_updated_at"] = int(time.time())
    runtime._write_record(item)
    return {"instance_id": instance_id, "paused": bool(paused),
            "status": refreshed if isinstance(refreshed, dict) else {}}


def _human(instance: dict[str, Any], command_line: str) -> str:
    with _monitor(instance) as qmp:
        result = qmp.execute("human-monitor-command", {"command-line": command_line})
    text = str(result or "").strip()
    if re.search(r"(?i)\b(error|failed|could not|cannot)\b", text):
        raise QMPError(text[:350])
    return text


def _capture_dir(instance: dict[str, Any]) -> Path:
    root = runtime.runtime_root().resolve()
    target = (root / "captures" / _INSTANCE_RE.sub("_", str(instance["id"]))).resolve()
    captures_root = (root / "captures").resolve()
    if target.parent != captures_root or captures_root != root / "captures":
        raise ValueError("Capture path escaped the managed runtime root.")
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(target, 0o700)
    except OSError:
        pass
    return target


def capture_frame(instance_id: str, *, output_format: str = "webp", max_width: int = 640) -> dict[str, Any]:
    """Capture a single frame from a headless or visible managed QEMU guest."""
    if output_format not in {"webp", "jpeg", "ppm"}:
        raise ValueError("Frame format must be webp, jpeg or ppm.")
    if type(max_width) is not int or not 160 <= max_width <= 1280:
        raise ValueError("Frame maximum width must be between 160 and 1280.")
    item = _instance(instance_id)
    target_dir = _capture_dir(item)
    stamp = int(time.time() * 1000)
    ppm = target_dir / f"frame-{stamp}.ppm"
    hmp_path = str(ppm).replace("\\", "/")
    _human(item, "screendump \"" + hmp_path.replace('"', "") + "\"")
    if not ppm.is_file() or ppm.is_symlink():
        raise QMPError("QEMU did not create the requested framebuffer capture.")
    if ppm.stat().st_size <= 0 or ppm.stat().st_size > _MAX_FRAME_BYTES:
        ppm.unlink(missing_ok=True)
        raise QMPError("The QEMU framebuffer capture is empty or exceeds the size limit.")
    if output_format == "ppm":
        return {"instance_id": instance_id, "path": str(ppm), "mime": "image/x-portable-pixmap",
                "size_bytes": ppm.stat().st_size}

    try:
        from PIL import Image
    except ImportError as exc:
        ppm.unlink(missing_ok=True)
        raise RuntimeError("Pillow is required for compressed Ghost Framebuffer output; request output_format='ppm' for raw capture.") from exc
    output = target_dir / f"frame-{stamp}.{output_format}"
    try:
        with Image.open(ppm) as image:
            image.thumbnail((max_width, max_width * 2), Image.Resampling.LANCZOS)
            if output_format == "webp":
                image.save(output, format="WEBP", quality=65, method=4)
                mime = "image/webp"
            else:
                image.convert("RGB").save(output, format="JPEG", quality=65, optimize=True)
                mime = "image/jpeg"
        if not output.is_file() or output.stat().st_size > 1024 * 1024:
            raise RuntimeError("Compressed framebuffer output exceeds the 1 MiB limit.")
    finally:
        ppm.unlink(missing_ok=True)
    return {"instance_id": instance_id, "path": str(output), "mime": mime,
            "size_bytes": output.stat().st_size, "width_limit": max_width}


def _safe_checkpoint(label: str) -> str:
    value = str(label or "").strip()
    if not _LABEL_RE.fullmatch(value):
        raise ValueError("Checkpoint names must be 1–32 safe letters, digits, underscore or hyphen.")
    return value


def save_checkpoint(instance_id: str, label: str) -> dict[str, Any]:
    """Use QEMU internal QCOW2 savevm while the guest is running."""
    item = _instance(instance_id)
    name = _safe_checkpoint(label)
    result = _human(item, "savevm " + name)
    return {"instance_id": instance_id, "checkpoint": name, "saved": True, "message": result[:160]}


def load_checkpoint(instance_id: str, label: str) -> dict[str, Any]:
    """Restore one previously created internal QCOW2 checkpoint."""
    item = _instance(instance_id)
    name = _safe_checkpoint(label)
    result = _human(item, "loadvm " + name)
    item.update(boot_verified=False, game_foreground_verified=False, runtime_verified=False)
    runtime._write_record(item)
    return {"instance_id": instance_id, "checkpoint": name, "loaded": True,
            "message": result[:160], "note": "Re-run Android/ADB and Ant Legion foreground verification after restoring guest state."}


def list_internal_checkpoints(instance_id: str) -> dict[str, Any]:
    item = _instance(instance_id)
    result = _human(item, "info snapshots")
    return {"instance_id": instance_id, "snapshots": result[:4000]}


def capture_to_bytes(instance_id: str, *, output_format: str = "jpeg", max_width: int = 480) -> dict[str, Any]:
    """Capture and return a bounded compressed frame for a private relay supplier."""
    result = capture_frame(instance_id, output_format=output_format, max_width=max_width)
    path = Path(result["path"])
    data = path.read_bytes()
    if len(data) > 96 * 1024:
        path.unlink(missing_ok=True)
        raise RuntimeError("Compressed thumbnail exceeds the remote relay 96 KiB limit.")
    return {**result, "data": data}


__all__ = [
    "QMPClient", "QMPError", "capture_frame", "capture_to_bytes",
    "query_status", "set_guest_paused", "save_checkpoint",
    "load_checkpoint", "list_internal_checkpoints",
]
