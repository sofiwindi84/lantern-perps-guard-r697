"""Sandbox entrypoint for predicted-perps-week-01.

The make.fun grader runs this offline (no network, no secrets). Its one
job is to copy the signed PREDICTED.json bind receipt from the repo root
(/bot) to /output/PREDICTED.json, byte for byte. The live trading bot
is bot.py, which runs on the entrant's own machine during the race.
"""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        shutil.copyfile(bot_dir / "PREDICTED.json",
                        output_dir / "PREDICTED.json")
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {bot_dir}: {exc}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
