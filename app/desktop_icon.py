"""Regenerate the approved realistic desktop icons and web favicon."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

try:
    from PIL import Image
except ImportError as exc:  # Icon generation is optional at runtime.
    Image = None


def ensure_desktop_icons(repository_root: Path) -> tuple[Path, Path, Path]:
    """Generate all four canonical icons and keep the MonkeyBot web favicon current."""
    root = Path(repository_root).resolve()
    source_root = Path(__file__).resolve().parents[1]
    generator = root / "scripts" / "generate_universe_icons.py"
    generation_root = root
    if not generator.is_file():
        # Test callers may pass a temporary repository root. Generate in the
        # installed package checkout, then copy the real binary artifacts.
        generator = source_root / "scripts" / "generate_universe_icons.py"
        generation_root = source_root
    if not generator.is_file():
        raise FileNotFoundError("The four-Universe icon generator is missing.")
    subprocess.run([sys.executable, str(generator)], cwd=generation_root, check=True, timeout=60)
    generated_icons = generation_root / "assets" / "icons"
    icons = root / "assets" / "icons"
    icons.mkdir(parents=True, exist_ok=True)
    if generated_icons.resolve() != icons.resolve():
        for name in ("ant_legion_universe", "monkeybot_desktop", "monkey_multiplayer", "monkey_emulator"):
            for suffix in (".png", ".ico"):
                source = generated_icons / (name + suffix)
                if source.is_file():
                    shutil.copy2(source, icons / source.name)
    ico_path = icons / "monkeybot_desktop.ico"
    png_path = icons / "monkeybot_desktop.png"
    favicon_path = root / "app" / "static" / "favicon.png"
    if not ico_path.is_file() or not png_path.is_file():
        raise RuntimeError("The four-Universe icon generator did not create the MonkeyBot assets.")
    favicon_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(png_path) as source:
        favicon = source.convert("RGBA").resize((256, 256), Image.Resampling.LANCZOS)
        favicon.save(favicon_path, format="PNG", optimize=True)
    return ico_path, png_path, favicon_path
