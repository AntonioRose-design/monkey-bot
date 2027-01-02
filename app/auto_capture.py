"""Terminal auto-capture seam for runtime_worker (Beard).

One call replaces the terminal block shape (heartbeat -> build_verdict
with last_step only -> attach chain -> emit -> clear) so heartbeat
summary, exact identity, screenshot hash and detection label are
inside the verdict before emit, and heartbeat is cleared only after
emit. No manual endpoint, button, or extra step: emit auto-drains
when a relay credential is enrolled.
"""
from __future__ import annotations

from pathlib import Path

from .run_verdict import (
    build_verdict, clear_heartbeat, emit_verdict, heartbeat)


def capture_terminal(*, run_id, routine_key, instance_id, outcome,
                     label, duration_ms, result=None,
                     identity_evidence=None, screenshot_path=None,
                     root: Path | None = None, opener=None,
                     async_drain: bool = True) -> dict:
    result = dict(result or {})
    verdict = build_verdict(
        run_id=run_id, routine_key=routine_key,
        instance_id=instance_id, outcome=outcome, label=label,
        duration_ms=duration_ms, result=result,
        screenshot_path=screenshot_path,
        heartbeat_supplied=heartbeat(instance_id),
        identity_evidence=identity_evidence)
    try:
        return emit_verdict(verdict, root=root, opener=opener,
                            async_drain=async_drain)
    finally:
        clear_heartbeat(instance_id)
