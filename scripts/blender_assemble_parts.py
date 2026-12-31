"""Compatibility entrypoint for Blender 5.2+ Part-Split Automated Assembler.

Delegates to the packaged implementation at src/multiview_qa/blender/blender_assemble_parts.py
so existing `blender -b ... -P scripts/blender_assemble_parts.py -- ...` invocations continue to work.
"""

from __future__ import annotations

import runpy
from pathlib import Path

_TARGET = Path(__file__).resolve().parent.parent / "src" / "multiview_qa" / "blender" / "blender_assemble_parts.py"

if __name__ == "__main__":
    runpy.run_path(str(_TARGET), run_name="__main__")
