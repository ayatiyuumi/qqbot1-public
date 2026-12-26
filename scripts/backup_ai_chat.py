# -*- coding: utf-8 -*-
"""CLI: python scripts/backup_ai_chat.py [--images] [--keep N]"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.bot_core.backup_store import make_backup, restore_hint  # noqa: E402


def main() -> None:
    p = argparse.ArgumentParser(description="Backup ai_chat.db")
    p.add_argument("--images", action="store_true", help="also copy sticker images")
    p.add_argument("--keep", type=int, default=None)
    args = p.parse_args()
    dest = make_backup(keep=args.keep, include_images=args.images)
    print(dest)
    print(restore_hint())


if __name__ == "__main__":
    main()
