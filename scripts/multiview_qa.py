"""Standalone wrapper for multiview quantitative QA (works without pip install)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from multiview_qa.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["check-views", *sys.argv[1:]]))
