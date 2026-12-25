"""CLI for the single-purpose Ant Legion Android runtime."""
import argparse
import json
import sys
import time
import os
from engine import ant_legion_runtime as runtime
from engine import ghost_runtime
from engine.fleet_governor import FleetGovernor
from engine import bootstrap
from engine import android_runtime_agent


def main(argv=None):
    parser = argparse.ArgumentParser(prog="monkey-emu", description="Ant Legion single-purpose Android runtime")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("create")
    p.add_argument("name")
    p.add_argument("--adb-port", type=int, default=None, help="managed port; allocated at/above 16555 when omitted or in the external-emulator range")
    p.add_argument("--vnc-port", type=int)
    p.add_argument("--display", choices=("auto", "gtk", "sdl", "vnc", "none"), default="auto")

    p = sub.add_parser("clone")
    p.add_argument("instance_id")
    p.add_argument("name")
    p.add_argument("--adb-port", type=int, default=None)
    p.add_argument("--vnc-port", type=int)
    p.add_argument("--display", choices=("auto", "gtk", "sdl", "vnc", "none"))

    p = sub.add_parser("start")
    p.add_argument("instance_id")
    p.add_argument("--boot-timeout", type=int)
    p.add_argument("--no-launch", action="store_true")

    for command in ("stop", "verify", "delete"):
        p = sub.add_parser(command)
        p.add_argument("instance_id")

    p = sub.add_parser("android-runtime-status")
    p.add_argument("instance_id")
    p.add_argument("--watchdog", action="store_true",
                   help="relaunch Ant Legion if installed but not running")

    p = sub.add_parser("deploy-android-agent")
    p.add_argument("instance_id")
    p.add_argument("--watchdog", action="store_true",
                   help="enable the host-side ADB watchdog for Ant Legion")

    p = sub.add_parser("install-apk")
    p.add_argument("instance_id")
    p.add_argument("apk")

    p = sub.add_parser("extract-apk")
    p.add_argument("--serial")
    p.add_argument("--install", action="store_true", help="Install into the shared base and upgrade existing instances")

    p = sub.add_parser("check-update")
    p.add_argument("--serial")
    p.add_argument("--apply", action="store_true")
    p.add_argument("--vision-update-required", action="store_true")

    p = sub.add_parser("sync-game-update")
    p.add_argument("--serial")
    p.add_argument("--auto-update-enabled", choices=("true", "false"))
    p.add_argument("--apply", action="store_true")
    p.add_argument("--vision-update-required", action="store_true")
    p.add_argument("--update-url")
    p.add_argument("--update-sha256")
    p.add_argument("--update-version-code", type=int)
    p.add_argument("--update-version-name")

    p = sub.add_parser("tap")
    p.add_argument("instance_id")
    p.add_argument("x", type=int)
    p.add_argument("y", type=int)

    p = sub.add_parser("swipe")
    p.add_argument("instance_id")
    for name in ("x1", "y1", "x2", "y2"):
        p.add_argument(name, type=int)
    p.add_argument("--duration", type=int, default=300)

    p = sub.add_parser("key")
    p.add_argument("instance_id")
    p.add_argument("keycode", choices=("KEYCODE_HOME", "KEYCODE_BACK", "KEYCODE_ENTER", "KEYCODE_DEL", "KEYCODE_DPAD_UP", "KEYCODE_DPAD_DOWN", "KEYCODE_DPAD_LEFT", "KEYCODE_DPAD_RIGHT"))

    p = sub.add_parser("fetch-base-image")
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--import", dest="source_path")
    source.add_argument("--url")
    p.add_argument("--sha256")
    p.add_argument("--manifest-url")

    sub.add_parser("install-qemu")
    p = sub.add_parser("auto-provision-all")
    p.add_argument("--finalize", action="store_true", help="Deprecated compatibility flag; first-time installation is now unattended")
    p.add_argument("--stream-progress", action="store_true", help="Emit @@MONKEY_PROGRESS JSON lines for desktop progress UIs")
    p = sub.add_parser("smoke-test-host")
    p.add_argument("--skip-heartbeats", action="store_true")
    p.add_argument("--pretty", action="store_true")
    p = sub.add_parser("bootstrap")
    p.add_argument("--image")
    p.add_argument("--sha256")
    p.add_argument("--url")
    p.add_argument("--manifest-url")

    p = sub.add_parser("launch")
    p.add_argument("--name", default="MonkeyEmu-01")
    p.add_argument("--adb-port", type=int, default=None)
    p.add_argument("--vnc-port", type=int, default=5901)
    p.add_argument("--display", choices=("auto", "gtk", "sdl", "vnc", "none"), default="auto")
    p.add_argument("--boot-timeout", type=int, default=240)

    sub.add_parser("status")
    p = sub.add_parser("instance-manager-status")
    p = sub.add_parser("create-group")
    p.add_argument("name")
    p = sub.add_parser("set-group")
    p.add_argument("instance_id")
    p.add_argument("group")
    p = sub.add_parser("bind-network-namespace")
    p.add_argument("instance_id")
    p.add_argument("namespace")
    p.add_argument("network_ip")
    p = sub.add_parser("unbind-network-namespace")
    p.add_argument("instance_id")
    p = sub.add_parser("capture-frame")
    p.add_argument("instance_id")
    p.add_argument("--format", choices=("webp", "jpeg", "ppm"), default="webp")
    p.add_argument("--max-width", type=int, default=640)
    p = sub.add_parser("save-checkpoint")
    p.add_argument("instance_id")
    p.add_argument("--label", required=True)
    p = sub.add_parser("load-checkpoint")
    p.add_argument("instance_id")
    p.add_argument("label")
    p = sub.add_parser("list-checkpoints")
    p.add_argument("instance_id")
    p = sub.add_parser("fleet-governor")
    p.add_argument("--watch", action="store_true",
                   help="Continuously sample host CPU/RAM and pause/resume managed guests.")
    p.add_argument("--interval", type=int, default=20)
    p = sub.add_parser("snapshot")
    p.add_argument("instance_id")
    p.add_argument("--label", default="manual")
    p = sub.add_parser("snapshots")
    p.add_argument("instance_id")
    p = sub.add_parser("restore-snapshot")
    p.add_argument("instance_id")
    p.add_argument("snapshot_id")
    p = sub.add_parser("configure")
    p.add_argument("instance_id")
    p.add_argument("--eco-mode", choices=("true", "false"))
    p.add_argument("--eco-fps", type=int)
    p.add_argument("--mute-android-system", choices=("true", "false"))
    p.add_argument("--remember-window", choices=("true", "false"))
    p.add_argument("--window-geometry")
    p.add_argument("--display", choices=("auto", "gtk", "sdl", "vnc", "none"))
    sub.add_parser("setup-guide")
    args = parser.parse_args(argv)

    try:
        if args.command == "install-qemu":
            result = bootstrap.install_qemu()
        elif args.command == "auto-provision-all":
            callback = None
            if args.stream_progress:
                callback = lambda stage, percent, message: print(
                    "@@MONKEY_PROGRESS " + json.dumps({
                        "stage": stage, "progress": int(percent), "message": str(message)
                    }, separators=(",", ":")), flush=True
                )
            result = bootstrap.auto_provision_all(
                finalize=args.finalize, progress_callback=callback
            )
        elif args.command == "smoke-test-host":
            from engine.smoke_test_host import run_smoke_test
            result = run_smoke_test(check_heartbeats=not args.skip_heartbeats)
        elif args.command == "fetch-base-image":
            result = bootstrap.import_base(args.source_path, args.sha256) if args.source_path else bootstrap.fetch_base(args.url, args.sha256, manifest_url=args.manifest_url)
        elif args.command == "bootstrap":
            host = bootstrap.status()
            if not host["qemu"] or not host["qemu_img"]:
                host = bootstrap.install_qemu()
            if args.image:
                image = bootstrap.import_base(args.image, args.sha256)
            elif args.url:
                image = bootstrap.fetch_base(args.url, args.sha256, manifest_url=args.manifest_url if hasattr(args, "manifest_url") else None)
            else:
                image = bootstrap.status()
            result = {"host": host, "image": image}
        elif args.command == "launch":
            instances = runtime.list_instances()
            instance = next((x for x in instances if x.get("name") == args.name), None)
            if instance is None:
                instance = runtime.create(args.name, args.adb_port, args.vnc_port, args.display)
            if instance.get("running"):
                # APK provisioning may already have booted the guest. Reuse
                # that QEMU process instead of attempting to start it twice.
                boot = runtime.wait_for_boot(instance["id"], timeout=args.boot_timeout)
                if not boot.get("boot_verified"):
                    result = {**boot, "runtime_verified": False, "instance_controls_enabled": False}
                else:
                    game = runtime.launch_ant_legion(instance["id"])
                    current = runtime._find(instance["id"])
                    result = {
                        "id": instance["id"], "pid": instance.get("pid"),
                        "accelerator": runtime.host_accelerator()[0],
                        **boot, "game": game,
                        "runtime_verified": bool(current.get("runtime_verified")),
                        "instance_controls_enabled": bool(current.get("runtime_verified")),
                    }
            else:
                result = runtime.start(instance["id"], args.boot_timeout, True)
        elif args.command == "create":
            result = runtime.create(args.name, args.adb_port, args.vnc_port, args.display)
        elif args.command == "clone":
            result = runtime.clone(args.instance_id, args.name, args.adb_port, args.vnc_port, args.display)
        elif args.command == "start":
            result = runtime.start(args.instance_id, args.boot_timeout, not args.no_launch)
        elif args.command == "stop":
            result = runtime.stop(args.instance_id)
        elif args.command == "delete":
            result = runtime.delete(args.instance_id)
        elif args.command == "verify":
            boot = runtime.wait_for_boot(args.instance_id)
            game = runtime.launch_ant_legion(args.instance_id) if boot["boot_verified"] else {"verified": False, "reason": boot["reason"]}
            result = {"boot": boot, "game": game, "runtime_verified": bool(game.get("verified"))}
        elif args.command == "android-runtime-status":
            result = android_runtime_agent.probe_instance(args.instance_id, watchdog=args.watchdog)
        elif args.command == "deploy-android-agent":
            result = android_runtime_agent.probe_instance(args.instance_id, watchdog=args.watchdog)
            result["agent_deployed"] = bool(result.get("adb_connected"))
            result["deployment_mode"] = "host_adb_monitor"
            result["message"] = (
                "Android guest monitored over its local ADB transport; no Python package was installed in the guest."
                if result["agent_deployed"] else
                "ADB guest is not connected; the runtime agent was not started."
            )
        elif args.command == "status":
            result = runtime.status()
        elif args.command == "instance-manager-status":
            result = runtime.instance_manager_status()
        elif args.command == "create-group":
            result = runtime.create_group(args.name)
        elif args.command == "set-group":
            result = runtime.set_instance_group(args.instance_id, args.group)
        elif args.command == "bind-network-namespace":
            result = runtime.bind_network_namespace(
                args.instance_id, args.namespace, args.network_ip
            )
        elif args.command == "unbind-network-namespace":
            result = runtime.unbind_network_namespace(args.instance_id)
        elif args.command == "capture-frame":
            result = ghost_runtime.capture_frame(
                args.instance_id, output_format=args.format, max_width=args.max_width
            )
        elif args.command == "save-checkpoint":
            result = ghost_runtime.save_checkpoint(args.instance_id, args.label)
        elif args.command == "load-checkpoint":
            result = ghost_runtime.load_checkpoint(args.instance_id, args.label)
        elif args.command == "list-checkpoints":
            result = ghost_runtime.list_internal_checkpoints(args.instance_id)
        elif args.command == "fleet-governor":
            governor = FleetGovernor(interval_seconds=args.interval)
            if args.watch:
                if os.getenv("MONKEY_EMULATOR_AUTO_GOVERNOR", "").strip().lower() not in {"1", "true", "yes"}:
                    raise RuntimeError("Set MONKEY_EMULATOR_AUTO_GOVERNOR=1 before enabling governor watch mode.")
                print(json.dumps({"watching": True, "interval_seconds": args.interval}), flush=True)
                while True:
                    decision = governor.tick()
                    if decision.get("action") != "no_change":
                        print(json.dumps(decision), flush=True)
                    time.sleep(args.interval)
            result = governor.tick()
        elif args.command == "snapshot":
            result = runtime.snapshot_instance(args.instance_id, args.label)
        elif args.command == "snapshots":
            result = {"snapshots": runtime.instance_snapshots(args.instance_id)}
        elif args.command == "restore-snapshot":
            result = runtime.restore_instance_snapshot(args.instance_id, args.snapshot_id)
        elif args.command == "configure":
            result = runtime.update_instance_settings(
                args.instance_id,
                eco_mode=None if args.eco_mode is None else args.eco_mode == "true",
                eco_fps=args.eco_fps,
                mute_android_system=None if args.mute_android_system is None else args.mute_android_system == "true",
                remember_window=None if args.remember_window is None else args.remember_window == "true",
                window_geometry=args.window_geometry, display_mode=args.display,
            )
        elif args.command == "install-apk":
            result = runtime.install_apk(args.instance_id, args.apk)
        elif args.command == "extract-apk":
            result = runtime.extract_local_apk(args.serial)
            if args.install:
                report = runtime.check_game_update(args.serial)
                candidate = report.get("source") or {}
                is_newer_selected_source = (
                    bool(report.get("update_available"))
                    and candidate.get("serial") == result.get("source_serial")
                    and int(candidate.get("version_code", -1)) == int(result.get("version_code", -2))
                )
                if is_newer_selected_source:
                    result = {**result, "update": runtime.sync_game_update(
                        source_serial=args.serial, apply=True
                    )}
                else:
                    result = {**result, "update": {
                        "applied": False,
                        "reason": "no_newer_verified_local_source",
                        "check": report,
                    }}
        elif args.command == "check-update":
            if args.apply or args.vision_update_required:
                result = runtime.sync_game_update(
                    source_serial=args.serial, apply=args.apply,
                    vision_update_required=args.vision_update_required,
                )
            else:
                result = runtime.check_game_update(args.serial)
        elif args.command == "sync-game-update":
            result = runtime.sync_game_update(
                source_serial=args.serial,
                auto_update_enabled=(None if args.auto_update_enabled is None else args.auto_update_enabled == "true"),
                update_url=args.update_url,
                update_sha256=args.update_sha256,
                update_version_code=args.update_version_code,
                update_version_name=args.update_version_name,
                apply=args.apply,
                vision_update_required=args.vision_update_required,
            )
        elif args.command in ("tap", "swipe", "key"):
            item = runtime._find(args.instance_id)
            serial = f"127.0.0.1:{item['adb_port']}"
            if args.command == "tap":
                if min(args.x, args.y) < 0 or args.x >= runtime.WIDTH or args.y >= runtime.HEIGHT:
                    raise ValueError("Tap coordinates must be inside the 540x960 guest display")
                call = runtime._adb(serial, "shell", "input", "tap", str(args.x), str(args.y))
            elif args.command == "swipe":
                if min(args.x1, args.y1, args.x2, args.y2) < 0 or max(args.x1, args.x2) >= runtime.WIDTH or max(args.y1, args.y2) >= runtime.HEIGHT or not 50 <= args.duration <= 5000:
                    raise ValueError("Swipe coordinates or duration are outside the supported display bounds")
                call = runtime._adb(serial, "shell", "input", "swipe", str(args.x1), str(args.y1), str(args.x2), str(args.y2), str(args.duration))
            else:
                call = runtime._adb(serial, "shell", "input", "keyevent", args.keycode)
            if call.returncode:
                raise RuntimeError((call.stderr or call.stdout or "ADB input failed")[:300])
            result = {"id": args.instance_id, "input": args.command, "sent": True}
        else:
            result = {"steps": [
                "Install QEMU, qemu-img and Android platform-tools (ADB).",
                "Windows: install/enable the WHPX optional feature. Linux/ChromeOS: grant access to /dev/kvm when available; TCG remains the fallback.",
                "Set MONKEY_EMULATOR_BASE_IMAGE to a legally obtained bootable Android x86_64 QCOW2 image and MONKEY_EMULATOR_BASE_SHA256 to its SHA-256.",
                "Install Ant Legion only from the official Google Play Store inside the guest (manual sign-in); package id com.global.antgame. No APK pull/transfer/sideload.",
                "Display: auto selects SDL on Windows, GTK on Linux desktop, and VNC/headless where configured. VNC binds to 127.0.0.1 only.",
                "Use monkey-emu create NAME (managed ADB port is allocated at/above 16555), then monkey-emu start ID.",
                "Start reports Boot Verified only after ADB, sys.boot_completed=1 and Android package service readiness; runtime_verified additionally requires Ant Legion foreground confirmation."
            ]}
        print(json.dumps(result, indent=2))
        if args.command == "smoke-test-host" and not result.get("ok"):
            return 2
        return 0
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
