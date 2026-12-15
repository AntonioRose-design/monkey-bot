# Vendored Monkey Emulator runtime

The `engine/` Python package is vendored from the private
`monkey1923/monkey-emulator` repository at commit
`7f8da4afec5d55f6e03d943082b50e62f09eb3ef`.

MonkeyBot runs this local copy through `runner.py`. Runtime startup does not
download source archives from GitHub, install Python packages from a private
repository, or require repository access at application launch.

The runtime retains strict readiness checks: QEMU, a verified Android x86_64
base disk, ADB, successful Android boot, and foreground verification of
`com.global.antgame` are required before claiming a verified game runtime.
