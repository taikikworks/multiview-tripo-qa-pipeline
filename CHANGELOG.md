# Changelog

All notable changes to this project are documented in this file.

## [0.5.0] - 2026-12-31

### Added
- **7-Category Empirical Benchmark & Condition A–E Ablation Study**:
  - Added 3 end-to-end live Tripo3D v3.1 + Blender 5.2+ showcase assets across new categories: **Mid-Century Oak Armchair** (`furniture`), **Viking Bearded Battle Axe** (`weapon`), and **Red Shiba Inu** (`quadruped` with 21-bone auto-rigged Rest vs Action pose verification, `-0.74%` volume delta). All 3/3 passed Tripo3D Attempt 1 (`4/4` unanimous) after Phase 2 caught defects prior to billing (`180` total credits).
  - Published `benchmarks/empirical_ablation_v05.json` and `benchmarks/BENCHMARK_REPORT.md` documenting 14 real observed pipeline gate snapshots across Conditions A–E (`F1: 0.000 -> 0.667 -> 0.875 -> 1.000`, reducing Tripo3D credits per good pass by `-40%` vs No QA and `-33%` vs 1-Agent).
  - Added `tests/test_empirical_benchmark.py` verifying dataset schema, showcase asset presence, and exact recomputation parity with `evaluate_ablation_experiment()`.

### Fixed
- **`scripts/blender_postprocess_template.py` (Real Dogfooding Fixes Caught by Phase 5 QA)**:
  - Fixed FBX direct re-import rendering white albedo by linking `T_<Name>_Albedo.png` directly to `Principled BSDF -> Base Color` (removing the intermediate `ShaderNodeMix` AO node that Blender's FBX exporter cannot serialize). Verified full-color FBX/GLB/External-PBR parity across all 3 new showcase assets.
  - Fixed `dilate_uv_padding_fast()` to fill remaining unreached UV gutter pixels with mean valid texture color (or neutral flat tangent normal `(0.5, 0.5, 1.0)` for Normal maps), preventing black mipmap bleed and resolving false `near_black_ratio` failures in `multiview-qa check-textures`.

## [0.4.0] - 2026-12-31

### Added
- **Part-Split Generation & Blender Automated Assembly QA**:
  - `src/multiview_qa/part_split.py` + `multiview-qa plan-parts "<subject>"` recommending part-split assembly for high-risk thin-plate/articulated assets.
  - Declarative assembly manifests under `presets/part_split/` (`laptop_assembly.yaml`, `weapon_assembly.yaml`).
  - `scripts/blender_assemble_parts.py`: Blender 5.2+ automated sub-part assembler with parent-child floating-gap detection, AABB interpenetration check, 4-view assembly preview, and `Preview/assembly_qa_report.json`.
- **Complete 16-Preset Library & 10-Critic Roster**:
  - Added 9 remaining presets (`insect`, `bird`, `fish`, `weapon`, `furniture`, `vehicle`, `architecture`, `godot`, `web`).
  - Added 3 remaining specialist critics (`anatomy-critic.md`, `mechanical-critic.md`, `game-ready-critic.md`) wired into `consensus.select_specialists`.
- **Multi-Vendor Critic Adapter & Provider Registry**:
  - `src/multiview_qa/qa/multi_model.py`: Unified Gemini / OpenAI / Anthropic / Mock blind panel runner feeding directly into `evaluate_cross_model_panel`.
  - `src/multiview_qa/providers/registry.py` & `meshy.py` + `multiview-qa providers` CLI command.
- **OSS Community & Governance**:
  - `CITATION.cff`, `ASSETS.md`, `docs/troubleshooting.md`, `.github/ISSUE_TEMPLATE/{bug_report,feature_request}.md`, `.github/PULL_REQUEST_TEMPLATE.md`.

## [0.3.0] - 2026-12-31

### Added
- **Deep Mesh Comparison & Texture QA (`multiview-qa compare` / `check-textures`)**:
  - `src/multiview_qa/qa/compare.py`: Bidirectional Hausdorff / p95 / RMS surface deviation, 3-axis orthographic silhouette preservation IoU, and thin-geometry / sliver-triangle detection.
  - `src/multiview_qa/qa/texture.py`: Automated PBR map audit (resolution, power-of-two, flat-albedo / excessive-black detection, tangent-space normal vector length & negative-Z validation).
- **Specialist Critics & Cross-Model Consensus (`agents/` + `src/multiview_qa/qa/consensus.py`)**:
  - Added 4 specialist read-only critics: `topology-critic.md`, `texture-critic.md`, `rigging-critic.md`, `export-critic.md`.
  - Added category-aware specialist router (`select_specialists`), heterogeneous model panel analyzer (`evaluate_cross_model_panel`), and Condition A–F ablation experiment metrics evaluator (`evaluate_ablation_experiment`).
- **Reusable Blender 5.2+ Auto-Rigging, LOD0–LOD3 & Collision Generator (`scripts/blender_rig_and_lod.py`)**:
  - Bounding-box-fitted `humanoid` (18-bone), `quadruped` (21-bone), and `mechanical` (4-bone) templates with guaranteed 0 unassigned vertices, strict max-4 bone influence cap, Rest vs Action pose volume-preservation delta (%), LOD0–LOD3 chain with silhouette IoU tracking, convex hull `UCX_<Name>` collision proxy, and optional Unreal ORM texture packing.
- **Zero-API Synthetic Fault Injection Benchmark (`benchmarks/synthetic_fault_benchmark.py`, `multiview-qa benchmark-synthetic`)**:
  - Evaluates clean vs fault-injected meshes (open holes, loose vertices, degenerate faces, inverted winding, budget overflow) with TPR / FPR / F1 scoring (verified F1 = 1.000 in CI).
- **Pluggable 3D Generation Provider Layer (`src/multiview_qa/providers/`)**:
  - Abstract `MeshProvider` base class with `LocalMeshProvider` and `TripoProvider` implementations ready for future Meshy / Hunyuan3D / TRELLIS adapters.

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
