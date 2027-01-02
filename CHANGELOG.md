# Changelog

All notable changes to this project are documented in this file.

## [0.5.11] - 2027-01-02

### Fixed
- **Distant Export Precision & Mandatory Pre-Publish GLB/FBX Re-Import QA (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added `split_float32_translation()` decomposing each part's float64 target placement `(wx, wy, gz)` into a `node_f32` coordinate that is exact in IEEE-754 float32 *and* exact under FBX's `100.0` cm scaling (eliminating 1-ULP FBX round-trip drift) plus a small float64 residual applied to a temporary export mesh copy (`ob.data.copy()`, restored and cleaned up in `finally`). Preserves exact parent-child gaps (`7.900 mm` at `0 m` / `±4,096 m`, `7.999 mm` at `150 m`) within `0.001 mm` in both exported GLB and FBX files.
  - Added isolated pre-publish re-import QA (`_verify_exported_assembly_reimport()`) that reloads *both* staged `GLB` and staged `FBX` into clean empty Blender scenes before `commit_staged_outputs()`, multiplies local vertices by hierarchy transforms in Python `float64` (`extract_world_mesh_f64()`), and re-verifies part presence, positive-area geometry, UV layer counts, world bounds, grounding, and exact parent-child BVH surface distances against pre-export references.
  - Any single-format export anomaly (including synthetic `gltf`-only or `fbx`-only fault injection) fails closed (`verdict="FAIL"`, exit `2`, `outputs=null`, `export_precision_mismatch` naming format and part ID) while preserving pre-existing GLB, FBX, and 4-view PNG outputs byte-for-byte. Records additive `export_reimport_qa` metrics in `Preview/assembly_qa_report.json`.
  - *Note on runtime rendering:* Preserving float64-equivalent placement precision inside exported GLB/FBX files is distinct from downstream game-engine float32 vertex-shader rendering precision at extreme world coordinates.
- **Pre-Join UV Layer Union Limit Checked Before Early Return (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added `compute_required_uv_layers()` and moved the `required_count > BLENDER_MAX_UV_LAYERS` (`8`) check *before* `_unify_imported_uv_layers()` returns early when active UV names match at index 0.
  - Joining meshes that share index-0 `"Shared"` while carrying 9 distinct UV layers in union (`same9.fbx`) now fails pre-export with `uv_layer_limit_exceeded` (exit `2`, existing outputs preserved), while 8-layer unions (`same8.fbx`, `different8.fbx`) continue to pass with all 8 UV layers intact across GLB and FBX re-imports.
  - *Note on limit scope:* The 8-layer ceiling enforces Blender's re-import compatibility limit (rather than the general glTF 2.0 specification limit) so exported meshes never silently lose UV channels on round-trip.
- **Scale- & Aspect-Invariant 4-View Preview Camera Framing & Clip Range (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added `compute_preview_camera_framing()` projecting all 8 corners of the post-grounding AABB into each view's orthonormal camera basis (`front`, `side`, `top`, `hero`) to compute exact `ortho_scale`, perspective `distance` (with `fill=0.88`), and per-view `clip_start` / `clip_end` (`0 < clip_start < min_depth`, `max_depth < clip_end`).
  - Fixes perspective edge clipping on `cube1` / `cube80` and `clip_end = 1000 m` disappearance on `cube800` while maintaining uniform ~11–14 px margins across `cube1`, `cube80`, `cube800`, `tall`, and `wide` assets.
- **Quote-Aware Inline YAML Comment Stripping in Zero-Dependency Fallback Parser (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added `strip_yaml_inline_comment()`, `parse_yaml_scalar()`, and `parse_simple_yaml()` (also selectable explicitly via `load_manifest(..., use_simple_parser=True)`) that strip `# ...` comments outside single/double quotes (handling `''` and `\` escapes) before splitting keys and scalars.
  - Matches PyYAML for `reproject_uv: false  # preserve UV` (`False`), `true # unwrap` (`True`), quoted paths containing `#` (`'panel #1.obj' # file`), and rejects quoted/unspaced/numeric non-booleans (`"false" # invalid`, `'false' # invalid`, `false#literal`, `0 # invalid`) with exit `2` and existing output preservation.

### Added
- Added formal regression & property-based test suite `tests/test_v0511_fixes.py` (14 tests: 10 pure-Python invariant tests runnable without Blender + 4 Blender 5.2+ end-to-end tests covering distant GLB/FBX round-trips, single-format fault injection, UV 8/9 union limits, multi-scale preview framing, and simple YAML inline comment parsing).
- Expanded `.github/workflows/ci.yml` `dist-out-of-tree` assertions for wheel and sdist installs (Blender-free) to verify `split_float32_translation()`, `compute_required_uv_layers()`, `compute_preview_camera_framing()`, and `parse_simple_yaml()`.

## [0.5.10] - 2027-01-02

### Fixed
- **Order-Independent Float64 Part Offsets for Contact QA & Export (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added `compute_order_independent_frame()`, `apply_float64_offset()`, and `aabb_from_vertices_and_triangles()` while keeping `compute_local_assembly_frame()` backward-compatible.
  - `blender_assemble_parts.py` now keeps each part rotated in local coordinates and adds `location_m` offsets (shifted by the order-independent per-axis `(min + max) / 2` origin) and shared grounding shift purely in Python `float64` for AABBs, BVHs, and contact QA—never truncating distant placements through Blender `float32` vertices. Exported GLB/FBX apply exact world XY and grounded Z once via node transforms (restored in `finally`).
  - Across all 6 permutations of 3 parts (`base`, `child`, unrelated `ref`), `20 m` / `8.0000 mm` passes (`exit=0`) and `50 m` / `8.0030 mm` fails (`exit=2`, `floating_part` on `child`) with exact `0.008000 m` / `0.008003 m` gaps and exported centers within `0.001 mm`.
- **Distinct Active UV Layer Unification on Multi-Object Mesh Join (`blender/blender_assemble_parts.py`):**
  - Before `bpy.ops.object.join()`, `import_required_mesh()` checks whether all imported meshes already share the same active UV layer at index 0. When active UV layer names differ (e.g., `NamedA` vs `NamedB`) or an object's active UV is not at index 0, prepends a collision-free unified output UV layer at index 0 (`active` and `active_render`) copied per loop from each object's active UV while retaining all original named UV layers, seams, out-of-`[0,1]` coordinates, and material `ShaderNodeUVMap` references.
  - Fails pre-export with `uv_layer_limit_exceeded` if unifying distinct layers would exceed Blender's 8-UV-layer limit. Both `active` and first (`uv_layers[0]`) channels now match input corner UVs across GLB and FBX.
- **6-Permutation-Invariant Imported Triangle Area Check (`qa/assembly.py`):**
  - Refactored `imported_triangle_has_area()` to evaluate all 3 vertices as origin (`(a, b, c)`, `(b, c, a)`, `(c, a, b)`) with symmetric edge-error bounds via `_imported_triangle_has_area_from_origin()`.
  - All 6 vertex permutations of thin valid triangles (`0.0015 mm²`) pass (`1` triangle) and all 6 permutations of diagonal collinear 3-point faces fail (`0` triangles, `degenerate_mesh`) without altering mesh vertex order or normals.
- **Strict Boolean Validation for `reproject_uv` (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added strict `type(part["reproject_uv"]) is bool` validation in `validate_manifest_parts()` (distinguishing omitted vs `null` and rejecting `"false"`, `"0"`, `"true"`, `""`, `0`, `1`, `null`, `[]`, `{}` in both JSON and YAML pre-flight with exit code `2`, `outputs=null`, and byte-for-byte protection of existing outputs).
  - Updated `create_part_object()` to re-project external meshes only when `force_reproject_uv is True or part.get("reproject_uv", False) is True`.

### Added
- Added formal regression and property-based test suite `tests/test_v0510_fixes.py` covering all 6 part-order permutations, two distant parent-child pairs with negative coordinates & rotation, distinct/colliding/2nd-active/UV-less/limit-exceeding UV layer joins, all 6 vertex permutations of thin valid/collinear/duplicate triangles, and strict boolean `reproject_uv` validation in JSON & YAML with byte-level output protection.
- Expanded `.github/workflows/ci.yml` `dist-out-of-tree` assertions (Blender-free) for wheel and sdist installs to verify order-independent frames, 6-permutation `imported_triangle_has_area()`, and strict `reproject_uv` rejection.

## [0.5.9] - 2027-01-02

### Fixed
- **Float32-Aware Imported Degenerate Triangle Exclusion (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added `imported_triangle_has_area()` propagating exact IEEE-754 float32 half-ULP bounds into triangle cross-product components while preserving generic float64 `_triangle_has_positive_area()` and `build_mesh_bvh(ignore_degenerate=False)`.
  - `_bmesh_face_has_positive_area()` now uses `imported_triangle_has_area()` for both triangles and polygon candidate triangles: diagonal collinear bridges (`diagonal.obj`, float32 area `~4.25e-7 mm²`) are excluded so floating parts fail at exact `40.000 mm` (`13` triangles, `FAIL`, exit `2`), pure diagonal lines (`line_only.obj`) fail as `degenerate_mesh` (`0` triangles), and valid tiny triangles (`0.1 mm × 0.001 mm`) and quads remain preserved.
- **External Mesh UV Preservation by Default (`blender/blender_assemble_parts.py`):**
  - `import_required_mesh()` now inspects UV layers per object *before* joining, preserving all existing UV layers, active selection, seams, materials, shading, and per-loop UVs (including overlapping or out-of-`[0,1]` coordinates) while Smart-projecting ONLY UV-less imported objects (matching active UV layer names on mixed-UV imports).
  - `create_part_object()` preserves imported UVs by default (opt-in re-projection only via `reproject_uv: true` / `force_reproject_uv=True`) and uses `try/finally` to guarantee `OBJECT` mode restoration; procedural parts retain automatic Smart UV projection.
- **Translation-Invariant Contact Precision via Shared Float64 Local Anchor Frame (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added `compute_local_assembly_frame()` shifting all part `location_m` values by a common float64 anchor (without mutating input manifests) before building Blender float32 vertices so `8.0 mm` boundary gaps remain exact at `0 m`, `20 m`, and `50 m` (`8.0000 mm` `PASS`, `7.9000 mm` `PASS`, `8.1000 mm` `FAIL`).
  - GLB and FBX exports restore the common XY world translation via node transforms (keeping Z grounded and restoring local transforms in `finally` before preview rendering), keeping re-imported part X centers within `0.01 mm` of design coordinates.
- **Single Canonical Publish Lock & Fail-Closed Lock Denial (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Removed the `PermissionError` fallback from `<target_dir.parent>/.<target_dir.name>.multiview_qa_publish.lock` to `<target_dir>/.multiview_qa_publish.lock` in `output_commit_lock()`; added `OutputCommitLockError` and `OutputCommitLockDeniedError(OutputCommitLockError, PermissionError)` (plus `OutputCommitLockTimeoutError`).
  - Any process unable to open or acquire the canonical lock (or explicit shared `lock_path`) aborts before any backup or file write (`0` writes).
  - In `blender_assemble_parts.py`, all standalone failure report writes also acquire the same lock; lock acquisition failures are cleanly separated from post-lock commit failures, logging the reason to `stderr`, emitting `@@ASSEMBLY@@{"verdict": "FAIL", "report": null}`, exiting `2`, and leaving existing outputs and `assembly_qa_report.json` byte-for-byte untouched. Commit, rollback, and failure-report writes complete inside a single held lock.

### Added
- Added formal regression suite `tests/test_v059_fixes.py` covering float32 diagonal collinear vs. tiny valid/quad/scaled/rotated triangles, seam-split/mixed-UV/multi-UV-layer/UV-less external mesh UVs, 20 m/50 m/negative/Y-Z/rotated/swapped-order boundary contact precision & export centers, strict no-fallback lock denial, and Blender CLI lock denial/timeout preservation.
- Expanded `.github/workflows/ci.yml` `dist-out-of-tree` assertions for wheel and sdist installs (Blender-free) to verify `imported_triangle_has_area()`, `compute_local_assembly_frame()`, and `OutputCommitLockDeniedError` zero-write enforcement.

## [0.5.8] - 2027-01-02

### Fixed
- **Rotation-Invariant Zero-Area Face Pruning & Export Vertex Bound Consistency (`blender/blender_assemble_parts.py`):**
  - Added `prune_degenerate_mesh_geometry()` via `bmesh` (using the shared scale-invariant relative positive-area predicate `_triangle_has_positive_area()`) to remove zero-area degenerate faces and orphaned loose edges/vertices *before* baking `world` / placement rotations (and re-check after baking `world` transforms) while preserving UVs, materials, smooth shading, and customdata layers on valid faces.
  - Prevents 32-bit float rotation rounding from turning collinear zero-area faces into tiny nonzero triangles (`~8.53e-8 mm²`): rotated assemblies (`0°`, `17°`, `30°`, `45°`) keep exact `40 mm` `mesh_gap_m` (`FAIL`, exit `2`), rotated pure-line inputs (`line_17`) fail as `degenerate_mesh`, and exported GLB/FBX vertex bounds match effective QA dimensions (`20.0 mm`, `triangle_count = 1` on `with_outlier` instead of `1,200 mm`).
- **4-File Atomic Commit Including `Preview/assembly_qa_report.json` (`blender/blender_assemble_parts.py`):**
  - Staged the validated success `assembly_qa_report.json` alongside GLB, FBX, and `assembly_4view.png` inside a single `commit_staged_outputs()` transaction (keeping the 3-key `report["outputs"]` schema unchanged). If replacing the report fails, all pre-existing accepted `Models/` and `Preview/` files are rolled back byte-for-byte before recording the `FAIL` report (exit `2`, `outputs = null`, zero leftover `.bak` files).
- **Destination-Anchored Cross-Process Commit Lock Independent of `TEMP`/`TMP`/`TMPDIR` (`qa/assembly.py`):**
  - Updated `_resolve_commit_lock_path()` and `output_commit_lock()` to anchor the lock file directly to the destination path (`<target_dir.parent>/.<target_dir.name>.multiview_qa_publish.lock`, falling back to `<target_dir>/.multiview_qa_publish.lock` only if the parent directory is read-only) instead of `tempfile.gettempdir()`.
  - Independent processes using separate per-job `TEMP`/`TMP`/`TMPDIR` directories targeting the same output folder now serialize reliably on the exact same lock without polluting the destination directory.

### Added
- Added formal regression and property-based invariant test suite `tests/test_v058_fixes.py` covering 3D rotation & translation invariance across 25 orientations, every-stage failure rollback across 4-file commits, environment-independent lock path invariance & cross-process per-job `TEMP` serialization, rotated Blender gap/line checks, report-save failure rollback, and exported GLB/FBX vertex bound consistency.
- Expanded `.github/workflows/ci.yml` `dist-out-of-tree` assertions for wheel and sdist installs to verify destination-anchored lock path invariance across distinct `TEMP`/`TMP`/`TMPDIR` values.

## [0.5.7] - 2027-01-02

### Fixed
- **Zero-Area Degenerate Triangle Exclusion from Contact QA (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added `filter_positive_area_triangles()` and `build_mesh_bvh(..., ignore_degenerate=True)` using the dimensionless relative positive-area criterion (`|u × v|² > rel_eps² |u|² |v|²`), while keeping default `build_mesh_bvh(..., ignore_degenerate=False)` backward-compatible for generic collinear callers.
  - `blender_assemble_parts.py` now builds per-part contact BVHs and post-grounding AABBs strictly from positive-area triangles (emitting a diagnostic `degenerate_triangles_excluded` warning when stray zero-area faces are skipped). A floating part carrying an extra collinear bridge triangle (e.g., `gap_with_line.obj` at `40 mm`) is now accurately rejected with `mesh_gap_m = 0.04`, `verdict = "FAIL"`, exit code `2`, and zero output writes.
- **Unrecovered Backup Preservation on Double-Failure Rollback (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added `RollbackIncompleteError` carrying `original_error`, `rollback_failures`, and `preserved_backup_dir`.
  - `commit_staged_outputs()` now tracks only files actually replaced (`replaced_keys`) and newly created (`newly_created`). If restoring a replaced file fails via both `os.replace` and `shutil.copy2`, the unrecovered `.bak` copy is preserved on disk (never deleted by `finally` or `blender_assemble_parts.py` staging cleanup) and `RollbackIncompleteError` surfaces both the original commit failure and the backup path.
- **Serialized Concurrent Output Publication (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added stdlib-only cross-process + multi-thread `output_commit_lock()` (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX, paired with an in-process per-path thread lock; lock file stored outside destination directories so outputs stay clean) and `OutputCommitLockTimeoutError`.
  - `commit_staged_outputs()` automatically serializes overlapping writes to the same destination directory so concurrent publishers always leave a complete single version rather than mixed GLB/FBX/PNG files; `blender_assemble_parts.py` holds the destination lock across both 3-file publication and atomic `Preview/assembly_qa_report.json` updates.
- **Outward-Facing Winding Preservation for Mirrored Imported Meshes (`blender/blender_assemble_parts.py`):**
  - `import_required_mesh()` now detects negative-determinant world transforms (`world.to_3x3().determinant() < 0.0`, such as `scale: [-1, 1, 1]` on mirrored glTF nodes) and immediately reverses face winding via `bmesh.ops.reverse_faces()` after baking `m.data.transform(world)`. Mirrored parts retain exact dimensions (`110 mm`) and `0` inward-facing triangles across both exported GLB and FBX files.

### Added
- Added formal regression suite `tests/test_v057_fixes.py` covering zero-area bridge triangle contact filtering (pure-Python + Blender), double-failure rollback backup preservation, synchronized concurrent publication locking & timeout, and mirrored shared-mesh outward-normal preservation in GLB & FBX.
- Expanded `.github/workflows/ci.yml` `dist-out-of-tree` verification for wheel and sdist installs to assert zero-area triangle filtering and `RollbackIncompleteError` backup preservation.

## [0.5.6] - 2027-01-01

### Fixed
- **Shared-Mesh & Parent-Hierarchy Placement Preservation (`blender/blender_assemble_parts.py`):**
  - `import_required_mesh()` now snapshots each newly imported mesh object's `matrix_world.copy()` after `view_layer.update()`, decouples shared mesh datablocks (`if m.data.users > 1: m.data = m.data.copy()`), clears parent links before baking world transforms once into vertices, removes imported non-mesh parent empties, and joins only the newly imported meshes. Restores exact `110 mm` width across QA, GLB, and FBX for shared-mesh multi-node GLBs and rotated/translated parent hierarchies.
- **Accepted Artifact Protection on Geometry QA `FAIL` & Staged Atomic Commit (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Moved triangle counting, mesh area checks, parent-child contact checks, geometry checks, and final `verdict` evaluation *before* GLB/FBX export and preview rendering.
  - On `verdict="FAIL"`, writes the complete measured `Preview/assembly_qa_report.json` (retaining `part_count`, `total_triangles`, `dimensions_m`, `contacts`, `failures`) with `outputs={"glb": null, "fbx": null, "preview_sheet": null}` and exit code `2`, never touching or creating `Models/` or `Preview/assembly_4view.png`.
  - On `PASS` / `WARN`, exports all 3 artifacts into a same-filesystem staging directory, validates exporter return status and non-zero file sizes, and commits via `commit_staged_outputs()` with automatic backup/rollback on partial replacement failure.
- **Zero-Dimension Procedural Solids & Area-Zero Degenerate Mesh Rejection (`qa/assembly.py`, `part_split.py`, `blender/blender_assemble_parts.py`):**
  - Procedural parts (without an explicit `mesh`) now require all 3 `size_m` components to be finite and strictly `> 0`, rejecting `[0, 0, 0]` and single-axis zeros before generation while preserving small positive dimensions, `bevel_m=0`, zero QA tolerances, and signed rotations.
  - Added `validate_mesh_has_positive_area()` using the dimensionless relative cross-product test `|u × v|² > rel_eps² |u|² |v|²`; rejects empty and collinear area-zero meshes (e.g., `line.obj` -> `degenerate_mesh`) while accepting thin planar meshes with positive area (`flat.obj`) and keeping `build_mesh_bvh()` / `mesh_surface_distance()` measurable on collinear triangles.
- **Strict Generator Resolution (`qa/assembly.py`, `part_split.py`, `blender/blender_assemble_parts.py`):**
  - Added `SUPPORTED_GENERATORS = frozenset({"procedural_box", "procedural_cylinder"})` and `resolve_part_generator()`. Uses `procedural_box` only when `generator` is omitted; rejects typos (e.g., `procedural_cylindr`), empty/whitespace strings, `null`, booleans, numbers, lists, and dicts before mesh generation with part ID, field name, and value.

### Added
- Added formal regression suite `tests/test_v056_fixes.py` covering shared-mesh & rotated-parent GLB assembly, `commit_staged_outputs()` export-failure & mid-replace rollback, zero-dimension/degenerate-mesh rejection, and strict generator validation.
- Expanded `.github/workflows/ci.yml` `dist-out-of-tree` assertions for wheel and sdist installs to check strict generator validation, positive `size_m`, and degenerate vs. planar mesh area detection.

## [0.5.5] - 2027-01-01

### Fixed
- **Parent Cycle Detection (`qa/assembly.py`, `part_split.py`, `blender/blender_assemble_parts.py`):**
  - Added full graph cycle detection in `validate_manifest_parts()` starting from all declared part IDs (catching 2-node cycles like `hinge -> display_lid -> hinge` and multi-node cycles disconnected from roots like `arm -> pivot -> gear -> arm`), reporting exact cycle paths (`parent_cycle: ...`) before mesh generation while keeping forward references, multiple roots, and sibling convergence valid.
- **Strict External Mesh Validation & Artifact Protection (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Separated parts without a `mesh` key (procedural generation preserved) from parts specifying `mesh` (never falls back to procedural primitives even if `generator` is also present).
  - Pre-flight `validate_manifest_meshes()` resolves relative paths against the actual loaded manifest's parent directory and rejects missing files, directories, unreadable files, empty/non-string values, and unsupported extensions (`.glb`, `.gltf`, `.fbx`, `.obj` supported case-insensitively).
  - Blender importer exceptions, cancellations, and 0-mesh imports are captured as `mesh_import_failed` before export; pre-flight and import errors write `Preview/assembly_qa_report.json` (`verdict="FAIL"`, `part_count=0`, `contacts=[]`, `outputs={"glb": null, "fbx": null, "preview_sheet": null}`) with exit code `2` without deleting or overwriting existing `Models/` artifacts.
- **Strict Geometry QA Numeric Validation & RFC 8259 JSON Output (`qa/assembly.py`, `part_split.py`, `blender/blender_assemble_parts.py`):**
  - Added stdlib-only `validate_finite_number()`, `validate_qa_config()`, and `validate_manifest_numeric_fields()` shared identically across Python loaders, direct `evaluate_part_contact()` / `evaluate_assembly_geometry()` calls, and Blender's embedded Python.
  - Rejects `NaN`, `±inf` (numeric or string), booleans (before `float()` coercion), explicit `null` on tolerances, negative tolerances, and out-of-range `max_part_overlap_ratio` (`[0, 1]`), while preserving explicit `0`, ratio `1`, and signed negative `location_m` / `rotation_deg`.
  - Enforced `json.dumps(..., allow_nan=False)` across assembly QA reports and `@@ASSEMBLY@@` notifications (with strict-JSON fallback on serialization error).
- **Scale-Invariant Tiny-Triangle Surface Distance (`qa/assembly.py`):**
  - Replaced fixed-dimension `_GEOM_EPS = 1e-12` comparisons across `_point_triangle_dist_sq()`, `_segment_segment_dist_sq()`, and `_segment_triangle_intersects()` with dimensionless relative predicates (`|ab × ac|² <= rel_eps² |ab|² |ac|²`, `|d1 × d2|² <= rel_eps² |d1|² |d2|²`, `det² <= rel_eps² |d|² |e1|² |e2|²`) and exact endpoint projection for parallel segments.
  - Restores subdivision invariance (`0 mm` stays `0 mm`, `8 mm` stays `8 mm` after 4-way midpoint subdivision), exact tiny skew-edge distance (`0.4 mm`), and `PASS` (`8.0 mm`) on `0.9 mm` boundary boxes without relaxing any QA tolerance.

### Added
- Added formal regression suite `tests/test_v055_fixes.py` covering 2-node & disconnected 3-node cycles, external mesh path/format/import-failure protection, strict numeric validation & RFC 8259 `parse_constant` JSON checks, and subdivision-invariant tiny-triangle/skew-edge/boundary-box distance precision.
- Expanded `.github/workflows/ci.yml` `dist-out-of-tree` verification for wheel and sdist installs to assert cycle detection, mesh validation, numeric validation, and subdivision invariance.

## [0.5.4] - 2027-01-01

### Fixed
- **Cross-Process & Multi-Thread `GateSession` State Serialization (`qa/gate.py`, `scripts/qa_gate.py`):**
  - Added cross-platform exclusive locking (`state_file_lock`) on a fixed sibling `.lock` file (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX, paired with an in-process per-path thread lock; zero new runtime dependencies).
  - Serialized `__init__`, `evaluate_and_record_phase3()`, `record_evaluation()`, and `record_human_decision()` through a single locked read -> `_validate_persisted_state()` -> compute -> unique-temp-file atomic `os.replace()` transaction so pre-opened sessions, independent processes, and concurrent threads never overwrite each other's charges, `accounted_task_ids`, history, human decisions, or stricter `max_credits`.
  - Updated `remaining_budget()` and `can_afford()` to refresh from the latest persisted state under lock, prevented `base_spent_override` from rewinding cumulative spend, and guarded direct `save()` calls with SHA-256 fingerprint checks (`ConcurrentStateModificationError`) plus lock timeout errors (`StateLockTimeoutError` -> CLI `STATE_LOCK_TIMEOUT`, exit `2`).
- **Exact Triangle-Mesh Surface Distance for Parent-Child Contact QA (`qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Added pure-Python reusable `MeshBVH` + `mesh_surface_distance()` (exact triangle-triangle intersection, point-triangle, and skew edge-edge distances with best-first AABB branch-and-bound pruning; zero `bpy` dependency, built once per part).
  - Parent-child clearance checks now judge `mesh_gap_m > max_parent_gap_m + 1e-7` instead of AABB gap alone, catching rotated/detached parts whose bounding boxes overlap (e.g. reversed laptop `display_lid` at `+16°` -> `51.2861 mm` `FAIL`; 45°-rotated boxes at `7.9 mm`/`8.0 mm` `PASS` and `8.1 mm` `FAIL`).
  - `contacts[]` keeps `part`, `parent`, `gap_m` (now exact mesh surface distance), and `overlap_ratio`, while adding `mesh_gap_m`, `aabb_gap_m`, `max_parent_gap_m`, and `measurement_method`. Unmeasurable meshes fail explicitly instead of defaulting to `0`.
- **Pre-Generation Parent Part ID Validation (`qa/assembly.py`, `blender/blender_assemble_parts.py`, `part_split.py`):**
  - Added shared `validate_manifest_parts()` verifying non-empty unique part IDs and parent references before mesh generation (supporting parentless roots and child-before-parent ordering; rejecting undefined parents, duplicates, empty IDs, and self-references).
  - Invalid parent references (e.g., `display_lid.parent: hinge_typo`) now fail before mesh creation, writing `Preview/assembly_qa_report.json` (`verdict="FAIL"`, `contacts=[]`, ungenerated outputs as `null`), emitting `@@ASSEMBLY@@`, and exiting `2` without deleting prior files. `load_part_split_manifest()` applies the exact same validation.

### Added
- Added formal regression suite `tests/test_v054_fixes.py` covering overlapping snapshots, independent OS processes, synchronized multi-thread & multi-process writes, lock timeout, direct `save()` conflict detection, 45°-rotated `7.9`/`8.0`/`8.1 mm` boxes, intersecting faces, skew edges, and parent ID validation.
- Expanded `.github/workflows/ci.yml` `dist-out-of-tree` job to verify `validate_manifest_parts()` and overlapping `GateSession` serialization in both wheel and sdist installs.

## [0.5.3] - 2027-01-01

### Fixed
- **Laptop Hinge Orientation & Per-Part Assembly Ground/Dimension QA (`laptop_assembly.yaml`, `qa/assembly.py`, `blender/blender_assemble_parts.py`):**
  - Fixed `laptop_assembly.yaml` `hinge` local dimensions (`[0.010, 0.010, 0.220]`) and placement (`[0.0, 0.103, 0.014]`, keeping `rotation_deg: [0.0, 90.0, 0.0]`) so the hinge spans horizontally (`220 x 10 x 10 mm`) and `keyboard_base` rests cleanly on the ground plane (`Z=0`) in both GLB and FBX exports (`5` parts, `332` triangles, `0` warnings).
  - Added per-part assembly QA rules (`ground_part`, `ground_tolerance_m`, `dimension_part`, `expected_world_size_m`, `size_tolerance_m`) evaluated by pure-Python `multiview_qa.qa.assembly.evaluate_assembly_geometry()` on freshly recomputed post-grounding `world_aabb()` bounds (never reusing pre-grounding AABBs or manually zeroed `g_min.z`, and never rounding before comparison).
  - Enriched `Preview/assembly_qa_report.json` with per-part `parts` metrics (`z_min_m`, `z_max_m`, `world_size_m`) and `part_qa_checks`; missing or out-of-tolerance target parts fail with explicit part names, measured vs. expected values, and exit code `2`. Unconfigured manifests (such as `weapon_assembly.yaml`) remain unaffected.
- **Unified Budget Input Validation, Omitted vs. Explicit `0` Distinction & Corrupted State Protection (`validation.py`, `qa/gate.py`, `scripts/qa_gate.py`, `providers/tripo_runner.py`, `providers/tripo.py`):**
  - Unified `next_attempt_estimated_credits` default to `None` across `scripts/qa_gate.py`, `evaluate_phase3_attempt()`, and `GateSession.evaluate_and_record_phase3()`. When a budget cap (including `0`) is active, omitted or `null` next-attempt estimates halt retries with `status="BUDGET_EXCEEDED"`, `action="halt_budget_unknown_cost"`, `do_not_regenerate_asset=true`, while explicit `0` remains a valid zero-cost estimate.
  - Added shared `validate_non_negative_number()` / `validate_finite_sum()` rejecting negative numbers, `NaN`, `±inf`, booleans (before `float()` coercion), and non-numeric values across Gate, Runner, and `TripoProvider` *before* any calculation, duplicate `task_id` short-circuit, state mutation/creation, upload, or `POST /task`.
  - Removed `setdefault("credits_spent", 0.0)` on existing `GateSession` state files; missing/invalid `credits_spent`, invalid `max_credits`, or mistyped `accounted_task_ids`/`history`/`human_decisions` raise `CorruptedStateError` (`status="CORRUPTED_STATE"`, exit `2`) while leaving the state file byte-for-byte untouched.
- **Partial Copy Failure Rollback (`qa/gate.py`):**
  - `stage_blind_images()` now registers each destination path inside the exclusive per-run `blind_*` directory *before* calling `shutil.copy2()`, appends to return mappings only after copy success, and removes partial files (`unlink(missing_ok=True)`) plus the empty run directory (`rmdir()`) on failure without touching source files, sibling files, or prior runs. Cleanup errors emit `RuntimeWarning` while preserving the original copy exception.

### Added
- Added `src/multiview_qa/qa/assembly.py` and `src/multiview_qa/validation.py` (stdlib-only, zero `bpy` dependency).
- Added formal regression suite `tests/test_v053_fixes.py` covering laptop/weapon manifests, per-part grounding & dimension QA edge cases, omitted/`null`/`0`/invalid/corrupted-state budget paths across Gate/Runner/Provider, and partial-write copy failure cleanup.
- Expanded `.github/workflows/ci.yml` `dist-out-of-tree` verification for wheel and sdist installs to assert updated laptop manifest QA fields, `evaluate_assembly_geometry()` failure detection, and `TripoProvider` invalid-input rejection.

## [0.5.2] - 2026-12-31

### Fixed
- **Safe Non-Destructive Blind Staging (`src/multiview_qa/qa/gate.py`):**
  - Removed recursive `shutil.rmtree(staging_dir)` in `stage_blind_images()`. `staging_dir` is now treated strictly as the parent directory; each invocation creates an exclusive `blind_<unique>` subdirectory via `tempfile.mkdtemp()` so existing files, same-named `blind_01.png`, source files in the parent, and concurrent/prior runs are never deleted or overwritten.
  - Raises `NotADirectoryError` if `staging_dir` points to an existing file, validates all source images before copying, and cleans up only files created during an aborted run.
- **Unified Session Budget Enforcement (`providers/tripo.py`, `qa/gate.py`, `scripts/qa_gate.py`):**
  - `TripoProvider.generate()` now forwards `session_budget` (`--session-budget`) and `session_spent` (`--session-spent`) using explicit `is not None` checks (preserving `0` as a valid cap) and surfaces budget-exceeded details (`rc=3`, estimate, cap, spent) without duplicating pricing tables.
  - `scripts/qa_gate.py` now loads `--state-json` via `GateSession` *before* evaluating Phase 3 so persisted `max_credits` and `credits_spent` are enforced even when omitted from the input JSON. Added `GateSession.evaluate_and_record_phase3()` and shared `compute_effective_credit_charge()` so the current attempt's `credits_delta` is applied *before* deciding whether a paid retry fits within the remaining session budget, while skipping already-accounted `task_id`s to prevent double-counting.
  - Corrupted `GateSession` state files now raise an error instead of resetting spend to `0`, conflicting caps enforce the stricter limit, and unknown `next_attempt_estimated_credits=None` halts automatic paid retries when a budget cap is active.
  - **Migration note:** In Phase 3 calls with `--state-json`, treat `credits_spent` as prior cumulative spend (read automatically from state) and `credits_delta` + `task_id` as the current attempt's new charge; do not add `credits_delta` into `credits_spent` beforehand.
- **Packaged Part-Split Blender Assembly Command (`part_split.py`, `blender/blender_assemble_parts.py`, `scripts/blender_assemble_parts.py`):**
  - Moved the canonical Blender assembly script to `src/multiview_qa/blender/blender_assemble_parts.py` (bundled in wheel & sdist; `scripts/blender_assemble_parts.py` retained as a compatibility entrypoint; no `bpy` imported during normal CLI startup).
  - `plan_part_split()` now resolves both `-P` and `--manifest` via `importlib.resources.files("multiview_qa")` to persistent absolute on-disk paths and returns both `assembly_argv` (programmatic list) and OS-quoted `assembly_command`.

### Added
- Added formal regression suite `tests/test_v052_fixes.py` covering safe blind staging, unified Provider/Runner/Gate session budget matrix, and out-of-tree `plan-parts` assembly paths (including spaces/Japanese/`#`).
- Expanded `.github/workflows/ci.yml` `dist-out-of-tree` job to verify `plan-parts` `-P`/`--manifest` file persistence for both laptop & weapon and `TripoProvider` session budget enforcement across wheel and sdist installs.

## [0.5.1] - 2026-12-31

### Fixed (P0 — Packaging, Billing Safety, Consensus Integrity & Budget Consistency)
- **Wheel / sdist Packaging (`pyproject.toml`, `config.py`, `part_split.py`, `cli.py`, `providers/tripo.py`)**:
  - Moved canonical YAML presets (`16` presets + `2` part-split manifests) into `src/multiview_qa/presets/` and declared `[tool.setuptools.package-data]` so normal `pip install` (wheel/sdist) works cleanly outside the repository tree via `importlib.resources.files()` while preserving external YAML path loading.
  - Packaged `multiview_qa.benchmarks.synthetic_fault_benchmark` and `multiview_qa.providers.tripo_runner` inside the wheel/sdist; retained `benchmarks/synthetic_fault_benchmark.py` and `scripts/tripo_multiview_runner.py` as compatibility entry points.
- **Ambiguous `POST /task` Double-Billing Guard (`src/multiview_qa/providers/tripo_runner.py`)**:
  - Persists `status="submitting"` *before* sending `POST /task` and never treats corrupted state files as empty history (blocks with exit code `4`).
  - Halts immediately (1 POST max, `status="uncertain_submit"`, no candidate fallback loop) on timeout, network error, HTTP `5xx`, unreadable/non-JSON body, or HTTP `200 code=0` missing `task_id`.
  - Allows `--model auto` fallback *only* on allowlisted explicit `model_version`-unsupported rejections (`400`/`422`); auth/balance/`429`/unclassified errors halt immediately.
- **Strict 3-Distinct-Agent Consensus Validation (`qa/gate.py`, `qa/consensus.py`, `qa/multi_model.py`, `scripts/qa_gate.py`)**:
  - Shared `validate_blind_panel()` requires exact count match, non-empty unique `agent` IDs matching the fixed expected roster (`A, B, C` by default, order-independent), and valid PASS/FAIL verdicts before evaluating unanimity.
  - Invalid/missing/duplicate/extra ballots or missing required Geometry/Reference reports return `INVALID_VOTES` (`do_not_regenerate_asset=True`, non-zero CLI exit) instead of passing or triggering paid 3D retries.
  - Enforced configured `agent_id`/`vendor`/`model` precedence in `invoke_critic_backend()` so model JSON cannot spoof another agent's ID.
  - **Migration note:** Callers of `evaluate_phase2_round` / `evaluate_phase3_attempt` / `scripts/qa_gate.py` must now include explicit `"agent"` keys matching the expected roster (e.g. `[{"agent":"A","verdict":"PASS"},{"agent":"B","verdict":"PASS"},{"agent":"C","verdict":"PASS"}]`); anonymous votes like `[{"verdict":"PASS"}, ...]` are now rejected as `INVALID_VOTES`.
- **Unified Parameter-Aware Credit Estimation & Budget Enforcement (`tripo_runner.py`, `qa/gate.py`)**:
  - Replaced flat credit lookup with `estimate_task_credits()` accounting for `model_version`, `geometry_quality`, `texture`, `texture_quality`, and `pbr` (with basis & verification date; v3.1 detailed+texture+PBR = `60`), plus fail-safe `check_credit_budget()` shared identically across `--dry-run`, production `main()`, and fallback candidates.
  - Added `--session-budget` / `--session-spent`, preserved pre-submit `credits_before` across `--resume`, marked balance-delta spend as `balance_delta_estimated`, and guarded `GateSession` against double-counting duplicate `task_id`s.

### Fixed (P1 — Blender QA Accuracy & HTML Viewer Paths)
- **Geometry-Preserving Weld Check (`scripts/blender_postprocess_template.py`)**:
  - Separated identical-coordinate UV/flat-shade split deduplication (`duplicate_splits_removed`) from destructive geometric collapse (`distinct_position_collapse_ratio`, `face_loss_ratio`, `surface_area_change_ratio`, `max_vertex_displacement_m`, `fused_separate_parts`) measured strictly around `remove_doubles` before hole-fill/decimation.
- **Direct FBX/GLB Per-Channel Material Audit & Metallic Preservation (`scripts/blender_postprocess_template.py`)**:
  - Linked `T_<Name>_MetallicSmoothness.png` directly to `Principled BSDF -> Metallic` (removing intermediate `ShaderNodeSeparateColor`) so Blender's FBX exporter preserves Metallic texture linkage on direct re-import.
  - `inspect_imported_scene()` now inspects Base Color, Metallic, Roughness, and Normal sockets *before* reconstruction, emitting independent FBX/GLB checks and `manual_reconnect_hints` without false warnings on dielectric (`Metallic=0.0`) materials.
- **Exact Pixel-Center UV Rasterization & Alpha-Independent Bake Hit-Mask (`scripts/blender_postprocess_template.py`)**:
  - Fixed `rasterize_uv_occupancy()` to use exact Blender pixel-center scaling (`u * res`, `(1 - v) * res`) with top-left shared-edge tie-breaking.
  - Added a dedicated temporary `Emission=1.0` hit-mask pass on zero background (restoring original high-poly materials cleanly), separating true interior ray misses (`bake_miss_pixels`), 1-px UV boundary differences (`uv_boundary_diff_pixels`), and outside UV gutters (`uv_outside_pixels`) without misclassifying legitimate black materials.
- **Relative GLB URL Resolution & Encoding in HTML Reports (`cli.py`, `reports/html_report.py`)**:
  - Computes relative POSIX paths from `out_html.parent` to the GLB (percent-encoding spaces, Japanese characters, `#`, etc., with safe non-overwriting copy fallback across drives) and distinguishes offline sections from the HTTP-served `<model-viewer>`.

### Added (CI & Documentation Transparency)
- Added `dist-out-of-tree` GitHub Actions job building both wheel and sdist (`python -m build`) and validating CLI commands & `TripoProvider` dry-run in fresh isolated venvs outside the source tree without `PYTHONPATH`.
- Added `tests/test_v051_fixes.py` covering Items 01, 02, 03, 04, and 08 (including live localhost HTTP 200 verification for spaces/Japanese GLB paths).
- Clarified benchmark denominators, human approvals, counterfactual vs. billed credit scope, and reproduction commands across `README.md`, `README.ja.md`, and `benchmarks/BENCHMARK_REPORT.md` (preserving `benchmarks/empirical_ablation_v05.json` unchanged).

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
