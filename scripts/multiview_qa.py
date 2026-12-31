"""Standalone wrapper for multiview quantitative QA (works without pip install)."""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if Path(p or ".").resolve() != _SCRIPTS_DIR]
_SRC = _SCRIPTS_DIR.parent / "src"
if _SRC.is_dir():
    sys.path.insert(0, str(_SRC))

from multiview_qa.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(["check-views", *sys.argv[1:]]))
