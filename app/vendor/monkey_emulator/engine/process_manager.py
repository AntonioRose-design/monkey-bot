"""Manage child QEMU processes within a single controller lifetime."""
import subprocess
import threading
from pathlib import Path
from engine.qemu_launch import launch_command


class ProcessManager:
    def __init__(self, active_limit=1):
        if active_limit not in (1, 2):
            raise ValueError("Initial runtime supports one or two active guests")
        self.active_limit = active_limit
        self._lock = threading.RLock()
        self._guests = {}

    def start(self, qemu, disk, *, adb_port=16555, memory_mb=1536,
              cores=2, accelerated=True):
        disk = Path(disk).resolve(strict=True)
        with self._lock:
            self._guests = {p: v for p, v in self._guests.items()
                            if v[0].poll() is None}
            if disk in self._guests:
                raise RuntimeError("Instance already running")
            if len(self._guests) >= self.active_limit:
                raise RuntimeError("Active instance limit reached")
            if any(port == adb_port for _, port in self._guests.values()):
                raise RuntimeError("ADB port already reserved")
            command = launch_command(qemu, disk, adb_port=adb_port,
                                     memory_mb=memory_mb, cores=cores,
                                     accelerated=accelerated)
            with disk.with_suffix(".boot.log").open("wb") as log:
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                           stdout=log, stderr=subprocess.STDOUT)
            self._guests[disk] = (process, adb_port)
            return process.pid

    def running(self):
        with self._lock:
            return {str(disk): {"pid": process.pid, "adb_port": port}
                    for disk, (process, port) in self._guests.items()
                    if process.poll() is None}

    def wait_for_shutdown(self, disk, timeout=30):
        """Wait after a guest-side graceful shutdown request; never force kill."""
        disk = Path(disk).resolve()
        with self._lock:
            entry = self._guests.get(disk)
            if entry is None:
                return False
            try:
                entry[0].wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return False
            del self._guests[disk]
            return True
