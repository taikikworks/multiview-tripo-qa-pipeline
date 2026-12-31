"""Compatibility CLI wrapper for multiview_qa.benchmarks.synthetic_fault_benchmark."""

from __future__ import annotations

import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parent.parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from multiview_qa.benchmarks.synthetic_fault_benchmark import (  # noqa: E402
    _build_icosphere_like_obj,
    main,
    run_synthetic_fault_benchmark,
)

__all__ = ["_build_icosphere_like_obj", "run_synthetic_fault_benchmark", "main"]

if __name__ == "__main__":
    raise SystemExit(main())
