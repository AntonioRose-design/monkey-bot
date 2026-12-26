"""Crash/freeze watchdog for active Windows LDPlayer rotation slots."""
from __future__ import annotations

import io
import re
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

try:
    from PIL import Image
except ImportError:  # Vision watchdog is optional; it must not block API startup.
    Image = None

from .database import connect
from .emulator_scanner import (
    capture_ldplayer_screen,
    resolve_ldplayer_adb_serial,
)
from .execution_logs import record_execution_log
from .process_utils import run_hidden
from .self_healing_repair import record_self_heal_event
from .ui_brain import dhash, hamming_distance

ANT_LEGION_PACKAGE = "com.global.antgame"

LAUNCHER_PACKAGES = (
    "com.android.launcher",
    "com.android.launcher3",
    "com.google.android.apps.nexuslauncher",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class EmulatorWatchdog:
    """Watch only claimed/running routines; idle game screens are not considered frozen."""

    def __init__(
        self,
        interval_seconds: float = 5.0,
        frozen_seconds: float = 90.0,
        max_restarts: int = 2,
        restart_window_seconds: float = 600.0,
        probe: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        recover: Callable[[dict[str, Any], str], bool] | None = None,
    ):
        self.interval_seconds = max(1.0, float(interval_seconds))
        self.frozen_seconds = max(30.0, float(frozen_seconds))
        self.max_restarts = max(1, int(max_restarts))
        self.restart_window_seconds = max(60.0, float(restart_window_seconds))
        self._probe_override = probe
        self._recover_override = recover
        self._workers: dict[str, tuple[threading.Event, threading.Thread]] = {}
        self._restart_history: dict[str, deque[float]] = {}
        self._lock = threading.RLock()

    def start(
        self,
        instance_id: str,
        console_path: str,
        emulator_index: int,
        adb_path: str,
        adb_serial: str,
    ) -> dict:
        with self._lock:
            current = self._workers.get(instance_id)
            if current and current[1].is_alive():
                return {"instance_id": instance_id, "active": True, "already_running": True}
            stop_event = threading.Event()
            thread = threading.Thread(
                target=self._run,
                args=(instance_id, console_path, int(emulator_index), adb_path, adb_serial, stop_event),
                name=f"monkeybot-watchdog-{instance_id[:8]}",
                daemon=True,
            )
            self._workers[instance_id] = (stop_event, thread)
            thread.start()
        return {"instance_id": instance_id, "active": True}

    def stop(self, instance_id: str, timeout: float = 8.0) -> bool:
        with self._lock:
            worker = self._workers.get(instance_id)
            if not worker:
                return True
            worker[0].set()
        if worker[1] is not threading.current_thread():
            worker[1].join(timeout=max(0.1, timeout))
        return not worker[1].is_alive()

    def stop_all(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
            for event, _thread in workers:
                event.set()
        for _event, thread in workers:
            if thread is not threading.current_thread():
                thread.join(timeout=8.0)

    @staticmethod
    def _active_task(instance_id: str) -> bool:
        with connect() as db:
            row = db.execute(
                """SELECT 1 FROM automation_tasks
                   WHERE instance_id=? AND status IN ('claimed','running')
                   LIMIT 1""",
                (instance_id,),
            ).fetchone()
        return row is not None

    @staticmethod
    def _recent_progress(instance_id: str, within_seconds: float = 45.0) -> bool:
        """True when the routine logged progress recently.

        Bundle 2026-12-24: watchdog relaunched the game under a live
        Alliance Hub routine (static menu, dHash unchanged) and the
        generation supersede killed the run. A static screen with
        recent execution-log progress is a working routine on a menu,
        not a freeze.
        """
        try:
            with connect() as db:
                row = db.execute(
                    """SELECT MAX(timestamp) AS latest FROM execution_logs
                       WHERE instance_id=?""",
                    (instance_id,),
                ).fetchone()
            latest = row["latest"] if row else None
            if not latest:
                return False
            parsed = datetime.fromisoformat(str(latest).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc) - parsed).total_seconds()
            return 0 <= age <= within_seconds
        except Exception:
            return False

    @staticmethod
    def _instance(instance_id: str) -> dict[str, Any] | None:
        with connect() as db:
            row = db.execute(
                """SELECT id,name,status,bot_enabled,console_path,emulator_index,
                          endpoint,adb_port,emulator_engine
                   FROM android_instances WHERE id=?""",
                (instance_id,),
            ).fetchone()
        return dict(row) if row else None

    def _probe(self, instance: dict[str, Any], adb_path: str, adb_serial: str) -> dict[str, Any]:
        if self._probe_override:
            return self._probe_override(instance)
        state = run_hidden(
            [adb_path, "-s", adb_serial, "get-state"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=5, check=False,
        )
        if state.returncode != 0 or "device" not in (state.stdout or "").casefold():
            return {"adb_connected": False, "app_foreground": False, "fingerprint": None}

        activity = run_hidden(
            [adb_path, "-s", adb_serial, "shell", "dumpsys", "activity", "activities"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=8, check=False,
        )
        activity_text = (activity.stdout or "") + "\n" + (activity.stderr or "")
        resumed = re.search(
            r"(?:mResumedActivity|topResumedActivity|ResumedActivity)\\s*[:=]\\s*([^\\r\\n]+)",
            activity_text,
            re.IGNORECASE,
        )
        foreground_text = resumed.group(1).casefold() if resumed else ""
        package_visible = ANT_LEGION_PACKAGE.casefold() in foreground_text
        launcher_visible = any(name in foreground_text for name in LAUNCHER_PACKAGES)
        foreground_known = resumed is not None
        image_bytes, _width, _height = capture_ldplayer_screen(
            adb_path, adb_serial, max_width=480, timeout=10,
        )
        with Image.open(io.BytesIO(image_bytes)) as source:
            image = source.convert("RGB")
            image.load()
        return {
            "adb_connected": True,
            "app_foreground": package_visible,
            "launcher_visible": launcher_visible,
            "fingerprint": dhash(image),
        }

    def _recover(self, instance: dict[str, Any], reason: str, serial: str,
                 adb_path: str, console_path: str, index: int) -> bool:
        # Invalidate any live routine execution first: it must abort at
        # its next capture/tap boundary instead of tapping into the
        # relaunched game session.
        try:
            from .routine_deadlines import bump_generation
            bump_generation(str(instance.get("id") or ""), reason)
        except Exception:
            pass
        if self._recover_override:
            return bool(self._recover_override(instance, reason))
        run_hidden(
            [adb_path, "-s", serial, "shell", "am", "force-stop", ANT_LEGION_PACKAGE],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=8, check=False,
        )
        result = run_hidden(
            [
                console_path, "runapp", "--index", str(index),
                "--packagename", ANT_LEGION_PACKAGE,
            ],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=45, check=False,
        )
        if result.returncode != 0:
            return False
        try:
            confirmed = resolve_ldplayer_adb_serial(
                console_path, index, adb_path=adb_path, known_serial=serial, timeout=12,
            )
        except Exception:
            return False
        # Process exit code alone is not proof that Android opened the game.
        # Require a fresh ADB frame and a foreground package confirmation.
        deadline=time.monotonic()+30.0
        verified=False
        while time.monotonic()<deadline:
            try:
                observed=self._probe(instance,adb_path,confirmed)
                if (observed.get("adb_connected") is True
                        and observed.get("app_foreground") is True
                        and not observed.get("launcher_visible")
                        and observed.get("fingerprint")):
                    verified=True
                    break
            except Exception:
                pass
            time.sleep(2.0)
        if not verified:
            return False
        with connect() as db:
            db.execute(
                """UPDATE android_instances SET endpoint=?,adb_port=?,updated_at=?
                   WHERE id=?""",
                (
                    confirmed,
                    int(confirmed.rsplit(":", 1)[1]) if ":" in confirmed else None,
                    _utc_now(),
                    instance["id"],
                ),
            )
        return True

    def _record_event(self, instance_id: str, event_type: str, detail: str, recovered: bool,
                      serial: str = "") -> None:
        with connect() as db:
            db.execute(
                """INSERT INTO watchdog_events(instance_id,event_type,detail,occurred_at,recovered)
                   VALUES(?,?,?,?,?)""",
                (instance_id, event_type, detail[:700], _utc_now(), int(recovered)),
            )
        record_execution_log(
            instance_id,
            "Emulator Watchdog",
            "SUCCESS" if recovered else "ERROR",
            detail[:900],
        )
        # Unify the audit: watchdog heals belong in self_heal_audit.json too,
        # not only in watchdog_events, or the Self-Healing modal shows
        # "no records" while the watchdog is actively healing.
        try:
            record_self_heal_event(
                source="watchdog", serial=serial, action=event_type,
                success=recovered, message=detail, instance_id=instance_id,
            )
        except Exception:
            pass

    @staticmethod
    def _isolate_slot_for_operator_review(instance_id: str) -> bool:
        """BOT OFF after the relaunch limit: attempts stop, emulator stays.

        Recovery-limit used to only log "operator review" while routine
        attempts kept cascading on the slot (2026-12-25).  bot_enabled=0
        is the same switch pause_instance uses; the emulator process is
        never closed or relaunched by isolation.
        """
        try:
            with connect() as db:
                db.execute(
                    "UPDATE android_instances SET bot_enabled=0,updated_at=? WHERE id=?",
                    (_utc_now(), instance_id),
                )
            return True
        except Exception:
            return False

    def _allow_restart(self, instance_id: str) -> bool:
        now = time.monotonic()
        with self._lock:
            history = self._restart_history.setdefault(instance_id, deque())
            while history and now - history[0] > self.restart_window_seconds:
                history.popleft()
            if len(history) >= self.max_restarts:
                return False
            history.append(now)
            return True

    def _run(
        self,
        instance_id: str,
        console_path: str,
        index: int,
        adb_path: str,
        adb_serial: str,
        stop_event: threading.Event,
    ) -> None:
        last_fingerprint = None
        unchanged_since = None
        adb_failures = 0
        recovery_limit_reported = False
        record_execution_log(
            instance_id, "Emulator Watchdog", "INFO",
            f"Watchdog active • {self.frozen_seconds:.0f}s freeze threshold • slot {index}.",
        )
        while not stop_event.is_set():
            try:
                instance = self._instance(instance_id)
                if not instance or instance["status"] != "online" or not instance["bot_enabled"]:
                    last_fingerprint = None
                    unchanged_since = None
                    stop_event.wait(self.interval_seconds)
                    continue
                if not self._active_task(instance_id):
                    # Static frames while no routine is active are normal.
                    last_fingerprint = None
                    unchanged_since = None
                    adb_failures = 0
                    stop_event.wait(self.interval_seconds)
                    continue
                try:
                    observed = self._probe(instance, adb_path, adb_serial)
                except Exception as exc:
                    observed = {"adb_connected": False, "app_foreground": False, "error": str(exc)}
                reason = None
                if not observed.get("adb_connected"):
                    adb_failures += 1
                    if adb_failures >= 3:
                        reason = "ADB disconnect while a routine task was active."
                else:
                    adb_failures = 0
                    if observed.get("launcher_visible") or not observed.get("app_foreground", True):
                        reason = "Ant Legion is no longer the foreground app; Android launcher or another app was detected."
                    fingerprint = observed.get("fingerprint")
                    now = time.monotonic()
                    if fingerprint:
                        if last_fingerprint is None or hamming_distance(last_fingerprint, fingerprint) > 12:
                            last_fingerprint = fingerprint
                            unchanged_since = now
                        elif unchanged_since is None:
                            unchanged_since = now
                        elif now - unchanged_since >= self.frozen_seconds:
                            if self._recent_progress(instance_id):
                                # Static menu + live progress != freeze.
                                unchanged_since = now
                            else:
                                reason = f"Frozen screen detected: dHash unchanged for {now-unchanged_since:.0f}s during active execution."
                if reason:
                    if not self._allow_restart(instance_id):
                        if not recovery_limit_reported:
                            # Operator-review isolation: BOT OFF so
                            # routine attempts actually stop instead of
                            # cascading on a slot the watchdog gave up
                            # relaunching (2026-12-25).  The emulator
                            # itself is left running and untouched.
                            self._isolate_slot_for_operator_review(
                                instance_id)
                            self._record_event(
                                instance_id, "recovery_limit",
                                reason + " Automatic relaunch limit reached; BOT OFF, slot isolated for operator review, emulator left running.",
                                False, serial=adb_serial,
                            )
                            recovery_limit_reported=True
                        stop_event.wait(max(15.0,self.interval_seconds))
                        continue
                    else:
                        try:
                            # Re-resolve the serial before recovery; never reuse an unverified port.
                            adb_serial = resolve_ldplayer_adb_serial(
                                console_path, index, adb_path=adb_path,
                                known_serial=instance.get("endpoint") or adb_serial,
                                timeout=4,
                            )
                        except Exception:
                            pass
                        recovered = False
                        if "ADB disconnect" in reason:
                            # Reconnect first: a dropped ADB socket is not
                            # a crashed game. Relaunch only if reconnect
                            # + re-probe still fails.
                            try:
                                run_hidden([adb_path, "connect", adb_serial],
                                           capture_output=True, text=True,
                                           timeout=8, check=False)
                                reprobe = self._probe(instance, adb_path, adb_serial)
                                if reprobe.get("adb_connected"):
                                    recovered = True
                                    reason += " ADB reconnect restored the session; no relaunch needed."
                            except Exception:
                                pass
                        try:
                            if not recovered:
                                recovered = self._recover(
                                    instance, reason, adb_serial, adb_path,
                                    console_path, index)
                        except Exception as exc:
                            reason += " Recovery error: " + str(exc)[:260]
                        self._record_event(
                            instance_id,
                            "frozen_screen" if "Frozen screen" in reason else
                            "adb_disconnect" if "ADB disconnect" in reason else "launcher_detected",
                            reason + (" Ant Legion relaunch was verified." if recovered else " Ant Legion relaunch could not be verified."),
                            recovered, serial=adb_serial,
                        )
                        last_fingerprint = None
                        unchanged_since = None
                stop_event.wait(self.interval_seconds)
            except Exception as exc:
                record_execution_log(
                    instance_id, "Emulator Watchdog", "WARN",
                    "Watchdog probe cycle skipped safely: " + str(exc)[:500],
                )
                stop_event.wait(self.interval_seconds)
        record_execution_log(instance_id, "Emulator Watchdog", "INFO", "Watchdog stopped for this rotation slot.")


watchdog = EmulatorWatchdog()


def start_watchdog(instance_id: str, console_path: str, index: int,
                   adb_path: str, adb_serial: str) -> dict:
    return watchdog.start(instance_id, console_path, index, adb_path, adb_serial)


def stop_watchdog(instance_id: str, timeout: float = 8.0) -> bool:
    return watchdog.stop(instance_id, timeout=timeout)
