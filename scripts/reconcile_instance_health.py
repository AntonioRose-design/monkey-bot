"""Run stale-instance reconciliation from cron or another scheduler.

Example: python scripts/reconcile_instance_health.py --stale-after-seconds 300
"""
import argparse
import json

from app.maintenance import reconcile_stale_instances


def main():
    parser = argparse.ArgumentParser(description="Mark instances with stale heartbeats offline.")
    parser.add_argument(
        "--stale-after-seconds",
        type=int,
        default=300,
        help="Heartbeat silence threshold in seconds (30–86400; default: 300).",
    )
    args = parser.parse_args()
    try:
        result = reconcile_stale_instances(args.stale_after_seconds)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
