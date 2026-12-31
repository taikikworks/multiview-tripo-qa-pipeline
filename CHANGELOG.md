# Changelog

All notable changes to this project are documented in this file.

## [0.2.0] - 2026-12-31

### Added
- **Installable Python Package & Unified CLI (`multiview-qa`)** via `pyproject.toml`:
  - `multiview-qa inspect <model.glb|obj|fbx> --preset unity` — Pure-Python GLB/OBJ + optional Blender `bmesh`/`BVHTree` quantitative mesh QA inspector.
  - `multiview-qa check-views <dir> --preset humanoid` — Deterministic multi-view orthographic image QA (resolution, white background, cropping, height/ground drift, optional bilateral Mirror IoU, duplicate detection, floating debris connected components).
  - `multiview-qa risk "<subject>"` — Pre-generation failure risk classifier to catch thin-plate/hinged geometries before billing.
  - `multiview-qa report` — Standalone HTML QA dashboard generator with KPI bars, check tables, visual diagnostics gallery, and `<model-viewer>` 3D preview.
  - `multiview-qa presets` — Category and engine presets (`presets/*.yaml`: `humanoid`, `quadruped`, `dinosaur`, `hard_surface`, `unity`, `unreal`, `mobile`).
- **Deterministic Consensus QA Gate (`src/multiview_qa/qa/gate.py`, `scripts/qa_gate.py`)**:
  - Encodes 3/3 and 3+1 unanimous consensus, missing critic detection, retry/credit budget enforcement, blind image anonymization staging, and explicit separation of `PASS` vs `HUMAN_APPROVED` / `ESCALATED` / `BUDGET_EXCEEDED`.
- **Offline Examples & Automated Testing**:
  - API-key-free `examples/sample_views/` and watertight `examples/sample_asset.glb`.
  - Automated test suite under `tests/` (`unittest` & `pytest` compatible) and GitHub Actions CI (`.github/workflows/ci.yml`).
- **Repository Governance**: `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, `ROADMAP.md`.

### Fixed
- **`scripts/tripo_multiview_runner.py` (P0/P1 Reliability)**:
  - Supports both numbered (`01_front.png`) and plain (`front.png`) view naming.
  - Creates and verifies writable output directory BEFORE spending API credits.
  - Pre-validates input images (corruption, format, min resolution, strict 4-view option).
  - Immediately persists `task_id` to `<out_glb>.state.json` and adds `--resume` / `--task-id` recovery plus double-billing guards on uncertain `POST /task` timeouts or existing state files.
  - Fixes `--balance-only` to run without `--input-dir` / `--out-glb`.
  - Adds `--dry-run`, `--validate-only`, `--max-credits`, `--max-retries`, `--timeout`, `--output-json`, exponential backoff retries on 429/5xx, atomic `.part` GLB header verification, `.env` auto-loading, and secret/signed-URL masking.
  - Fixes model fallback chain via `--model auto`.
- **`scripts/blender_postprocess_template.py` (P0/P1 Direct QA & Bake Integrity)**:
  - Performs empty-scene **direct re-import QA** on BOTH Static FBX and GLB *before* any external PBR material reconstruction (`Preview/fbx_direct_import.png`, `Preview/glb_direct_import.png`, `Preview/pbr_reconstructed.png`, `Preview/material_comparison.png`).
  - Replaces alpha-dependent UV padding mask with exact low-poly UV triangle rasterization, plus UV overlap, UV layout, bake ray-miss (`bake_error_map.png`), normal visualization, and wireframe previews.
  - Writes `Preview/reimport_qa_report.json` with explicit `PASS`/`WARN`/`FAIL` verdict and non-zero exit code on `FAIL`.
  - Supports multi-material and no-texture (`--no-texture`) GLBs, skips Decimate when already under budget, adds configurable weld distance + over-weld collapse detection, bounded pinhole fill, OpenGL/DirectX normal switching, explicit CPU/GPU device selection, and configurable CoatMask strategy.

## [0.1.0] - 2026-12-31

### Added
- Initial public release with Multi-View -> Tripo3D v3.1 -> Blender 5.2+ agent skill, 3 independent read-only critic definitions, standalone runner/renderer/post-processor scripts, and 4-asset empirical showcase.
