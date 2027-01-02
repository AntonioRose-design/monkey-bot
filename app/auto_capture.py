"""Terminal auto-capture seam for runtime_worker (Beard).

The single terminal build/emit/clear path: runtime_worker routes
every terminal verdict through capture_terminal, so heartbeat
summary, exact identity, screenshot hash and detection label are
inside the verdict before emit, an optional before_emit hook can
finalize the evidence chain onto the built verdict in order, and
heartbeat is always cleared in finally, even when build, the hook,
or emit raises, so no stale beat carries into the next run. No
manual endpoint, button, or extra step: emit auto-drains when a
relay credential is enrolled.
"""
from __future__ import annotations

from pathlib import Path

from .run_verdict import (
    build_verdict, clear_heartbeat, emit_verdict, heartbeat)


def capture_terminal(*, run_id, routine_key, instance_id, outcome,
                     label, duration_ms, result=None,
                     identity_evidence=None, screenshot_path=None,
                     last_step=None, before_emit=None,
                     root: Path | None = None, opener=None,
                     async_drain: bool = True) -> dict:
    result = dict(result or {})
    try:
        verdict = build_verdict(
            run_id=run_id, routine_key=routine_key,
            instance_id=instance_id, outcome=outcome, label=label,
            duration_ms=duration_ms, result=result,
            screenshot_path=screenshot_path, last_step=last_step,
            heartbeat_supplied=heartbeat(instance_id),
            identity_evidence=identity_evidence)
        if before_emit is not None:
            before_emit(verdict)
        return emit_verdict(verdict, root=root, opener=opener,
                            async_drain=async_drain)
    finally:
        clear_heartbeat(instance_id)
