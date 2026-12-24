# MonkeyBot on Linux

Version source of truth: `APP_VERSION` in `app/version.py`. Every Linux
artifact name below is derived from it at build time; no Linux script
hard-codes a version.

## Install options

1. **Tarball (any distro, per-user, no sudo)** — download
   `monkeybot-<version>-linux-x86_64.tar.gz` from the Linux release
   workflow artifacts (or build it, below), then:

   ```sh
   tar -xzf monkeybot-<version>-linux-x86_64.tar.gz
   cd monkeybot-<version>
   ./install.sh        # ~/.local/share/monkeybot/app + menu entries + icons
   monkeybot           # first launch creates the venv and installs deps
   ./uninstall.sh      # removes the install; --purge also deletes data/venv
   ```

2. **.deb (Debian/Ubuntu)** — `sudo apt install ./monkeybot_<version>_amd64.deb`.
   Installs the payload to `/opt/monkeybot`, a `monkeybot` command, menu
   entries, and hicolor theme icons. First launch creates a per-user venv
   under `~/.local/share/monkeybot` (the payload itself stays read-only).

3. **AppImage** — built when `appimagetool` is on PATH at build time:
   `MonkeyBot-<version>-x86_64.AppImage`. Same first-launch venv behavior.

4. **Source checkout (Debian/Ubuntu/Crostini)** — `./install_linux.sh`
   installs system packages (adb, tesseract), creates `.venv` with
   runtime dependencies only, generates icons, and registers the three
   desktop entries. Requires Python >= 3.11.

System prerequisites for the tarball/AppImage paths: `python3 >= 3.11`
with venv support, `adb`, and `tesseract-ocr` on PATH.

## Building the artifacts

```sh
bash packaging/linux/build_linux_release.sh
# dist/monkeybot-<version>-linux-x86_64.tar.gz
# dist/monkeybot_<version>_amd64.deb          (needs dpkg-deb)
# dist/MonkeyBot-<version>-x86_64.AppImage    (needs appimagetool)
# dist/SHA256SUMS
```

CI (`.github/workflows/linux-release.yml`) builds the tarball and .deb on
Ubuntu for every Linux-packaging PR, on manual dispatch, and on `v*` tags;
it validates the desktop entries with `desktop-file-validate`, verifies
the checksums, and uploads the artifacts. Nothing is published to a
GitHub Release automatically — attaching artifacts to a release stays a
human decision, and the builds are unsigned.
