# Vendored Monkey Emulator runtime

The `engine/` Python package is vendored from the private
`monkey1923/monkey-emulator` repository at commit
`8a850d1282c83a39a633f4b83ac5bd55f5d78f93`.

MonkeyBot runs this local copy through `runner.py`. Runtime startup does not
download source archives from GitHub, install Python packages from a private
repository, or require repository access at application launch.

The bundled runtime now includes local Ant Legion base/split APK extraction, XAPK import, versionCode-based update detection, HTTPS SHA-256-pinned feeds, cross-process update locking, and rollback-safe shared-image updates.

The runtime retains strict readiness checks: QEMU, a verified Android x86_64
base disk, ADB, successful Android boot, and foreground verification of
`com.global.antgame` are required before claiming a verified game runtime.
