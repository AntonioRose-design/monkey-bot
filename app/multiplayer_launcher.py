"""Standalone Cyber Violet / Neon Cyan Monkey MultiPlayer manager.

The portrait player uses a local ADB screenshot/input bridge around a headless
QEMU guest. Closing the portrait window never stops or mutates the guest.
"""
from __future__ import annotations

import argparse
import logging
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import webbrowser
import urllib.error
import urllib.request
from urllib.parse import quote
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Any

from app import monkey_emulator_manager as manager
from app.process_utils import popen_hidden, run_hidden

try:
    from PIL import Image, ImageTk
except ImportError:  # Pillow is installed by the supported desktop installers.
    Image = ImageTk = None

VIOLET = "#8b5cf6"
CYAN = "#06b6d4"
BG = "#080B12"
PANEL = "#111827"
PANEL_2 = "#172033"
TEXT = "#F4F7FF"
MUTED = "#98A4B8"
AMBER = "#F6C76A"
RED = "#FB7185"
PACKAGE = "com.global.antgame"
SCREEN_W, SCREEN_H = 540, 960
HOME = Path.home() / ".monkey-emulator"
SETTINGS_FILE = HOME / "multiplayer.json"


def _load_settings() -> dict[str, Any]:
    defaults = {"window_geometry": "1180x780+60+40", "remember_window": True}
    try:
        saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(saved, dict):
            defaults.update(saved)
    except (OSError, ValueError, TypeError):
        pass
    return defaults


def _save_settings(**updates: Any) -> None:
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    saved = _load_settings()
    saved.update(updates)
    temporary = SETTINGS_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    temporary.replace(SETTINGS_FILE)


def _adb_path() -> str:
    found = manager._adb_path()
    return found or shutil.which("adb") or "adb"


def _adb(serial: str, *args: str, timeout: int = 10) -> subprocess.CompletedProcess:
    return run_hidden(
        [_adb_path(), "-s", serial, *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False,
    )


def _serial(item: dict) -> str:
    return f"127.0.0.1:{int(item['adb_port'])}"


def _human_bytes(value: int | None) -> str:
    if not value:
        return "—"
    if value >= 1024**3:
        return f"{value / (1024**3):.1f} GB"
    return f"{value / (1024**2):.0f} MB"


def _status(item: dict) -> str:
    if not item.get("running"):
        return "Stopped"
    if item.get("game_foreground_verified"):
        return "Ant Legion Active"
    if item.get("boot_verified"):
        return "Android Ready"
    return "Booting"


class MonkeyMultiPlayer:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.settings = _load_settings()
        root.title("Monkey MultiPlayer | Ant Legion Instance Command")
        root.configure(bg=BG)
        root.minsize(960, 620)
        root.geometry(self.settings.get("window_geometry", "1180x780+60+40"))
        self.rows: dict[str, dict] = {}
        self.groups: list[str] = ["Mains", "New Farms", "Events"]
        self.busy = False
        self.portrait_windows: dict[str, PortraitWindow] = {}
        self.search_var = tk.StringVar()
        self.group_var = tk.StringVar(value="All Groups")
        self.sort_var = tk.StringVar(value="Name")
        self.status_var = tk.StringVar(value="Connecting to local Monkey Emulator runtime…")
        self._build_style()
        self._build_ui()
        self.refresh()
        root.protocol("WM_DELETE_WINDOW", self.close)

    def _build_style(self) -> None:
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=TEXT, rowheight=38, borderwidth=0,
                        font=("Segoe UI", 10))
        style.configure("Treeview.Heading", background=PANEL_2, foreground=CYAN,
                        relief="flat", font=("Segoe UI Semibold", 9))
        style.map("Treeview", background=[("selected", "#392B62")],
                  foreground=[("selected", "#FFFFFF")])
        style.configure("TCombobox", fieldbackground=PANEL_2, background=PANEL_2,
                        foreground=TEXT, arrowcolor=CYAN)
        style.configure("Horizontal.TScale", background=PANEL_2, troughcolor="#2B3150")
        style.configure("TCheckbutton", background=PANEL, foreground=TEXT)
        style.configure("TLabel", background=PANEL, foreground=TEXT)

    def _button(self, parent, label, command, *, accent=False, danger=False, width=None):
        color = RED if danger else (CYAN if accent else VIOLET)
        bg = "#142B39" if accent else ("#351A2A" if danger else "#211B36")
        return tk.Button(
            parent, text=label, command=command, bg=bg, fg=color,
            activebackground="#25324B", activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=12, pady=9,
            font=("Segoe UI Semibold", 9), cursor="hand2",
            width=width,
        )

    def _build_ui(self) -> None:
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill="x", padx=22, pady=(18, 12))
        brand = tk.Frame(header, bg=BG)
        brand.pack(side="left", fill="x", expand=True)
        tk.Label(brand, text="MONKEY / MULTIPLAYER", bg=BG, fg=CYAN,
                 font=("Segoe UI Semibold", 9)).pack(anchor="w")
        tk.Label(brand, text="Instance Command", bg=BG, fg=TEXT,
                 font=("Segoe UI Semibold", 24)).pack(anchor="w")
        tk.Label(brand, text="ANT LEGION: FOR THE SWARM  •  com.global.antgame",
                 bg=BG, fg=MUTED, font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 0))
        self._button(header, "↻  Refresh", self.refresh, accent=True).pack(side="right", padx=4)
        self._button(header, "Arrange Windows", self.arrange_windows).pack(side="right", padx=4)

        summary = tk.Frame(self.root, bg=PANEL_2, highlightbackground="#6149A2",
                           highlightthickness=1)
        summary.pack(fill="x", padx=22, pady=(0, 12))
        self.summary_labels = {}
        for key, label in (("total", "TOTAL NESTS"), ("running", "RUNNING"),
                           ("active", "ANT LEGION ACTIVE")):
            cell = tk.Frame(summary, bg=PANEL_2)
            cell.pack(side="left", padx=22, pady=10)
            tk.Label(cell, text=label, bg=PANEL_2, fg=MUTED,
                     font=("Segoe UI Semibold", 8)).pack(anchor="w")
            value = tk.Label(cell, text="—", bg=PANEL_2, fg=CYAN,
                             font=("Segoe UI Semibold", 18))
            value.pack(anchor="w")
            self.summary_labels[key] = value

        toolbar = tk.Frame(self.root, bg=BG)
        toolbar.pack(fill="x", padx=22, pady=(0, 9))
        search = tk.Entry(toolbar, textvariable=self.search_var, bg=PANEL,
                          fg=TEXT, insertbackground=CYAN, relief="flat",
                          font=("Segoe UI", 10), width=24)
        search.pack(side="left", ipady=9, padx=(0, 9))
        search.insert(0, "")
        self.search_var.trace_add("write", lambda *_: self.render_rows())
        self.group_combo = ttk.Combobox(toolbar, textvariable=self.group_var,
                                        state="readonly", width=17)
        self.group_combo.pack(side="left", padx=4, ipady=3)
        self.group_combo.bind("<<ComboboxSelected>>", lambda _e: self.render_rows())
        self.sort_combo = ttk.Combobox(toolbar, textvariable=self.sort_var,
                                       state="readonly", values=("Name", "Status", "Group", "RAM", "CPU"),
                                       width=10)
        self.sort_combo.pack(side="left", padx=4, ipady=3)
        self.sort_combo.bind("<<ComboboxSelected>>", lambda _e: self.render_rows())
        self._button(toolbar, "+ Add Group", self.add_group, accent=True).pack(side="left", padx=5)
        self._button(toolbar, "+ Add Instance", self.add_instance).pack(side="left", padx=5)

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=22, pady=(0, 10))
        self.table = ttk.Treeview(body, columns=("name", "group", "status", "adb", "ram", "cpu"),
                                  show="headings", selectmode="browse")
        for key, label, width in (
            ("name", "INSTANCE / NEST", 210), ("group", "GROUP", 125),
            ("status", "LIVE STATUS", 160), ("adb", "ADB PORT", 95),
            ("ram", "RAM", 90), ("cpu", "CPU", 75),
        ):
            self.table.heading(key, text=label)
            self.table.column(key, width=width, minwidth=65, anchor="w")
        self.table.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.table.yview)
        scroll.pack(side="right", fill="y")
        self.table.configure(yscrollcommand=scroll.set)
        self.table.bind("<Double-1>", lambda _e: self.start_selected())
        self.table.tag_configure("active", foreground=CYAN)
        self.table.tag_configure("booting", foreground=AMBER)
        self.table.tag_configure("stopped", foreground=MUTED)

        actions = tk.Frame(self.root, bg=BG)
        actions.pack(fill="x", padx=22, pady=(0, 8))
        for label, callback, accent, danger in (
            ("Start  ▶", self.start_selected, True, False),
            ("Stop  ■", self.stop_selected, False, True),
            ("Clone", self.clone_selected, False, False),
            ("Snapshot Backup", self.snapshot_selected, False, False),
            ("Restore Snapshot", self.restore_selected, False, False),
            ("More Settings", self.settings_selected, False, False),
            ("Assign Group", self.assign_group_selected, False, False),
            ("Run MonkeyBot", self.open_monkeybot, False, False),
        ):
            self._button(actions, label, callback, accent=accent, danger=danger).pack(side="left", padx=(0, 6))

        footer = tk.Frame(self.root, bg=BG)
        footer.pack(fill="x", padx=22, pady=(0, 14))
        tk.Label(footer, textvariable=self.status_var, bg=BG, fg=MUTED,
                 anchor="w", font=("Segoe UI", 9)).pack(fill="x")

    def selected(self) -> dict | None:
        selection = self.table.selection()
        return self.rows.get(selection[0]) if selection else None

    def _run_async(self, label: str, operation, on_done=None) -> None:
        if self.busy:
            return
        self.busy = True
        self.status_var.set(label + "…")
        results: queue.Queue = queue.Queue()

        def worker():
            try:
                results.put((operation(), None))
            except Exception as exc:
                results.put((None, str(exc)))

        def finish(result, error):
            self.busy = False
            if error:
                self.status_var.set("Action failed: " + error[:260])
                messagebox.showerror("Monkey MultiPlayer", error[:1000], parent=self.root)
                return
            self.status_var.set(label + " complete.")
            if on_done:
                on_done(result)
            else:
                self.refresh()

        def poll():
            try:
                result, error = results.get_nowait()
            except queue.Empty:
                if self.root.winfo_exists():
                    self.root.after(100, poll)
                return
            finish(result, error)

        threading.Thread(target=worker, daemon=True).start()
        self.root.after(100, poll)

    def refresh(self) -> None:
        def operation():
            status = manager.run_cli("instance-manager-status", timeout=90)
            return status
        def done(data):
            self.rows = {str(item["id"]): item for item in data.get("instances", []) if item.get("id")}
            self.groups = list(data.get("groups") or ["Mains", "New Farms", "Events"])
            groups = ["All Groups", *self.groups]
            self.group_combo.configure(values=groups)
            if self.group_var.get() not in groups:
                self.group_var.set("All Groups")
            counts = data.get("counts") or {}
            for key in self.summary_labels:
                self.summary_labels[key].configure(text=str(counts.get(key, 0)))
            self.render_rows()
        self._run_async("Refreshing instance intelligence", operation, done)

    def render_rows(self) -> None:
        query = self.search_var.get().strip().casefold()
        chosen_group = self.group_var.get()
        rows = list(self.rows.values())
        rows = [x for x in rows if chosen_group == "All Groups" or x.get("group", "Mains") == chosen_group]
        rows = [x for x in rows if query in " ".join((
            str(x.get("name", "")), str(x.get("id", "")), str(x.get("group", "")),
            str(x.get("adb_port", "")), _status(x),
        )).casefold()]
        sort_key = self.sort_var.get()
        sorters = {
            "Name": lambda x: str(x.get("name", "")).casefold(),
            "Status": lambda x: _status(x),
            "Group": lambda x: str(x.get("group", "")).casefold(),
            "RAM": lambda x: float(x.get("ram_mb") or 0),
            "CPU": lambda x: float(x.get("cpu_percent") or 0),
        }
        rows.sort(key=sorters.get(sort_key, sorters["Name"]))
        self.table.delete(*self.table.get_children())
        for item in rows:
            state = _status(item)
            tag = "active" if state == "Ant Legion Active" else ("booting" if state in ("Booting", "Android Ready") else "stopped")
            self.table.insert("", "end", iid=str(item["id"]), values=(
                item.get("name", "Nest"), item.get("group", "Mains"), state,
                item.get("adb_port", "—"),
                f"{item['ram_mb']:.0f} MB" if item.get("ram_mb") is not None else "—",
                f"{item['cpu_percent']:.0f}%" if item.get("cpu_percent") is not None else "—",
            ), tags=(tag,))

    def _next_port(self) -> int:
        used = {int(x.get("adb_port")) for x in self.rows.values() if x.get("adb_port") is not None}
        return next((port for port in range(5555, 65500) if port not in used), 5555)

    def add_group(self) -> None:
        name = simpledialog.askstring("New Instance Group", "Group name:", parent=self.root)
        if not name:
            return
        self._run_async("Creating instance group",
                        lambda: manager.run_cli("create-group", name.strip(), timeout=30))

    def add_instance(self) -> None:
        name = simpledialog.askstring("Add Android Nest", "Instance name:", parent=self.root)
        if not name:
            return
        port = self._next_port()
        self._run_async("Creating independent Android nest", lambda: manager.run_cli(
            "create", name.strip(), "--adb-port", str(port), "--display", "none", timeout=240
        ))

    def start_selected(self) -> None:
        item = self.selected()
        if item:
            self.start_instance(str(item["id"]))

    def start_instance(self, instance_id: str) -> None:
        item = self.rows.get(instance_id)
        if item is None:
            latest = manager.run_cli("instance-manager-status", timeout=60)
            item = next((row for row in latest.get("instances", []) if row.get("id") == instance_id), None)
        if item is None:
            messagebox.showerror("Monkey MultiPlayer", "That instance no longer exists.", parent=self.root)
            return

        def operation():
            latest = manager.run_cli("instance-manager-status", timeout=60)
            current = next((row for row in latest.get("instances", []) if row.get("id") == instance_id), item)
            if not current.get("running"):
                manager.run_cli("configure", instance_id, "--display", "none", timeout=30)
                boot = manager.run_cli(
                    "start", instance_id, "--boot-timeout", "300", "--no-launch", timeout=480
                )
                if not boot.get("boot_verified"):
                    raise RuntimeError("Android did not pass boot verification. Check QEMU and ADB readiness.")
            try:
                manager.run_cli("verify", instance_id, timeout=180)
            except Exception:
                # A portrait control surface is still useful at the Android
                # home screen when the user has not installed the game yet.
                pass
            try:
                from app.emulator_scanner import connect_adb_device
                connect_adb_device(_serial(current))
            except Exception:
                pass
            refreshed = manager.run_cli("instance-manager-status", timeout=90)
            return next((row for row in refreshed.get("instances", []) if row.get("id") == instance_id), current)

        self._run_async("Starting portrait player · " + item.get("name", "nest"),
                        operation, lambda refreshed: self._open_portrait(instance_id))

    def _open_portrait(self, instance_id: str) -> None:
        item = self.rows.get(instance_id)
        if item is None:
            self.refresh()
            item = {"id": instance_id, "name": instance_id}
        existing = self.portrait_windows.get(instance_id)
        if existing and existing.window.winfo_exists():
            existing.window.lift()
            return
        self.portrait_windows[instance_id] = PortraitWindow(self, item)

    def assign_group_selected(self) -> None:
        item = self.selected()
        if not item:
            return
        window = tk.Toplevel(self.root)
        window.title("Assign Nest Group · " + item.get("name", "Nest"))
        window.configure(bg=PANEL)
        window.geometry("370x210")
        window.resizable(False, False)
        window.transient(self.root)
        window.grab_set()
        tk.Label(window, text="ASSIGN INSTANCE GROUP", bg=PANEL, fg=CYAN,
                 font=("Segoe UI Semibold", 10)).pack(anchor="w", padx=20, pady=(20, 8))
        choice = tk.StringVar(value=item.get("group") or "Mains")
        combo = ttk.Combobox(window, textvariable=choice, values=self.groups,
                             state="readonly", width=32)
        combo.pack(fill="x", padx=20, pady=8)
        def save():
            group = choice.get().strip()
            if group not in self.groups:
                messagebox.showwarning("Assign Group", "Create the group before assigning this nest.", parent=window)
                return
            def assigned(_result):
                window.destroy()
                self.refresh()
            self._run_async(
                "Assigning " + item.get("name", "nest") + " to " + group,
                lambda: manager.run_cli("set-group", item["id"], group, timeout=30),
                assigned,
            )
        self._button(window, "Save Group", save, accent=True).pack(fill="x", padx=20, pady=(12, 18))

    def stop_selected(self) -> None:
        item = self.selected()
        if not item:
            return
        self._run_async("Stopping " + item.get("name", "nest"),
                        lambda: manager.run_cli("stop", item["id"], timeout=60))

    def clone_selected(self) -> None:
        item = self.selected()
        if not item:
            return
        name = simpledialog.askstring("Clone Nest", "New instance name:", initialvalue=item.get("name", "") + " Clone", parent=self.root)
        if name is None:
            return
        port = self._next_port()
        self._run_async("Cloning " + item.get("name", "nest"), lambda: manager.run_cli(
            "clone", item["id"], name.strip(), "--adb-port", str(port), timeout=3600
        ))

    def snapshot_selected(self) -> None:
        item = self.selected()
        if not item:
            return
        def operation():
            live = manager.run_cli("instance-manager-status", timeout=60)
            current = next((row for row in live.get("instances", []) if row.get("id") == item["id"]), item)
            was_running = bool(current.get("running"))
            was_foreground = bool(current.get("game_foreground_verified"))
            if was_running:
                manager.run_cli("stop", item["id"], timeout=60)
            try:
                return manager.run_cli("snapshot", item["id"], "--label", "manual", timeout=3600)
            finally:
                if was_running:
                    manager.run_cli("start", item["id"], "--boot-timeout", "300", "--no-launch", timeout=480)
                    if was_foreground:
                        manager.run_cli("verify", item["id"], timeout=180)
        self._run_async("Creating safe snapshot backup", operation)

    def restore_selected(self) -> None:
        item = self.selected()
        if not item:
            return
        def loaded(result):
            rows = result.get("snapshots", [])
            if not rows:
                messagebox.showinfo("Restore Snapshot", "No snapshot backups exist for this nest.", parent=self.root)
                return
            labels = "\\n".join(f"{index + 1}. {row['id']}" for index, row in enumerate(rows))
            choice = simpledialog.askinteger("Restore Snapshot", "Choose a snapshot number:\\n" + labels,
                                             minvalue=1, maxvalue=len(rows), parent=self.root)
            if choice is None:
                return
            def restore():
                latest = manager.run_cli("instance-manager-status", timeout=60)
                current = next((x for x in latest.get("instances", []) if x.get("id") == item["id"]), item)
                if current.get("running"):
                    raise RuntimeError("Stop the nest before restoring its snapshot.")
                return manager.run_cli("restore-snapshot", item["id"], rows[choice - 1]["id"], timeout=3600)
            def restored(result):
                if result:
                    messagebox.showinfo("Snapshot restored", "A safety backup was created before restore.", parent=self.root)
                self.refresh()
            self._run_async("Restoring selected snapshot", restore, restored)
        self._run_async("Loading snapshot catalog",
                        lambda: manager.run_cli("snapshots", item["id"], timeout=45), loaded)

    def settings_selected(self) -> None:
        item = self.selected()
        if not item:
            return
        window = tk.Toplevel(self.root)
        window.title("More Settings · " + item.get("name", "Nest"))
        window.configure(bg=PANEL)
        window.geometry("430x410")
        window.transient(self.root)
        window.grab_set()
        tk.Label(window, text="MORE SETTINGS", bg=PANEL, fg=CYAN,
                 font=("Segoe UI Semibold", 10)).pack(anchor="w", padx=22, pady=(18, 3))
        eco = tk.BooleanVar(value=bool(item.get("eco_mode", False)))
        fps = tk.IntVar(value=int(item.get("eco_fps", 15)))
        mute = tk.BooleanVar(value=bool(item.get("mute_android_system", True)))
        remember = tk.BooleanVar(value=bool(item.get("remember_window", True)))
        ttk.Checkbutton(window, text="Eco Mode · cap Android refresh rate", variable=eco).pack(anchor="w", padx=22, pady=10)
        tk.Label(window, text="Standard Mode · 60 FPS  |  Eco Mode · 10–50 FPS", bg=PANEL, fg=TEXT).pack(anchor="w", padx=22)
        scale = tk.Scale(window, from_=10, to=50, orient="horizontal", variable=fps,
                         bg=PANEL, fg=CYAN, troughcolor="#36265F", highlightthickness=0,
                         activebackground=VIOLET, length=360)
        scale.pack(padx=22)
        ttk.Checkbutton(window, text="Mute Android system audio", variable=mute).pack(anchor="w", padx=22, pady=8)
        ttk.Checkbutton(window, text="Remember window position and size", variable=remember).pack(anchor="w", padx=22, pady=8)
        tk.Label(window, text="Portrait player size: 540 × 960  ·  right-side control rail",
                 bg=PANEL, fg=MUTED, font=("Segoe UI", 8)).pack(anchor="w", padx=22, pady=(6, 16))
        def save():
            args = ["configure", item["id"], "--eco-mode", str(eco.get()).lower(),
                    "--eco-fps", str(fps.get()),
                    "--mute-android-system", str(mute.get()).lower(),
                    "--remember-window", str(remember.get()).lower()]
            def done(_):
                window.destroy()
            self._run_async("Saving guest resource settings",
                            lambda: manager.run_cli(*args, timeout=45), done)
        self._button(window, "Save Settings", save, accent=True).pack(fill="x", padx=22, pady=(0, 18))

    def _local_api_token(self) -> str:
        token = os.environ.get("MONKEY_BOT_API_TOKEN", "").strip()
        if token:
            return token
        auth_file = Path(__file__).resolve().parents[1] / "data" / "desktop_auth.json"
        try:
            payload = json.loads(auth_file.read_text(encoding="utf-8"))
            return str(payload.get("MONKEY_BOT_API_TOKEN") or "").strip()
        except (OSError, ValueError, TypeError):
            return ""

    def _start_bot_after_desktop_boot(self, item: dict, attempts: int = 15) -> None:
        host = "localhost" if os.name == "nt" else "127.0.0.1"
        base_url = f"http://{host}:8000"

        def worker():
            token = self._local_api_token()
            if not token:
                self.root.after(
                    1000,
                    lambda: self._start_bot_after_desktop_boot(item, attempts - 1)
                    if attempts > 1 else self.status_var.set(
                        "MonkeyBot Desktop started, but its local API token is unavailable."
                    ),
                )
                return
            endpoint = (
                base_url + "/api/monkey-emulator/instance/"
                + quote(str(item["id"]), safe="") + "/start-bot"
            )
            request = urllib.request.Request(
                endpoint, data=b"{}",
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=4) as response:
                    result = json.loads(response.read().decode("utf-8", "replace") or "{}")
                def success():
                    self.status_var.set(
                        "MonkeyBot running · " + str(result.get("message") or item.get("name", "selected nest"))
                    )
                    webbrowser.open(base_url)
                self.root.after(0, success)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[-800:]
                try:
                    parsed = json.loads(detail)
                    detail = str(parsed.get("detail") or parsed.get("message") or detail)
                except ValueError:
                    pass
                status_code = exc.code
                self.root.after(0, lambda message=detail, code=status_code: messagebox.showwarning(
                    "Run MonkeyBot", message or f"MonkeyBot returned HTTP {code}.",
                    parent=self.root,
                ))
            except (OSError, urllib.error.URLError, ValueError):
                if attempts > 1:
                    self.root.after(1000, lambda: self._start_bot_after_desktop_boot(item, attempts - 1))
                else:
                    self.root.after(0, lambda: self.status_var.set(
                        "MonkeyBot Desktop started, but its local API did not become ready."
                    ))

        threading.Thread(target=worker, name="monkeybot-start-request", daemon=True).start()

    def open_monkeybot(self) -> None:
        host = "localhost" if os.name == "nt" else "127.0.0.1"
        url = f"http://{host}:8000"
        item = self.selected()
        token = self._local_api_token()
        if item and token:
            endpoint = (
                url + "/api/monkey-emulator/instance/"
                + quote(str(item["id"]), safe="") + "/start-bot"
            )
            request = urllib.request.Request(
                endpoint, data=b"{}",
                headers={
                    "Authorization": "Bearer " + token,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=4) as response:
                    result = json.loads(response.read().decode("utf-8", "replace") or "{}")
                self.status_var.set(
                    "MonkeyBot running · " + str(result.get("message") or item.get("name", "selected nest"))
                )
                webbrowser.open(url)
                return
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")[-800:]
                try:
                    parsed = json.loads(detail)
                    detail = str(parsed.get("detail") or parsed.get("message") or detail)
                except ValueError:
                    pass
                messagebox.showwarning("Run MonkeyBot", detail or f"MonkeyBot returned HTTP {exc.code}.",
                                       parent=self.root)
                return
            except (OSError, urllib.error.URLError, ValueError):
                pass

        # MultiPlayer can be launched independently. Start the native control
        # deck, which provisions the protected local API token, then retry the
        # selected-nest action after the API has had time to boot.
        module = "app.desktop_launcher" if os.name == "nt" else "app.linux_desktop_launcher"
        root = Path(__file__).resolve().parents[1]
        try:
            popen_hidden(
                [sys.executable, "-m", module],
                cwd=str(root),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self.status_var.set("Starting MonkeyBot Desktop and connecting to the selected nest…")
            if item:
                self.root.after(1200, lambda: self._start_bot_after_desktop_boot(item))
        except OSError as exc:
            messagebox.showerror("MonkeyBot", f"Could not launch MonkeyBot Desktop: {exc}", parent=self.root)

    def arrange_windows(self) -> None:
        opened = [window for window in self.portrait_windows.values()
                  if window.window.winfo_exists()]
        if not opened:
            self.status_var.set("No portrait players are open yet.")
            return
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        count = len(opened)
        columns = max(1, min(count, screen_w // 360))
        rows = (count + columns - 1) // columns
        width = max(360, screen_w // columns)
        height = max(480, screen_h // rows)
        for index, player in enumerate(opened):
            x = (index % columns) * width
            y = (index // columns) * height
            player.window.geometry(f"{width}x{height}+{x}+{y}")
        self.status_var.set(f"Arranged {count} player window(s).")

    def close(self) -> None:
        try:
            _save_settings(window_geometry=self.root.geometry())
        except OSError:
            pass
        self.root.destroy()


class PortraitWindow:
    def __init__(self, app: MonkeyMultiPlayer, item: dict):
        self.app = app
        self.item = item
        self.instance_id = str(item["id"])
        self.serial = _serial(item)
        self.window = tk.Toplevel(app.root)
        self.window.title("Monkey Emulator · " + item.get("name", self.instance_id))
        self.window.configure(bg=BG)
        remembered_geometry = item.get("window_geometry") if item.get("remember_window", True) else None
        self.window.geometry(remembered_geometry or "720x980+60+30")
        self.window.minsize(620, 760)
        self.image_ref = None
        self.refreshing = False
        self.eco_on = bool(item.get("eco_mode", False))
        try:
            self.eco_fps = max(10, min(50, int(item.get("eco_fps") or 15)))
        except (TypeError, ValueError):
            self.eco_fps = 15
        self.target_fps = self.eco_fps if self.eco_on else 60
        self.last_capture_ms = None
        self.screen_file = Path(tempfile.gettempdir()) / f"monkey-multiplayer-{self.instance_id}.png"
        self._build()
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh_screen()

    def _build(self):
        head = tk.Frame(self.window, bg=BG)
        head.pack(fill="x", padx=12, pady=10)
        tk.Label(head, text="MONKEY EMULATOR", bg=BG, fg=CYAN,
                 font=("Segoe UI Semibold", 9)).pack(side="left")
        tk.Label(head, text=self.item.get("name", self.instance_id), bg=BG, fg=TEXT,
                 font=("Segoe UI Semibold", 11)).pack(side="right")
        body = tk.Frame(self.window, bg=BG)
        body.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        display = tk.Frame(body, bg="#05070B", highlightbackground=VIOLET, highlightthickness=1)
        display.pack(side="left", fill="both", expand=True)
        self.canvas = tk.Canvas(display, width=SCREEN_W, height=SCREEN_H, bg="#05070B",
                                highlightthickness=0, cursor="crosshair")
        self.canvas.pack(expand=True)
        self.canvas.bind("<Button-1>", self.tap)
        rail = tk.Frame(body, bg=PANEL, width=142, highlightbackground="#4D3D7B", highlightthickness=1)
        rail.pack(side="right", fill="y", padx=(9, 0))
        rail.pack_propagate(False)
        tk.Label(rail, text="QUICK ACTIONS", bg=PANEL, fg=CYAN,
                 font=("Segoe UI Semibold", 8)).pack(pady=(15, 8))
        for label, action in (
            ("Screenshot", self.save_screenshot),
            ("Eco FPS Toggle", self.toggle_eco),
            ("Extract / Install", self.extract_game),
            ("Auto-Update Ant Legion", self.auto_update_game),
            ("Pre-Update Snapshot", self.pre_update_snapshot),
            ("Open in MonkeyBot", self.app.open_monkeybot),
            ("Android Back", lambda: self.keyevent("4")),
            ("Android Home", lambda: self.keyevent("3")),
            ("Android Recents", lambda: self.keyevent("187")),
        ):
            tk.Button(rail, text=label, command=action, bg="#1D1930", fg=CYAN if "Android" not in label else TEXT,
                      activebackground="#30244E", activeforeground="#FFFFFF",
                      relief="flat", wraplength=112, justify="center",
                      font=("Segoe UI Semibold", 8), padx=7, pady=10).pack(fill="x", padx=8, pady=4)
        self.screen_status = tk.StringVar(value="Waiting for ADB screenshot…")
        tk.Label(self.window, textvariable=self.screen_status, bg=BG, fg=MUTED,
                 font=("Segoe UI", 8), anchor="w").pack(fill="x", padx=14, pady=(0, 8))

    def _capture(self):
        try:
            # Capture binary PNG bytes without text decoding.
            done = run_hidden([_adb_path(), "-s", self.serial, "exec-out", "screencap", "-p"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8, check=False)
            if done.returncode:
                raise RuntimeError(done.stderr.decode("utf-8", "replace")[-200:])
            self.screen_file.write_bytes(done.stdout)
            return True
        except Exception as exc:
            self.capture_error = str(exc)[:180]
            return False

    def refresh_screen(self):
        if self.refreshing or not self.window.winfo_exists():
            return
        self.refreshing = True
        capture_started = time.monotonic()
        def worker():
            ok = self._capture()
            capture_ms = max(0, int((time.monotonic() - capture_started) * 1000))
            def render():
                self.refreshing = False
                if not self.window.winfo_exists():
                    return
                self.last_capture_ms = capture_ms if ok else None
                if not ok:
                    self.screen_status.set("ADB mirror: " + getattr(self, "capture_error", "waiting for guest screen")[:160])
                if ok and self.screen_file.is_file():
                    try:
                        if Image and ImageTk:
                            with Image.open(self.screen_file) as frame:
                                frame = frame.convert("RGB").resize((SCREEN_W, SCREEN_H))
                                self.image_ref = ImageTk.PhotoImage(frame)
                        else:
                            self.image_ref = tk.PhotoImage(file=str(self.screen_file))
                        self.canvas.delete("all")
                        self.canvas.create_image(0, 0, anchor="nw", image=self.image_ref)
                        self.screen_status.set(
                            f"ADB mirror · {self.serial} · 540 × 960 · target {self.target_fps} FPS · capture {capture_ms} ms"
                        )
                    except Exception as exc:
                        self.screen_status.set("Display decode failed: " + str(exc)[:140])
                # ADB screencap is a polling bridge, not a native framebuffer.
                # Schedule to the selected ceiling without overlapping captures.
                interval_ms = int(1000 / max(1, self.target_fps))
                delay_ms = max(1, interval_ms - capture_ms)
                self.window.after(delay_ms, self.refresh_screen)
            try:
                self.window.after(0, render)
            except tk.TclError:
                pass
        threading.Thread(target=worker, daemon=True).start()

    def tap(self, event):
        x = max(0, min(SCREEN_W - 1, int(event.x * SCREEN_W / max(1, self.canvas.winfo_width()))))
        y = max(0, min(SCREEN_H - 1, int(event.y * SCREEN_H / max(1, self.canvas.winfo_height()))))
        self._background_adb("shell", "input", "tap", str(x), str(y))

    def _background_adb(self, *args):
        def worker():
            try:
                done = _adb(self.serial, *args, timeout=10)
                if done.returncode:
                    raise RuntimeError(done.stderr or done.stdout)
            except Exception as exc:
                try:
                    self.window.after(0, lambda message=str(exc)[:160]: self.screen_status.set("ADB control: " + message))
                except tk.TclError:
                    pass
        threading.Thread(target=worker, daemon=True).start()

    def keyevent(self, key: str):
        self._background_adb("shell", "input", "keyevent", key)

    def save_screenshot(self):
        target = filedialog.asksaveasfilename(parent=self.window, defaultextension=".png",
                                             filetypes=(("PNG image", "*.png"),))
        if target:
            try:
                _adb(self.serial, "shell", "screencap", "-p", "/sdcard/monkey-screen.png")
                done = run_hidden([_adb_path(), "-s", self.serial, "pull", "/sdcard/monkey-screen.png", target],
                                      capture_output=True, text=True, timeout=20, check=False)
                if done.returncode:
                    raise RuntimeError(done.stderr or "Screenshot pull failed.")
                self.screen_status.set("Screenshot saved: " + Path(target).name)
            except Exception as exc:
                messagebox.showerror("Screenshot", str(exc), parent=self.window)

    def toggle_eco(self):
        self.eco_on = not self.eco_on
        self.target_fps = self.eco_fps if self.eco_on else 60
        args = ["configure", self.instance_id, "--eco-mode", str(self.eco_on).lower()]
        if self.eco_on:
            args.extend(["--eco-fps", str(self.eco_fps)])
        self.screen_status.set(
            f"ADB mirror · target {self.target_fps} FPS · local screencap performance may be lower"
        )
        self.app._run_async("Applying Eco FPS", lambda: manager.run_cli(*args, timeout=45))

    def extract_game(self):
        def operation():
            return manager.run_cli("extract-apk", "--serial", self.serial, "--install", timeout=7200)
        self.app._run_async("Extracting local Ant Legion package", operation)

    def auto_update_game(self):
        def operation():
            # The engine performs package/version verification and takes its
            # per-instance snapshot set before mutating the shared base.
            return manager.run_cli("sync-game-update", "--apply", timeout=7200)
        self.app._run_async("Applying verified Ant Legion update", operation)

    def pre_update_snapshot(self):
        def operation():
            live = manager.run_cli("instance-manager-status", timeout=60)
            current = next((row for row in live.get("instances", []) if row.get("id") == self.instance_id), self.item)
            was_running = bool(current.get("running"))
            was_foreground = bool(current.get("game_foreground_verified"))
            if was_running:
                manager.run_cli("stop", self.instance_id, timeout=60)
            try:
                return manager.run_cli("snapshot", self.instance_id, "--label", "manual-pre-update", timeout=3600)
            finally:
                if was_running:
                    manager.run_cli("start", self.instance_id, "--boot-timeout", "300", "--no-launch", timeout=480)
                    if was_foreground:
                        manager.run_cli("verify", self.instance_id, timeout=180)
        self.app._run_async("Creating pre-update snapshot", operation)

    def close(self):
        # The QEMU guest intentionally remains running. Persist player geometry
        # for the next manual open when this instance's remember option is on.
        try:
            geometry = self.window.geometry()
            if self.item.get("remember_window", True):
                threading.Thread(
                    target=lambda: manager.run_cli(
                        "configure", self.instance_id, "--window-geometry", geometry, timeout=30
                    ),
                    daemon=True,
                ).start()
            self.screen_file.unlink(missing_ok=True)
        except (OSError, RuntimeError):
            pass
        self.app.portrait_windows.pop(self.instance_id, None)
        self.window.destroy()

DEFAULT_MANAGER_URL = "http://localhost:8000/?view=multiplayer"
LOCAL_HEALTH_URL = "http://localhost:8000/api/health"


def _local_api_ready(timeout: float = 0.45) -> bool:
    """Return true only when the local health route responds on the expected host."""
    try:
        with urllib.request.urlopen(LOCAL_HEALTH_URL, timeout=timeout) as response:
            return response.status == 200
    except urllib.error.HTTPError as exc:
        return exc.code in (401, 403)
    except (OSError, urllib.error.URLError, TimeoutError):
        return False


def _ensure_local_api():
    """Start a private local MonkeyBot engine only when no healthy engine exists.

    Auto-update first (Beard rule 2026-12-25): pull a clean fast-forward
    before deciding to attach or start, so MultiPlayer never lags the
    browser build. A running engine on an older build is reported, and
    the desktop background updater offers the one-click engine restart.
    """
    root = Path(__file__).resolve().parents[1]
    try:
        from .auto_update import engine_parity, publish_build_env, run_auto_update
        status = run_auto_update(root, platform="multiplayer-desktop")
        publish_build_env(root, status, "multiplayer-desktop")
        if _local_api_ready():
            matches, running, checkout = engine_parity("http://localhost:8000", root)
            if matches is False:
                logging.warning(
                    "MultiPlayer engine build %s != checkout %s; restart the "
                    "engine to finish the auto-update.",
                    (running or {}).get("runningBuildId"), checkout["buildId"])
            return None
    except Exception:
        logging.exception("MultiPlayer auto-update failed; running installed build.")
        if _local_api_ready():
            return None
    from .desktop_launcher import _configure_environment
    _configure_environment(root)
    env = os.environ.copy()
    env["MONKEY_BOT_PORT"] = "8000"
    command = [
        sys.executable, "-m", "uvicorn", "app.main:app",
        "--host", "127.0.0.1", "--port", "8000",
        "--log-level", "warning", "--no-access-log",
    ]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    process = popen_hidden(
        command, cwd=str(root), env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        close_fds=(os.name != "nt"), creationflags=creationflags,
    )
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(
                "MonkeyBot's local API stopped during startup. Open MonkeyBot Desktop once "
                "to inspect its startup log, then retry Monkey MultiPlayer."
            )
        if _local_api_ready(timeout=0.35):
            return process
        time.sleep(0.15)
    process.terminate()
    try:
        process.wait(timeout=4)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)
    raise RuntimeError("MonkeyBot's local API did not become healthy on localhost:8000.")


def _manager_url() -> str:
    """MultiPlayer URL keyed by checkout build so webviews never pin stale UI."""
    try:
        from .build_info import resolve_build_info
        info = resolve_build_info(Path(__file__).resolve().parents[1], universe="multiplayer")
        return f"{DEFAULT_MANAGER_URL}&v={info['commitShort']}"
    except Exception:
        return DEFAULT_MANAGER_URL


def _run_native_manager_window(url: str | None = None, icon_variant: str = "monkey_multiplayer") -> int:
    url = url or _manager_url()
    """Open the dedicated MultiPlayer web control plane in a decorated OS window."""
    if not url.startswith("http://localhost:8000/"):
        raise ValueError("Monkey MultiPlayer must use the local http://localhost:8000 service.")
    title = "Monkey MultiPlayer"
    if os.name == "nt":
        try:
            import webview
        except ImportError as exc:
            raise RuntimeError("Install the desktop requirements to enable the native WebView2 window.") from exc
        window = webview.create_window(
            title, url=url, width=1440, height=940, min_size=(980, 660),
            resizable=True, fullscreen=False, frameless=False,
            background_color="#090b10", text_select=True,
        )
        icon_name = "monkey_emulator" if icon_variant == "monkey_emulator" else "monkey_multiplayer"
        icon = Path(__file__).resolve().parents[1] / "assets" / "icons" / f"{icon_name}.ico"
        def apply_native_icon():
            if not icon.is_file():
                return
            try:
                import ctypes
                from ctypes import wintypes
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
                user32.FindWindowW.restype = wintypes.HWND
                user32.LoadImageW.argtypes = [
                    wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
                    ctypes.c_int, ctypes.c_int, wintypes.UINT,
                ]
                user32.LoadImageW.restype = wintypes.HANDLE
                hwnd = user32.FindWindowW(None, title)
                if not hwnd:
                    return
                handle = user32.LoadImageW(None, str(icon), 1, 0, 0, 0x0010 | 0x0040)
                if handle:
                    user32.SendMessageW(hwnd, 0x0080, 1, handle)
                    user32.SendMessageW(hwnd, 0x0080, 0, handle)
            except Exception:
                return
        window.events.shown += apply_native_icon
        from app.webview_storage import start_webview
        start_webview(webview, "multiplayer", gui="edgechromium", debug=False)
        return 0

    try:
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QIcon
        from PyQt6.QtWidgets import QApplication, QMainWindow
        from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
        from PyQt6.QtWebEngineWidgets import QWebEngineView
    except ImportError as exc:
        raise RuntimeError("Install PyQt6-WebEngine with ./install_linux.sh to open the native MultiPlayer window.") from exc
    app = QApplication.instance() or QApplication(sys.argv[:1])
    window = QMainWindow()
    window.setWindowTitle(title)
    window.resize(1440, 940)
    icon_name = "monkey_emulator" if icon_variant == "monkey_emulator" else "monkey_multiplayer"
    icon = Path(__file__).resolve().parents[1] / "assets" / "icons" / f"{icon_name}.png"
    if icon.is_file():
        app.setWindowIcon(QIcon(str(icon)))
        window.setWindowIcon(QIcon(str(icon)))
    from app.webview_storage import persistent_qt_view
    view = persistent_qt_view(QWebEngineView, QWebEnginePage, QWebEngineProfile, 'multiplayer', window)
    view.setUrl(QUrl(url))
    window.setCentralWidget(view)
    # QMainWindow's normal platform flags retain native minimize/maximize/close.
    window.show()
    return app.exec()


def _refresh_desktop_icons_and_shortcuts() -> None:
    """Regenerate approved icons + repair all three desktop shortcuts.

    MultiPlayer previously never regenerated icons or repaired its
    shortcut, so launching it alone left the old cartoon icon in place
    (Antonio, 2026-12-24). Best-effort background work: never blocks
    or breaks the MultiPlayer window.
    """
    if os.name != "nt":
        return
    root = Path(__file__).resolve().parents[1]
    try:
        from app.desktop_icon import ensure_desktop_icons
        ensure_desktop_icons(root)
    except Exception:
        return
    pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
    script = root / "scripts" / "create_desktop_shortcut.ps1"
    if not pythonw.is_file() or not script.is_file():
        return
    try:
        run_hidden(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden",
             "-File", str(script), "-PythonwPath", str(pythonw)],
            cwd=str(root), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=30, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        return


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="Monkey MultiPlayer")
    parser.add_argument("--instance-id", help="Open a specific Ant Legion nest in the portrait player.")
    parser.add_argument("--window-geometry", help="Optional validated native window geometry for fleet tiling.")
    parser.add_argument("--url", default=None, help="Local MultiPlayer dashboard URL.")
    parser.add_argument("--icon", choices=("monkey_multiplayer", "monkey_emulator"), default="monkey_multiplayer", help="Native window identity icon.")
    args = parser.parse_args(argv)
    if args.instance_id:
        # Keep the original portrait ADB player and its own native title bar.
        root = tk.Tk()
        if args.window_geometry:
            import re
            if len(args.window_geometry) > 64 or not re.fullmatch(r"\d{3,4}x\d{3,4}(?:[+-]\d{1,5}){0,2}", args.window_geometry):
                raise ValueError("Invalid portrait window geometry.")
            root.geometry(args.window_geometry)
        app = MonkeyMultiPlayer(root)
        root.after(350, lambda: app.start_instance(args.instance_id))
        root.mainloop()
        return 0

    threading.Thread(
        target=_refresh_desktop_icons_and_shortcuts,
        name="multiplayer-desktop-icons", daemon=True,
    ).start()
    owned_server = _ensure_local_api()
    try:
        return _run_native_manager_window(args.url, args.icon)
    finally:
        # An engine already owned by MonkeyBot Desktop is never stopped here.
        if owned_server is not None and owned_server.poll() is None:
            owned_server.terminate()
            try:
                owned_server.wait(timeout=8)
            except subprocess.TimeoutExpired:
                owned_server.kill()
                owned_server.wait(timeout=3)


if __name__ == "__main__":
    raise SystemExit(main())
