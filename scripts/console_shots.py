"""Render every console scenario to SVG (and PNG on macOS) for a human to look at.

usage: python scripts/console_shots.py OUT_DIR"""
import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.tui_scenarios import console_scenario  # noqa: E402

SIZES = [(116, 28), (80, 24)]


async def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for tab in ("chat", "setup", "settings"):
        for width, height in SIZES:
            app = console_scenario(tab)
            async with app.run_test(size=(width, height)) as pilot:
                await pilot.pause(0.3)
                app.save_screenshot(f"{tab}-{width}x{height}.svg", path=str(out))
    if shutil.which("qlmanage"):
        svgs = [str(p) for p in out.glob("*.svg")]
        subprocess.run(["qlmanage", "-t", "-s", "1800", "-o", str(out), *svgs], capture_output=True)
    print(f"wrote {len(list(out.iterdir()))} files to {out}")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
