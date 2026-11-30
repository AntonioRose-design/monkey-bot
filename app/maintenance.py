"""Maintenance operations for Monkey Bot."""
from datetime import datetime, timedelta, timezone

from .database import connect


def reconcile_stale_instances(stale_after_seconds: int = 300, db_path=None):
    """Mark heartbeat-managed online instances offline after a missed check-in."""
    if stale_after_seconds < 30 or stale_after_seconds > 86400:
        raise ValueError("stale_after_seconds must be between 30 and 86400")

    cutoff = (datetime.now(timezone.utc) - timedelta(seconds=stale_after_seconds)).isoformat()
    with connect(db_path) as db:
        stale = db.execute(
            """SELECT id,name,last_seen_at FROM android_instances
               WHERE status='online' AND last_seen_at IS NOT NULL AND last_seen_at < ?
               ORDER BY name""",
            (cutoff,),
        ).fetchall()
        if stale:
            checked_at = datetime.now(timezone.utc).isoformat()
            db.executemany(
                """UPDATE android_instances SET status='offline',updated_at=?
                   WHERE id=? AND status='online' AND last_seen_at IS NOT NULL AND last_seen_at < ?""",
                [(checked_at, row["id"], cutoff) for row in stale],
            )
    return {
        "status": "ok",
        "stale_after_seconds": stale_after_seconds,
        "marked_offline": [dict(row) for row in stale],
        "count": len(stale),
    }
