"""Per-nest WireGuard profiles and Linux network-namespace isolation.

Configuration import/export is portable. Live namespace binding is Linux-only
and requires root, iproute2, WireGuard tools, iptables/ip6tables and host IP
forwarding already enabled. The backend is fail-closed: namespace OUTPUT
policies permit traffic only through wg0 plus the single WireGuard endpoint
packet needed to establish/re-establish the tunnel.
"""
from __future__ import annotations

import base64
import csv
import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request


class VPNError(RuntimeError):
    """A VPN profile or namespace operation could not be completed safely."""


_KEY_RE = re.compile(r"^[A-Za-z0-9+/]{43}=$")
_HOST_RE = re.compile(r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)*[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_NEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
_ALLOWED_KEYS = {
    "Interface": {"PrivateKey", "Address", "DNS"},
    "Peer": {"PublicKey", "PresharedKey", "Endpoint", "AllowedIPs", "PersistentKeepalive"},
}


def _key(value: str, field: str) -> str:
    raw = str(value or "").strip()
    if not _KEY_RE.fullmatch(raw):
        raise ValueError(field + " must be a base64-encoded 32-byte WireGuard key.")
    try:
        decoded = base64.b64decode(raw, validate=True)
    except (ValueError, base64.binascii.Error) as exc:
        raise ValueError(field + " is not valid base64.") from exc
    if len(decoded) != 32:
        raise ValueError(field + " must decode to exactly 32 bytes.")
    return raw


@dataclass(frozen=True)
class VPNProfile:
    private_key: str
    addresses: tuple[str, ...]
    dns: tuple[str, ...]
    peer_public_key: str
    endpoint_host: str
    endpoint_port: int
    allowed_ips: tuple[str, ...]
    persistent_keepalive: int = 25
    preshared_key: str | None = None

    @property
    def endpoint_is_ip(self) -> bool:
        try:
            ipaddress.ip_address(self.endpoint_host)
            return True
        except ValueError:
            return False


def _endpoint(value: str) -> tuple[str, int]:
    raw = str(value or "").strip()
    host = ""
    port_text = ""
    if raw.startswith("["):
        closing = raw.find("]")
        if closing < 0 or raw[closing + 1:closing + 2] != ":":
            raise ValueError("IPv6 endpoints must use [address]:port syntax.")
        host, port_text = raw[1:closing], raw[closing + 2:]
    else:
        if raw.count(":") != 1:
            raise ValueError("Endpoint must be hostname:port or [IPv6]:port.")
        host, port_text = raw.rsplit(":", 1)
    try:
        address = ipaddress.ip_address(host)
        host = str(address)
    except ValueError:
        if not _HOST_RE.fullmatch(host):
            raise ValueError("Endpoint host must be a valid IP address or DNS hostname.")
        host = host.lower()
    if not port_text.isdigit() or not 1 <= int(port_text) <= 65535:
        raise ValueError("WireGuard endpoint port must be between 1 and 65535.")
    return host, int(port_text)


def parse_wireguard_config(text: str) -> VPNProfile:
    """Parse a deliberately small, safe WireGuard config subset.

    Arbitrary hooks, scripts, routing tables and interface commands are
    rejected. Network policy is owned by this module, not imported config.
    """
    sections: dict[str, dict[str, str]] = {}
    current: str | None = None
    for line_number, original in enumerate(str(text or "").splitlines(), 1):
        line = original.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1].strip()
            if name not in _ALLOWED_KEYS or name in sections:
                raise ValueError("Unsupported or duplicate WireGuard section at line " + str(line_number) + ".")
            sections[name] = {}
            current = name
            continue
        if current is None or "=" not in line:
            raise ValueError("Malformed WireGuard directive at line " + str(line_number) + ".")
        key, value = (part.strip() for part in line.split("=", 1))
        if key not in _ALLOWED_KEYS[current]:
            raise ValueError("Unsupported WireGuard directive '" + key + "'. Hooks and imported routing rules are forbidden.")
        if key in sections[current]:
            raise ValueError("Duplicate WireGuard directive '" + key + "'.")
        sections[current][key] = value

    if set(sections) != {"Interface", "Peer"}:
        raise ValueError("A profile must contain exactly one Interface and one Peer section.")
    interface, peer = sections["Interface"], sections["Peer"]
    private_key = _key(interface.get("PrivateKey", ""), "PrivateKey")
    peer_public_key = _key(peer.get("PublicKey", ""), "PublicKey")
    preshared = _key(peer["PresharedKey"], "PresharedKey") if peer.get("PresharedKey") else None

    addresses = tuple(item.strip() for item in interface.get("Address", "").split(",") if item.strip())
    if not addresses:
        raise ValueError("Interface Address is required.")
    for item in addresses:
        ipaddress.ip_interface(item)

    dns = tuple(item.strip() for item in interface.get("DNS", "").split(",") if item.strip())
    if not dns:
        raise ValueError("At least one tunnel DNS IP is required to prevent resolver fallback.")
    for item in dns:
        ipaddress.ip_address(item)

    endpoint_host, endpoint_port = _endpoint(peer.get("Endpoint", ""))
    allowed_ips = tuple(item.strip() for item in peer.get("AllowedIPs", "").split(",") if item.strip())
    if not allowed_ips:
        raise ValueError("Peer AllowedIPs is required.")
    for item in allowed_ips:
        ipaddress.ip_network(item, strict=False)
    if not any(item in {"0.0.0.0/0", "::/0"} for item in allowed_ips):
        raise ValueError("A full-tunnel default route (0.0.0.0/0 and/or ::/0) is required.")

    keepalive_text = peer.get("PersistentKeepalive", "25")
    if not keepalive_text.isdigit() or not 0 <= int(keepalive_text) <= 65535:
        raise ValueError("PersistentKeepalive must be an integer from 0 to 65535.")
    return VPNProfile(
        private_key=private_key,
        addresses=addresses,
        dns=dns,
        peer_public_key=peer_public_key,
        endpoint_host=endpoint_host,
        endpoint_port=endpoint_port,
        allowed_ips=allowed_ips,
        persistent_keepalive=int(keepalive_text),
        preshared_key=preshared,
    )


def render_wireguard_config(
    *, private_key: str, addresses: list[str] | tuple[str, ...],
    dns: list[str] | tuple[str, ...], peer_public_key: str, endpoint: str,
    allowed_ips: list[str] | tuple[str, ...] = ("0.0.0.0/0", "::/0"),
    persistent_keepalive: int = 25, preshared_key: str | None = None,
) -> str:
    """Generate a validated .conf from operator-provided keys and peer details."""
    lines = [
        "[Interface]",
        "PrivateKey = " + _key(private_key, "PrivateKey"),
        "Address = " + ", ".join(addresses),
        "DNS = " + ", ".join(dns),
        "",
        "[Peer]",
        "PublicKey = " + _key(peer_public_key, "PublicKey"),
    ]
    if preshared_key:
        lines.append("PresharedKey = " + _key(preshared_key, "PresharedKey"))
    host, port = _endpoint(endpoint)
    endpoint_text = "[" + host + "]:" + str(port) if ":" in host else host + ":" + str(port)
    lines.extend([
        "Endpoint = " + endpoint_text,
        "AllowedIPs = " + ", ".join(allowed_ips),
        "PersistentKeepalive = " + str(persistent_keepalive),
        "",
    ])
    rendered = "\n".join(lines)
    parse_wireguard_config(rendered)
    return rendered


def _safe_nest_id(nest_id: str) -> str:
    value = str(nest_id or "").strip()
    if not _NEST_RE.fullmatch(value):
        raise ValueError("Nest ID must contain only letters, numbers, underscore or hyphen.")
    return value


def _apply_windows_private_acl(path: Path, *, directory: bool = False) -> None:
    """Restrict a Windows file/directory to the current user and LocalSystem."""
    flags = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)} if os.name == "nt" else {}
    identity = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=10, check=False, **flags,
    )
    if identity.returncode != 0:
        raise PermissionError("Could not identify the current Windows account for private WireGuard storage.")
    try:
        rows = list(csv.reader(identity.stdout.splitlines()))
        sid = rows[0][-1].strip() if rows and rows[0] else ""
    except (csv.Error, IndexError):
        sid = ""
    if not re.fullmatch(r"S-\d-\d+(?:-\d+)+", sid):
        raise PermissionError("Windows did not return a valid account SID; refusing insecure WireGuard storage.")
    inherited = "(OI)(CI)" if directory else ""
    grants = [
        "*" + sid + ":" + inherited + "F",
        "*S-1-5-18:" + inherited + "F",
    ]
    executable = shutil.which("icacls") or "icacls"
    secured = subprocess.run(
        [executable, str(path), "/inheritance:r", "/grant:r", *grants],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=15, check=False, **flags,
    )
    if secured.returncode != 0:
        detail = (secured.stderr or secured.stdout or "icacls failed").strip()
        raise PermissionError("Could not restrict Windows WireGuard storage ACL: " + detail[-400:])


def _atomic_private_write(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name == "nt":
        _apply_windows_private_acl(path.parent, directory=True)
    else:
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
    temporary = Path(str(path) + ".tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name == "nt":
            _apply_windows_private_acl(temporary)
        else:
            os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class LinuxNamespaceWireGuard:
    """One isolated Linux network namespace and kill-switch per nest.

    The host must have IP forwarding enabled and an IPv4 uplink. The namespace
    routes the peer endpoint over its dedicated veth, but routes all other
    egress through wg0. iptables/ip6tables default-drop policies remain in
    force if the tunnel disappears.
    """

    def __init__(
        self, *, state_root: str | Path = "data/universe-vpn",
        netns_root: str | Path = "/etc/netns",
        runner: Callable[..., Any] = subprocess.run,
        system: str | None = None,
        is_root: Callable[[], bool] | None = None,
    ):
        self.state_root = Path(state_root)
        self.netns_root = Path(netns_root)
        self.runner = runner
        self.system = system or platform.system()
        self.is_root = is_root or (lambda: hasattr(os, "geteuid") and os.geteuid() == 0)
        self._monitor_thread: threading.Thread | None = None
        self._monitor_stop = threading.Event()

    def _run(self, args: list[str], *, check: bool = True, timeout: float = 15.0):
        result = self.runner(args, capture_output=True, text=True, timeout=timeout, check=False)
        if check and getattr(result, "returncode", 1) != 0:
            detail = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "command failed").strip()
            raise VPNError("Command failed (" + " ".join(args[:4]) + "): " + detail[:400])
        return result

    def _require_linux_root(self) -> None:
        if self.system != "Linux":
            raise VPNError("Live per-nest network namespaces are currently supported on Linux only; .conf import/export remains portable.")
        if not self.is_root():
            raise VPNError("WireGuard namespace setup requires root/CAP_NET_ADMIN; no privilege escalation is attempted.")
        for binary in ("ip", "wg", "iptables", "ip6tables", "sysctl"):
            if not shutil.which(binary):
                raise VPNError("Required networking tool is missing: " + binary)
        forwarding = self._run(["sysctl", "-n", "net.ipv4.ip_forward"]).stdout.strip()
        if forwarding != "1":
            raise VPNError("Host IPv4 forwarding is disabled. Enable it through the host administrator before connecting a nest.")

    def _names(self, nest_id: str) -> tuple[str, str, str]:
        import hashlib
        digest = hashlib.sha1(nest_id.encode("utf-8")).hexdigest()[:7]
        return "mb-" + digest, "mbh" + digest, "mbn" + digest

    def _state_path(self, nest_id: str) -> Path:
        return self.state_root / (_safe_nest_id(nest_id) + ".json")

    def import_config(self, nest_id: str, config_text: str) -> dict[str, Any]:
        safe = _safe_nest_id(nest_id)
        profile = parse_wireguard_config(config_text)
        path = self.state_root / "profiles" / (safe + ".conf")
        _atomic_private_write(path, render_wireguard_config(
            private_key=profile.private_key, addresses=profile.addresses, dns=profile.dns,
            peer_public_key=profile.peer_public_key,
            endpoint=("[" + profile.endpoint_host + "]:" + str(profile.endpoint_port)
                      if ":" in profile.endpoint_host else profile.endpoint_host + ":" + str(profile.endpoint_port)),
            allowed_ips=profile.allowed_ips, persistent_keepalive=profile.persistent_keepalive,
            preshared_key=profile.preshared_key,
        ))
        return {
            "nest_id": safe, "stored": True, "path": str(path),
            "file_mode": "user+SYSTEM ACL" if os.name == "nt" else "0600",
        }

    def generate_keypair(self) -> dict[str, str]:
        """Generate a new WireGuard keypair without exposing it in command arguments."""
        if not shutil.which("wg"):
            raise VPNError("WireGuard tools are required to generate a private/public keypair.")
        private = self.runner(
            ["wg", "genkey"], capture_output=True, text=True, timeout=10, check=False
        )
        if getattr(private, "returncode", 1) != 0:
            raise VPNError("wg genkey failed.")
        private_key = str(getattr(private, "stdout", "") or "").strip()
        _key(private_key, "PrivateKey")
        public = self.runner(
            ["wg", "pubkey"], input=private_key + "\\n",
            capture_output=True, text=True, timeout=10, check=False
        )
        if getattr(public, "returncode", 1) != 0:
            raise VPNError("wg pubkey failed.")
        public_key = _key(str(getattr(public, "stdout", "") or "").strip(), "PublicKey")
        return {"private_key": private_key, "public_key": public_key}

    def export_config(self, nest_id: str) -> str:
        path = self.state_root / "profiles" / (_safe_nest_id(nest_id) + ".conf")
        profile = parse_wireguard_config(path.read_text(encoding="utf-8"))
        return render_wireguard_config(
            private_key=profile.private_key, addresses=profile.addresses, dns=profile.dns,
            peer_public_key=profile.peer_public_key,
            endpoint=("[" + profile.endpoint_host + "]:" + str(profile.endpoint_port)
                      if ":" in profile.endpoint_host else profile.endpoint_host + ":" + str(profile.endpoint_port)),
            allowed_ips=profile.allowed_ips, persistent_keepalive=profile.persistent_keepalive,
            preshared_key=profile.preshared_key,
        )

    def _resolve_endpoint(self, profile: VPNProfile) -> str:
        try:
            return str(ipaddress.IPv4Address(profile.endpoint_host))
        except ValueError:
            try:
                ipaddress.IPv6Address(profile.endpoint_host)
            except ValueError:
                pass
            else:
                raise VPNError("The current namespace backend requires an IPv4 WireGuard endpoint; IPv6 endpoint routing is not yet supported.")
            try:
                return socket.gethostbyname(profile.endpoint_host)
            except OSError as exc:
                raise VPNError("WireGuard endpoint DNS resolution failed before tunnel setup.") from exc

    @staticmethod
    def _subnet(nest_id: str) -> tuple[str, str, str]:
        import hashlib
        slot = int(hashlib.sha1(nest_id.encode("utf-8")).hexdigest()[:4], 16) % 16384
        third = slot // 64
        fourth = (slot % 64) * 4
        network = ipaddress.IPv4Network(f"169.254.{third}.{fourth}/30")
        return str(network), str(network.network_address + 1), str(network.network_address + 2)

    def _iptables_host(self, action: str, interface: str, uplink: str, network: str) -> None:
        commands = [
            ["iptables", action, "FORWARD", "-i", interface, "-o", uplink, "-s", network, "-j", "ACCEPT"],
            ["iptables", action, "FORWARD", "-i", uplink, "-o", interface, "-d", network,
             "-m", "conntrack", "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"],
            ["iptables", "-t", "nat", action, "POSTROUTING", "-s", network, "-o", uplink, "-j", "MASQUERADE"],
        ]
        for args in commands:
            if action == "-D":
                # Cleanup is best-effort per rule; one missing rule must not
                # prevent removal of the remaining host firewall entries.
                self._run(args, check=False)
                continue
            if action == "-I":
                if len(args) > 3 and args[1] == "-t":
                    check = [args[0], "-t", args[2], "-C", *args[4:]]
                else:
                    check = [args[0], "-C", *args[2:]]
                exists = self._run(check, check=False).returncode == 0
                if exists:
                    continue
            self._run(args)

    def _endpoint_route(self, namespace: str, endpoint_ip: str, host_ip: str, ns_veth: str) -> str:
        result = self._run(["ip", "route", "get", endpoint_ip]).stdout
        match = re.search(r"(?:^|\s)dev\s+([A-Za-z0-9_.:-]+)", result)
        if not match:
            raise VPNError("Could not identify the host uplink for the WireGuard endpoint.")
        uplink = match.group(1)
        self._run(["ip", "netns", "exec", namespace, "ip", "route", "replace",
                   endpoint_ip + "/32", "via", host_ip, "dev", ns_veth])
        return uplink

    def _inside_firewall(self, namespace: str, ns_veth: str, endpoint_ip: str, endpoint_port: int) -> None:
        iptables = ["ip", "netns", "exec", namespace, "iptables"]
        ip6tables = ["ip", "netns", "exec", namespace, "ip6tables"]
        for binary in (iptables, ip6tables):
            self._run(binary + ["-F", "OUTPUT"])
            self._run(binary + ["-P", "OUTPUT", "DROP"])
            self._run(binary + ["-A", "OUTPUT", "-o", "lo", "-j", "ACCEPT"])
            self._run(binary + ["-A", "OUTPUT", "-o", "wg0", "-j", "ACCEPT"])
        self._run(iptables + ["-A", "OUTPUT", "-o", ns_veth, "-p", "udp",
                              "-d", endpoint_ip, "--dport", str(endpoint_port), "-j", "ACCEPT"])
        self._run(iptables + ["-F", "INPUT"])
        self._run(iptables + ["-P", "INPUT", "DROP"])
        self._run(iptables + ["-A", "INPUT", "-i", "lo", "-j", "ACCEPT"])
        self._run(iptables + ["-A", "INPUT", "-i", "wg0", "-j", "ACCEPT"])
        self._run(iptables + ["-A", "INPUT", "-i", ns_veth, "-m", "conntrack",
                              "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"])
        self._run(ip6tables + ["-F", "INPUT"])
        self._run(ip6tables + ["-P", "INPUT", "DROP"])
        self._run(ip6tables + ["-A", "INPUT", "-i", "lo", "-j", "ACCEPT"])
        self._run(ip6tables + ["-A", "INPUT", "-i", "wg0", "-j", "ACCEPT"])
        self._run(ip6tables + ["-A", "INPUT", "-i", ns_veth, "-m", "conntrack",
                               "--ctstate", "RELATED,ESTABLISHED", "-j", "ACCEPT"])

    def connect(self, nest_id: str) -> dict[str, Any]:
        safe = _safe_nest_id(nest_id)
        self._require_linux_root()
        config = self.state_root / "profiles" / (safe + ".conf")
        profile = parse_wireguard_config(config.read_text(encoding="utf-8"))
        namespace, host_veth, ns_veth = self._names(safe)
        network, host_ip, ns_ip = self._subnet(safe)
        endpoint_ip = self._resolve_endpoint(profile)
        state_path = self._state_path(safe)
        if state_path.exists():
            raise VPNError("A VPN namespace record already exists; inspect status or disconnect it before reconnecting.")

        uplink: str | None = None
        self._run(["ip", "netns", "add", namespace])
        try:
            self._run(["ip", "netns", "exec", namespace, "ip", "link", "set", "lo", "up"])
            self._run(["ip", "link", "add", host_veth, "type", "veth", "peer", "name", ns_veth])
            self._run(["ip", "link", "set", ns_veth, "netns", namespace])
            self._run(["ip", "addr", "add", host_ip + "/30", "dev", host_veth])
            self._run(["ip", "link", "set", host_veth, "up"])
            self._run(["ip", "netns", "exec", namespace, "ip", "addr", "add", ns_ip + "/30", "dev", ns_veth])
            self._run(["ip", "netns", "exec", namespace, "ip", "link", "set", ns_veth, "up"])
            uplink = self._endpoint_route(namespace, endpoint_ip, host_ip, ns_veth)
            self._iptables_host("-I", host_veth, uplink, network)

            self._run(["ip", "link", "add", "wg0", "type", "wireguard"])
            self._run(["ip", "link", "set", "wg0", "netns", namespace])
            private_path = self.state_root / "keys" / (safe + ".key")
            _atomic_private_write(private_path, profile.private_key + "\n")
            try:
                self._run(["ip", "netns", "exec", namespace, "wg", "set", "wg0",
                           "private-key", str(private_path)])
                peer_args = ["ip", "netns", "exec", namespace, "wg", "set", "wg0",
                             "peer", profile.peer_public_key]
                if profile.preshared_key:
                    psk_path = self.state_root / "keys" / (safe + ".psk")
                    _atomic_private_write(psk_path, profile.preshared_key + "\n")
                    peer_args.extend(["preshared-key", str(psk_path)])
                peer_args.extend([
                    "endpoint", endpoint_ip + ":" + str(profile.endpoint_port),
                    "allowed-ips", ",".join(profile.allowed_ips),
                ])
                if profile.persistent_keepalive:
                    peer_args.extend(["persistent-keepalive", str(profile.persistent_keepalive)])
                self._run(peer_args)
            finally:
                private_path.unlink(missing_ok=True)
                (self.state_root / "keys" / (safe + ".psk")).unlink(missing_ok=True)

            for address in profile.addresses:
                self._run(["ip", "netns", "exec", namespace, "ip", "addr", "add", address, "dev", "wg0"])
            self._run(["ip", "netns", "exec", namespace, "ip", "link", "set", "wg0", "mtu", "1380", "up"])
            if any(ipaddress.ip_network(item, strict=False).version == 4 and item == "0.0.0.0/0" for item in profile.allowed_ips):
                self._run(["ip", "netns", "exec", namespace, "ip", "route", "replace", "default", "dev", "wg0"])
            if any(item == "::/0" for item in profile.allowed_ips):
                self._run(["ip", "netns", "exec", namespace, "ip", "-6", "route", "replace", "default", "dev", "wg0"])
            self._inside_firewall(namespace, ns_veth, endpoint_ip, profile.endpoint_port)

            resolver = self.netns_root / namespace / "resolv.conf"
            resolver.parent.mkdir(parents=True, exist_ok=True)
            _atomic_private_write(resolver, "".join("nameserver " + item + "\n" for item in profile.dns))
            state = {
                "schema": 1, "nest_id": safe, "namespace": namespace,
                "host_veth": host_veth, "ns_veth": ns_veth, "network": network,
                "host_ip": host_ip, "ns_ip": ns_ip, "uplink": uplink,
                "endpoint_ip": endpoint_ip, "endpoint_port": profile.endpoint_port,
                "connected_at": int(time.time()), "kill_switch": True,
                "dns": list(profile.dns),
            }
            _atomic_private_write(state_path, json.dumps(state, indent=2) + "\n")
            return {"connected": True, **state}
        except BaseException:
            self._run(["ip", "netns", "del", namespace], check=False)
            if uplink:
                try:
                    self._iptables_host("-D", host_veth, uplink, network)
                except Exception:
                    pass
            self._run(["ip", "link", "del", host_veth], check=False)
            (self.netns_root / namespace / "resolv.conf").unlink(missing_ok=True)
            try:
                (self.netns_root / namespace).rmdir()
            except OSError:
                pass
            raise

    def status(self, nest_id: str) -> dict[str, Any]:
        safe = _safe_nest_id(nest_id)
        state_path = self._state_path(safe)
        if not state_path.is_file():
            return {"nest_id": safe, "connected": False, "kill_switch": False}
        state = json.loads(state_path.read_text(encoding="utf-8"))
        namespace = str(state["namespace"])
        result = self._run(["ip", "netns", "exec", namespace, "wg", "show", "wg0", "latest-handshakes"], check=False)
        handshakes = []
        for line in (result.stdout or "").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1].isdigit():
                handshakes.append(int(parts[1]))
        latest = max(handshakes, default=0)
        return {
            "nest_id": safe, "connected": result.returncode == 0,
            "namespace": namespace, "kill_switch": bool(state.get("kill_switch")),
            "latest_handshake": latest or None,
            "handshake_fresh": bool(latest and time.time() - latest <= 180),
            "dns": state.get("dns", []),
        }

    def reconnect(self, nest_id: str) -> dict[str, Any]:
        current = self.status(nest_id)
        if not current.get("connected"):
            raise VPNError("VPN namespace is not present; reconnect never creates an unconfigured tunnel.")
        if current.get("handshake_fresh"):
            return {**current, "reconnected": False, "reason": "tunnel healthy"}
        namespace = current["namespace"]
        self._run(["ip", "netns", "exec", namespace, "ip", "link", "set", "wg0", "down"])
        self._run(["ip", "netns", "exec", namespace, "ip", "link", "set", "wg0", "up"])
        refreshed = self.status(nest_id)
        refreshed["reconnected"] = bool(refreshed.get("handshake_fresh"))
        refreshed["reason"] = "WireGuard handshake verified" if refreshed["reconnected"] else "Tunnel is reconnecting; kill-switch remains active"
        return refreshed

    def _allow_control_ports(self, state: dict[str, Any], ports: list[int]) -> None:
        namespace = str(state["namespace"])
        ns_veth = str(state["ns_veth"])
        host_ip = str(state["host_ip"])
        for port in sorted(set(int(value) for value in ports)):
            if not 1024 <= port <= 65535:
                raise ValueError("Private host-control port is outside the safe range.")
            rule = [
                "ip", "netns", "exec", namespace, "iptables", "-C", "INPUT",
                "-i", ns_veth, "-s", host_ip, "-p", "tcp", "--dport", str(port), "-j", "ACCEPT",
            ]
            exists = self._run(rule, check=False).returncode == 0
            if not exists:
                self._run([
                    "ip", "netns", "exec", namespace, "iptables", "-I", "INPUT", "1",
                    "-i", ns_veth, "-s", host_ip, "-p", "tcp", "--dport", str(port), "-j", "ACCEPT",
                ])

    def _remove_control_ports(self, state: dict[str, Any], ports: list[int]) -> None:
        namespace = str(state["namespace"])
        ns_veth = str(state["ns_veth"])
        host_ip = str(state["host_ip"])
        for port in sorted(set(int(value) for value in ports)):
            self._run([
                "ip", "netns", "exec", namespace, "iptables", "-D", "INPUT",
                "-i", ns_veth, "-s", host_ip, "-p", "tcp", "--dport", str(port), "-j", "ACCEPT",
            ], check=False)

    def bind_instance(self, nest_id: str, instance_id: str) -> dict[str, Any]:
        """Attach a stopped Monkey Emulator QEMU guest to this nest's WireGuard namespace."""
        safe = _safe_nest_id(nest_id)
        instance_id = str(instance_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", instance_id):
            raise ValueError("Managed emulator instance ID is invalid.")
        state_path = self._state_path(safe)
        if not state_path.is_file():
            raise VPNError("Connect the per-nest WireGuard tunnel before binding an emulator.")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("bound_instance_id"):
            raise VPNError("This nest VPN is already bound to a managed emulator; unbind it first.")
        if not state.get("kill_switch") or not state.get("namespace") or not state.get("ns_ip"):
            raise VPNError("VPN namespace does not have an active kill-switch.")
        current = self.status(safe)
        if not current.get("connected") or not current.get("handshake_fresh"):
            raise VPNError("WireGuard handshake is not fresh; refusing to bind a guest.")
        # Prevent one guest from being attached to two nest namespaces.
        for existing_path in self.state_root.glob("*.json"):
            if existing_path == state_path:
                continue
            try:
                existing_state = json.loads(existing_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                continue
            if existing_state.get("bound_instance_id") == instance_id:
                raise VPNError("This managed emulator is already bound to another nest VPN.")
        from .monkey_emulator_manager import run_cli
        result = run_cli(
            "bind-network-namespace", instance_id,
            str(state["namespace"]), str(state["ns_ip"]), timeout=45,
        )
        adb_port = int(result.get("adb_port") or 0)
        qmp_port = int(result.get("qmp_port") or 0)
        if not 1024 <= adb_port <= 65535 or not 1024 <= qmp_port <= 65535:
            try:
                run_cli("unbind-network-namespace", instance_id, timeout=45)
            except Exception:
                pass
            raise VPNError("The managed emulator returned invalid ADB/QMP control ports.")
        try:
            self._allow_control_ports(state, [adb_port, qmp_port])
            state.update(
                bound_instance_id=instance_id,
                bound_adb_port=adb_port,
                bound_qmp_port=qmp_port,
                bound_at=int(time.time()),
            )
            _atomic_private_write(state_path, json.dumps(state, indent=2) + "\n")
        except BaseException:
            try:
                self._remove_control_ports(state, [adb_port, qmp_port])
            except Exception:
                pass
            try:
                run_cli("unbind-network-namespace", instance_id, timeout=45)
            except Exception:
                pass
            raise
        return {
            "nest_id": safe, "instance_id": instance_id, "bound": True,
            "namespace": state["namespace"], "network_ip": state["ns_ip"],
            "adb_endpoint": result.get("adb_endpoint"),
            "qmp_host": result.get("qmp_host"), "qmp_port": qmp_port,
            "kill_switch": True,
        }

    def unbind_instance(self, nest_id: str) -> dict[str, Any]:
        safe = _safe_nest_id(nest_id)
        state_path = self._state_path(safe)
        if not state_path.is_file():
            raise VPNError("VPN namespace is not connected.")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        instance_id = str(state.get("bound_instance_id") or "")
        if not instance_id:
            return {"nest_id": safe, "unbound": True, "already_unbound": True}
        from .monkey_emulator_manager import run_cli
        result = run_cli("unbind-network-namespace", instance_id, timeout=45)
        self._remove_control_ports(
            state, [int(state.get("bound_adb_port") or 0), int(state.get("bound_qmp_port") or 0)]
        )
        for key in ("bound_instance_id", "bound_adb_port", "bound_qmp_port", "bound_at"):
            state.pop(key, None)
        _atomic_private_write(state_path, json.dumps(state, indent=2) + "\n")
        return {"nest_id": safe, "instance_id": instance_id, "unbound": True,
                "runtime": result, "kill_switch_remains_active": True}

    def disconnect(self, nest_id: str) -> dict[str, Any]:
        safe = _safe_nest_id(nest_id)
        state_path = self._state_path(safe)
        if not state_path.is_file():
            return {"nest_id": safe, "disconnected": True, "already_disconnected": True}
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("bound_instance_id"):
            raise VPNError("Unbind and stop the managed emulator guest before disconnecting its WireGuard namespace.")
        # Delete the namespace first; it removes the peer veth and all in-namespace
        # OUTPUT/INPUT policies as one isolated unit. Then remove only our host rules.
        self._run(["ip", "netns", "del", str(state["namespace"])], check=False)
        try:
            self._iptables_host("-D", str(state["host_veth"]), str(state["uplink"]), str(state["network"]))
        except Exception:
            pass
        self._run(["ip", "link", "del", str(state["host_veth"])], check=False)
        resolver_dir = self.netns_root / str(state["namespace"])
        (resolver_dir / "resolv.conf").unlink(missing_ok=True)
        try:
            resolver_dir.rmdir()
        except OSError:
            pass
        state_path.unlink(missing_ok=True)
        return {"nest_id": safe, "disconnected": True, "kill_switch_removed_with_namespace": True}

    def start_reconnect_monitor(self, nest_ids: Callable[[], list[str]], *, interval: float = 20.0) -> None:
        if not 5 <= float(interval) <= 300:
            raise ValueError("Reconnect monitor interval must be between 5 and 300 seconds.")
        if self._monitor_thread and self._monitor_thread.is_alive():
            return
        self._monitor_stop.clear()

        def run() -> None:
            while not self._monitor_stop.wait(interval):
                try:
                    current = list(nest_ids())
                except Exception:
                    continue
                for nest_id in current:
                    try:
                        self.reconnect(nest_id)
                    except Exception:
                        # The existing namespace firewall remains default DROP.
                        continue

        self._monitor_thread = threading.Thread(target=run, name="universe-vpn-reconnect", daemon=True)
        self._monitor_thread.start()

    def stop_reconnect_monitor(self) -> None:
        self._monitor_stop.set()
        if self._monitor_thread:
            self._monitor_thread.join(timeout=2.0)


def make_wireguard_config(**kwargs: Any) -> str:
    return render_wireguard_config(**kwargs)


def import_wireguard_config(nest_id: str, config_text: str, *, manager: LinuxNamespaceWireGuard | None = None) -> dict[str, Any]:
    return (manager or LinuxNamespaceWireGuard()).import_config(nest_id, config_text)


router = APIRouter(tags=["universe-vpn"])
VPN_MANAGER = LinuxNamespaceWireGuard(
    state_root=os.getenv("MONKEY_BOT_VPN_STATE_ROOT", "data/universe-vpn"),
    netns_root=os.getenv("MONKEY_BOT_VPN_NETNS_ROOT", "/etc/netns"),
)


@router.post("/api/nests/{nest_id}/vpn/config")
async def api_import_nest_vpn_config(nest_id: str, request: Request):
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(400, "Expected a JSON body containing a WireGuard config.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("config"), str):
        raise HTTPException(400, "The config field must contain WireGuard .conf text.")
    try:
        return VPN_MANAGER.import_config(nest_id, payload["config"])
    except (ValueError, OSError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/api/nests/{nest_id}/vpn/config/generate")
async def api_generate_nest_vpn_config(nest_id: str, request: Request):
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(400, "Expected a JSON body containing peer details.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Expected a JSON object.")
    try:
        keypair = VPN_MANAGER.generate_keypair()
        config = render_wireguard_config(
            private_key=keypair["private_key"],
            addresses=payload.get("addresses") or [],
            dns=payload.get("dns") or [],
            peer_public_key=payload.get("peer_public_key", ""),
            endpoint=payload.get("endpoint", ""),
            allowed_ips=payload.get("allowed_ips") or ["0.0.0.0/0", "::/0"],
            persistent_keepalive=payload.get("persistent_keepalive", 25),
            preshared_key=payload.get("preshared_key"),
        )
        saved = VPN_MANAGER.import_config(nest_id, config)
        return {"config": config, "interface_public_key": keypair["public_key"], **saved}
    except (ValueError, OSError, VPNError) as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/api/nests/{nest_id}/vpn/config")
def api_export_nest_vpn_config(nest_id: str):
    try:
        return {"config": VPN_MANAGER.export_config(nest_id)}
    except (ValueError, OSError) as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("/api/nests/{nest_id}/vpn/bind")
async def api_bind_nest_vpn_instance(nest_id: str, request: Request):
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(400, "Expected a JSON body containing instance_id.") from exc
    if not isinstance(payload, dict) or not payload.get("instance_id"):
        raise HTTPException(400, "instance_id is required.")
    try:
        return VPN_MANAGER.bind_instance(nest_id, str(payload["instance_id"]))
    except (ValueError, OSError, VPNError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/api/nests/{nest_id}/vpn/unbind")
def api_unbind_nest_vpn_instance(nest_id: str):
    try:
        return VPN_MANAGER.unbind_instance(nest_id)
    except (ValueError, OSError, VPNError, RuntimeError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/api/nests/{nest_id}/vpn/status")
def api_nest_vpn_status(nest_id: str):
    try:
        return VPN_MANAGER.status(nest_id)
    except (ValueError, OSError, VPNError) as exc:
        raise HTTPException(503, str(exc)) from exc


@router.post("/api/nests/{nest_id}/vpn/connect")
def api_connect_nest_vpn(nest_id: str):
    try:
        return VPN_MANAGER.connect(nest_id)
    except (ValueError, OSError, VPNError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/api/nests/{nest_id}/vpn/reconnect")
def api_reconnect_nest_vpn(nest_id: str):
    try:
        return VPN_MANAGER.reconnect(nest_id)
    except (ValueError, OSError, VPNError) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/api/nests/{nest_id}/vpn/disconnect")
def api_disconnect_nest_vpn(nest_id: str):
    try:
        return VPN_MANAGER.disconnect(nest_id)
    except (ValueError, OSError, VPNError) as exc:
        raise HTTPException(409, str(exc)) from exc


def start_vpn_reconnect_monitor() -> None:
    if os.getenv("MONKEY_BOT_VPN_AUTO_RECONNECT", "").strip().lower() not in {"1", "true", "yes"}:
        return
    def configured_nests() -> list[str]:
        return [path.stem for path in VPN_MANAGER.state_root.glob("*.json") if path.is_file()]
    VPN_MANAGER.start_reconnect_monitor(configured_nests, interval=20)


def stop_vpn_reconnect_monitor() -> None:
    VPN_MANAGER.stop_reconnect_monitor()
