"""Pure-Python assembly manifest validation, BVH mesh surface distance, and per-part geometry QA.

Separated from Blender (`bpy`) and self-contained (Python stdlib only) so headless unit tests,
CLI manifest loaders, CI, and Blender's embedded Python share identical validation and geometry rules.
"""

from __future__ import annotations

import hashlib
import heapq
import math
import os
import shutil
import struct
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

if os.name == "nt":
    import msvcrt
else:
    import fcntl

Vec3 = tuple[float, float, float]
AABB3 = tuple[Vec3, Vec3]
Box6 = tuple[float, float, float, float, float, float]
Tri3 = tuple[Vec3, Vec3, Vec3]

# Business-level contact gap tolerance for floating-point rounding (meters).
DEFAULT_GAP_EPS_M: float = 1e-7
DEFAULT_COMMIT_LOCK_TIMEOUT_SEC: float = 30.0

_COMMIT_THREAD_LOCKS_GUARD = threading.Lock()
_COMMIT_THREAD_LOCKS: dict[str, threading.Lock] = {}


class OutputCommitLockError(RuntimeError):
    """Raised when an exclusive lock for output publication cannot be opened or acquired."""


class OutputCommitLockDeniedError(OutputCommitLockError, PermissionError):
    """Raised when the exclusive output publication lock file cannot be opened due to permissions."""


class OutputCommitLockTimeoutError(OutputCommitLockError):
    """Raised when an exclusive lock for output publication cannot be acquired before timeout."""


class RollbackIncompleteError(RuntimeError):
    """Raised when commit_staged_outputs fails and one or more pre-existing outputs could not be restored."""

    def __init__(
        self,
        message: str,
        *,
        original_error: Exception,
        rollback_failures: list[dict[str, str]],
        preserved_backup_dir: Path,
    ) -> None:
        super().__init__(message)
        self.original_error = original_error
        self.rollback_failures = rollback_failures
        self.preserved_backup_dir = preserved_backup_dir

# Dimensionless relative geometric tolerance (never compared directly to L^2 / L^3 / L^4 quantities).
_REL_EPS: float = 1e-12
_REL_EPS_SQ: float = _REL_EPS * _REL_EPS
_BARY_EPS: float = 1e-9

SUPPORTED_MESH_EXTENSIONS: frozenset[str] = frozenset({".glb", ".gltf", ".fbx", ".obj"})
SUPPORTED_GENERATORS: frozenset[str] = frozenset({"procedural_box", "procedural_cylinder"})
BLENDER_MAX_UV_LAYERS: int = 8


# ---------------------------------------------------------------------------
# Quote-aware YAML inline comment stripping & zero-dependency manifest parser
# ---------------------------------------------------------------------------


def strip_yaml_inline_comment(line: str) -> str:
    """Strip a YAML comment (`#` at start of line or preceded by whitespace) outside quotes.

    Preserves `#` inside single-quoted (`'panel #1.obj'`, with `''` escape) and double-quoted
    (`"panel #1.obj"`, with `\\` escape) strings, as well as unspaced tokens like `false#literal`
    which YAML 1.2 treats as a plain string rather than a comment.
    """
    quote: str | None = None
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if quote is None:
            if ch == "'":
                quote = "'"
            elif ch == '"':
                quote = '"'
            elif ch == "#" and (i == 0 or line[i - 1] in (" ", "\t")):
                return line[:i].rstrip()
        elif quote == "'":
            if ch == "'":
                if i + 1 < n and line[i + 1] == "'":
                    i += 2
                    continue
                quote = None
        elif quote == '"':
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                quote = None
        i += 1
    if quote is not None:
        raise ValueError(f"Unclosed {quote} quote in YAML line: {line!r}")
    return line.rstrip()


def _split_yaml_mapping(text: str) -> tuple[str, str] | None:
    """Split a YAML `key: value` line on the first colon outside quotes followed by space/EOL."""
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote is None:
            if ch == "'":
                quote = "'"
            elif ch == '"':
                quote = '"'
            elif ch == ":" and (i + 1 == n or text[i + 1] in (" ", "\t")):
                return text[:i], text[i + 1 :]
        elif quote == "'":
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                quote = None
        elif quote == '"':
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                quote = None
        i += 1
    return None


def _split_yaml_flow_list(inner: str) -> list[str]:
    """Split comma-separated YAML flow list items while respecting quotes and nested brackets."""
    items: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    depth = 0
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if quote is None:
            if ch == "'":
                quote = "'"
                buf.append(ch)
            elif ch == '"':
                quote = '"'
                buf.append(ch)
            elif ch == "[":
                depth += 1
                buf.append(ch)
            elif ch == "]":
                depth = max(0, depth - 1)
                buf.append(ch)
            elif ch == "," and depth == 0:
                items.append("".join(buf))
                buf = []
            else:
                buf.append(ch)
        elif quote == "'":
            buf.append(ch)
            if ch == "'":
                if i + 1 < n and inner[i + 1] == "'":
                    buf.append(inner[i + 1])
                    i += 2
                    continue
                quote = None
        elif quote == '"':
            buf.append(ch)
            if ch == "\\" and i + 1 < n:
                buf.append(inner[i + 1])
                i += 2
                continue
            if ch == '"':
                quote = None
        i += 1
    items.append("".join(buf))
    return items


def _unquote_yaml_single(s: str) -> str | None:
    """If `s` is a single complete single-quoted YAML scalar, return its unescaped text."""
    if len(s) < 2 or not (s.startswith("'") and s.endswith("'")):
        return None
    out: list[str] = []
    i = 1
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "'":
            if i + 1 < n and s[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            if i == n - 1:
                return "".join(out)
            return None
        out.append(ch)
        i += 1
    return None


def _unquote_yaml_double(s: str) -> str | None:
    """If `s` is a single complete double-quoted YAML scalar, return its unescaped text."""
    if len(s) < 2 or not (s.startswith('"') and s.endswith('"')):
        return None
    escapes = {
        '"': '"',
        "\\": "\\",
        "/": "/",
        "n": "\n",
        "r": "\r",
        "t": "\t",
        "b": "\b",
        "f": "\f",
        "0": "\0",
        " ": " ",
    }
    out: list[str] = []
    i = 1
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\":
            if i + 1 >= n:
                return None
            nxt = s[i + 1]
            out.append(escapes.get(nxt, nxt))
            i += 2
            continue
        if ch == '"':
            if i == n - 1:
                return "".join(out)
            return None
        out.append(ch)
        i += 1
    return None


def parse_yaml_scalar(val: str) -> Any:
    """Parse a YAML scalar (with quote-aware comment stripping) into Python bool/int/float/None/list/str."""
    s = strip_yaml_inline_comment(val).strip()
    if s in ("null", "Null", "NULL", "~", ""):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if s.startswith("'"):
        unq = _unquote_yaml_single(s)
        if unq is not None:
            return unq
    if s.startswith('"'):
        unq = _unquote_yaml_double(s)
        if unq is not None:
            return unq
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [parse_yaml_scalar(part) for part in _split_yaml_flow_list(inner)]
    try:
        return int(s)
    except ValueError:
        pass
    try:
        return float(s)
    except ValueError:
        return s


def parse_simple_yaml(text: str) -> dict[str, Any]:
    """Zero-dependency parser for structured YAML manifests (dicts, lists of dicts, inline lists).

    Strips inline `# ...` comments outside single/double quotes before splitting keys and scalars,
    matching PyYAML's handling of quoted `#` characters and unspaced `false#literal` strings.
    """
    lines: list[tuple[int, str]] = []
    for raw in text.splitlines():
        cleaned = strip_yaml_inline_comment(raw)
        stripped = cleaned.strip()
        if not stripped:
            continue
        indent = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append((indent, stripped))

    def parse_block(idx: int, min_indent: int) -> tuple[Any, int]:
        if idx >= len(lines):
            return {}, idx
        if lines[idx][1].startswith("- "):
            arr: list[Any] = []
            while idx < len(lines) and lines[idx][0] >= min_indent and lines[idx][1].startswith("- "):
                item_indent = lines[idx][0]
                rest = lines[idx][1][2:].strip()
                idx += 1
                kv = _split_yaml_mapping(rest)
                if kv is not None:
                    k, v = kv
                    obj: dict[str, Any] = {k.strip(): parse_yaml_scalar(v) if v.strip() else None}
                    while idx < len(lines) and lines[idx][0] > item_indent:
                        sub_ind, sub_txt = lines[idx]
                        sub_kv = _split_yaml_mapping(sub_txt)
                        if sub_kv is not None:
                            sk, sv = sub_kv
                            idx += 1
                            if sv.strip():
                                obj[sk.strip()] = parse_yaml_scalar(sv)
                            else:
                                child, idx = parse_block(idx, sub_ind + 1)
                                obj[sk.strip()] = child
                        else:
                            idx += 1
                    arr.append(obj)
                else:
                    arr.append(parse_yaml_scalar(rest))
            return arr, idx

        out: dict[str, Any] = {}
        while idx < len(lines) and lines[idx][0] >= min_indent:
            ind, txt = lines[idx]
            if txt.startswith("- "):
                break
            kv = _split_yaml_mapping(txt)
            if kv is None:
                break
            k, v = kv
            idx += 1
            if v.strip():
                out[k.strip()] = parse_yaml_scalar(v)
            else:
                child, idx = parse_block(idx, ind + 1)
                out[k.strip()] = child
        return out, idx

    parsed, _ = parse_block(0, 0)
    return parsed if isinstance(parsed, dict) else {}


# ---------------------------------------------------------------------------
# Export translation decomposition, UV union count, and 4-view camera framing
# ---------------------------------------------------------------------------


def _quantize_fbx_gltf_safe_node_coord(value: float) -> float:
    """Choose a float32-exact node coordinate whose `* 100.0` (FBX cm) product is also float32-exact.

    Blender's FBX exporter multiplies node transforms by 100.0 in float32 before writing cm.
    An arbitrary float32 with all 24 mantissa bits populated loses up to 1 ULP on `* 100.0 -> * 0.01`.
    Rounding to an integer (for |value| <= 167,772 m, where |n * 100| < 2^24) or a power-of-2 step
    with <= 17 significant bits keeps BOTH glTF (`* 1`) and FBX (`* 100`) node translations bit-exact,
    leaving a tiny float64 residual (`|r| <= 0.5 m` up to 167 km) for local mesh vertices.
    """
    if value == 0.0:
        return 0.0
    av = abs(value)
    if av <= 167772.0:
        cand = float(round(value))
    else:
        _, exp = math.frexp(av)
        step = math.ldexp(1.0, max(0, exp - 17))
        cand = float(round(value / step) * step)
    return cand


def split_float32_translation(target: Sequence[float]) -> tuple[Vec3, Vec3]:
    """Decompose a float64 translation `(x, y, z)` into `(node_f32, residual_f64)`.

    `node_f32` is exactly representable in IEEE-754 float32 AND exact under FBX's `100.0` cm
    scaling, while `residual_f64 = target - node_f32` captures the small remainder (`<= 0.5 m`
    for coordinates up to 167 km) applied to temporary export mesh copies without distant float32
    quantization loss.
    """
    tx, ty, tz = (
        validate_finite_number(target[0], "translation[0]"),
        validate_finite_number(target[1], "translation[1]"),
        validate_finite_number(target[2], "translation[2]"),
    )
    qx = _quantize_fbx_gltf_safe_node_coord(tx)
    qy = _quantize_fbx_gltf_safe_node_coord(ty)
    qz = _quantize_fbx_gltf_safe_node_coord(tz)
    try:
        nx, ny, nz = struct.unpack("<3f", struct.pack("<3f", qx, qy, qz))
    except (OverflowError, struct.error) as exc:
        raise ValueError(f"float32_translation_overflow: target={(tx, ty, tz)} ({exc})") from exc
    if not (math.isfinite(nx) and math.isfinite(ny) and math.isfinite(nz)):
        raise ValueError(f"float32_translation_overflow: target={(tx, ty, tz)} rounded to non-finite float32")
    node_f32: Vec3 = (float(nx), float(ny), float(nz))
    residual: Vec3 = (tx - node_f32[0], ty - node_f32[1], tz - node_f32[2])
    return node_f32, residual


def compute_required_uv_layers(
    mesh_uv_layers: Sequence[Sequence[str]],
    active_uv_names: Sequence[str | None],
) -> tuple[int, bool, list[str]]:
    """Compute the union UV layer count required when joining meshes without dropping any UV layer.

    Returns `(required_count, needs_unified_layer, sorted_existing_names)`.
    Always computes the union across all meshes BEFORE deciding whether a unified layer is needed,
    so meshes sharing an active layer name at index 0 whose remaining named layers push the union
    above Blender's 8-UV-layer compatibility limit are caught deterministically.
    """
    if len(mesh_uv_layers) != len(active_uv_names):
        raise ValueError("mesh_uv_layers and active_uv_names must have equal length")

    existing_names: set[str] = set()
    for layers in mesh_uv_layers:
        for name in layers:
            existing_names.add(str(name))

    distinct_active = {str(name) for name in active_uv_names if name is not None}
    all_first_is_active = all(
        len(layers) > 0 and act is not None and str(layers[0]) == str(act)
        for layers, act in zip(mesh_uv_layers, active_uv_names)
    )
    needs_unified = not (len(distinct_active) <= 1 and all_first_is_active)
    required_count = len(existing_names) + (1 if needs_unified else 0)
    return required_count, needs_unified, sorted(existing_names)


def compute_preview_camera_framing(
    aabb_min: Sequence[float],
    aabb_max: Sequence[float],
    view_dir: Sequence[float],
    up_hint: Sequence[float],
    *,
    is_ortho: bool,
    fill: float = 0.88,
    lens_mm: float = 50.0,
    sensor_mm: float = 36.0,
    aspect: float = 1.0,
) -> dict[str, Any]:
    """Compute exact scale- and aspect-invariant camera placement, ortho_scale, and clip range.

    Projects all 8 AABB corners into the right-handed camera basis `(right, up, view_dir)`
    centered at the AABB midpoint so every corner sits cleanly within `[-fill, +fill]` NDC
    and strictly inside `(clip_start, clip_end)` across millimeter to kilometer assets.
    """
    bmin = _as_vec3(aabb_min)
    bmax = _as_vec3(aabb_max)
    if not (_is_finite_vec3(bmin) and _is_finite_vec3(bmax)):
        raise ValueError(f"Non-finite AABB for camera framing: min={bmin}, max={bmax}")
    if not (0.0 < fill < 1.0):
        raise ValueError(f"Camera framing fill must be in (0, 1), got {fill}")
    if lens_mm <= 0.0 or sensor_mm <= 0.0 or aspect <= 0.0:
        raise ValueError(f"Camera lens/sensor/aspect must be positive, got {(lens_mm, sensor_mm, aspect)}")

    def _norm(v: Vec3) -> Vec3:
        mag = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
        if mag <= 0.0 or not math.isfinite(mag):
            raise ValueError(f"Cannot normalize zero/non-finite vector {v}")
        return (v[0] / mag, v[1] / mag, v[2] / mag)

    z_axis = _norm(_as_vec3(view_dir))
    up_v = _as_vec3(up_hint)
    x_raw = _cross(up_v, z_axis)
    x_mag = math.sqrt(_dot(x_raw, x_raw))
    if x_mag < 1e-6:
        x_axis: Vec3 = (1.0, 0.0, 0.0)
    else:
        x_axis = (x_raw[0] / x_mag, x_raw[1] / x_mag, x_raw[2] / x_mag)
    y_axis = _norm(_cross(z_axis, x_axis))

    center: Vec3 = (
        0.5 * (bmin[0] + bmax[0]),
        0.5 * (bmin[1] + bmax[1]),
        0.5 * (bmin[2] + bmax[2]),
    )
    dx = max(0.0, bmax[0] - bmin[0])
    dy = max(0.0, bmax[1] - bmin[1])
    dz = max(0.0, bmax[2] - bmin[2])
    diag = math.sqrt(dx * dx + dy * dy + dz * dz)
    extent = max(diag, 1e-4)

    hx, hy, hz = 0.5 * dx, 0.5 * dy, 0.5 * dz
    proj: list[tuple[float, float, float]] = []
    for sx in (-hx, hx):
        for sy in (-hy, hy):
            for sz in (-hz, hz):
                r = (sx, sy, sz)
                proj.append((_dot(r, x_axis), _dot(r, y_axis), _dot(r, z_axis)))

    half_w = max(abs(p[0]) for p in proj)
    half_h = max(abs(p[1]) for p in proj)
    min_w = min(p[2] for p in proj)
    max_w = max(p[2] for p in proj)

    ortho_scale: float | None = None
    if is_ortho:
        if aspect >= 1.0:
            req_scale = max((2.0 * half_w) / fill, (2.0 * half_h * aspect) / fill)
            view_w = max(req_scale, 1e-4)
            view_h = view_w / aspect
        else:
            req_scale = max((2.0 * half_h) / fill, (2.0 * half_w) / (aspect * fill))
            view_h = max(req_scale, 1e-4)
            view_w = view_h * aspect
        ortho_scale = max(req_scale, 1e-4)
        dist = max(max_w + max(0.5 * extent, 1e-3), 1.5 * extent)
        ndc_x_max = (2.0 * half_w) / view_w if view_w > 0.0 else 0.0
        ndc_y_max = (2.0 * half_h) / view_h if view_h > 0.0 else 0.0
    else:
        if aspect >= 1.0:
            sensor_w = sensor_mm
            sensor_h = sensor_mm / aspect
        else:
            sensor_h = sensor_mm
            sensor_w = sensor_mm * aspect
        tan_x = (0.5 * sensor_w) / lens_mm
        tan_y = (0.5 * sensor_h) / lens_mm
        req_dist = 0.0
        for u, v, w in proj:
            d_u = w + abs(u) / (fill * tan_x)
            d_v = w + abs(v) / (fill * tan_y)
            if d_u > req_dist:
                req_dist = d_u
            if d_v > req_dist:
                req_dist = d_v
        dist = max(req_dist * 1.02, max_w + max(0.25 * extent, 1e-3))
        ndc_x_max = max(abs(u) / ((dist - w) * tan_x) for u, _v, w in proj)
        ndc_y_max = max(abs(v) / ((dist - w) * tan_y) for _u, v, w in proj)

    min_depth = dist - max_w
    max_depth = dist - min_w
    clip_start = max(1e-6, min_depth * 0.1)
    if clip_start >= min_depth * 0.5:
        clip_start = min_depth * 0.25
    clip_end = max(max_depth * 2.0 + extent, clip_start * 100.0)

    loc: Vec3 = (
        center[0] + z_axis[0] * dist,
        center[1] + z_axis[1] * dist,
        center[2] + z_axis[2] * dist,
    )
    in_frustum = (
        math.isfinite(dist)
        and 0.0 < clip_start < min_depth
        and max_depth < clip_end
        and ndc_x_max < 1.0
        and ndc_y_max < 1.0
    )
    projected_area_nonzero = (half_w > 1e-9) and (half_h > 1e-9)

    return {
        "location": loc,
        "target": center,
        "up": up_v,
        "x_axis": x_axis,
        "y_axis": y_axis,
        "z_axis": z_axis,
        "distance": dist,
        "ortho_scale": ortho_scale,
        "clip_start": clip_start,
        "clip_end": clip_end,
        "min_depth": min_depth,
        "max_depth": max_depth,
        "ndc_x_max": ndc_x_max,
        "ndc_y_max": ndc_y_max,
        "in_frustum": in_frustum,
        "projected_area_nonzero": projected_area_nonzero,
    }


# ---------------------------------------------------------------------------
# Strict numeric & manifest configuration validation (stdlib-only)
# ---------------------------------------------------------------------------


def validate_finite_number(
    value: Any,
    field_name: str,
    *,
    min_value: float | None = None,
    exclusive_min: float | None = None,
    max_value: float | None = None,
) -> float:
    """Validate that `value` is a finite number within optional bounds.

    Rejects None, booleans (before float coercion), NaN, +/-inf (numeric or string),
    and non-numeric strings/objects with a ValueError containing `field_name`.
    """
    if value is None:
        raise ValueError(f"Invalid value for '{field_name}': must be a finite number, got None")
    if isinstance(value, bool):
        raise ValueError(f"Invalid value for '{field_name}': boolean {value!r} is not allowed")
    if isinstance(value, (int, float)):
        num = float(value)
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            raise ValueError(f"Invalid value for '{field_name}': empty string is not a valid number")
        try:
            num = float(s)
        except ValueError as exc:
            raise ValueError(f"Invalid value for '{field_name}': {value!r} is not a valid number") from exc
    else:
        raise ValueError(
            f"Invalid value for '{field_name}': expected finite number, got {type(value).__name__} ({value!r})"
        )

    if not math.isfinite(num):
        raise ValueError(f"Invalid value for '{field_name}': must be finite, got {value!r}")
    if exclusive_min is not None and num <= exclusive_min:
        raise ValueError(f"Invalid value for '{field_name}': must be > {exclusive_min}, got {num}")
    if min_value is not None and num < min_value:
        raise ValueError(f"Invalid value for '{field_name}': must be >= {min_value}, got {num}")
    if max_value is not None and num > max_value:
        raise ValueError(f"Invalid value for '{field_name}': must be <= {max_value}, got {num}")
    return num


def _validate_vec3_field(
    value: Any,
    field_name: str,
    *,
    min_value: float | None = None,
    exclusive_min: float | None = None,
    max_value: float | None = None,
) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(
            f"Invalid value for '{field_name}': expected a 3-element numeric sequence [X, Y, Z], got {value!r}"
        )
    return (
        validate_finite_number(
            value[0], f"{field_name}[0]", min_value=min_value, exclusive_min=exclusive_min, max_value=max_value
        ),
        validate_finite_number(
            value[1], f"{field_name}[1]", min_value=min_value, exclusive_min=exclusive_min, max_value=max_value
        ),
        validate_finite_number(
            value[2], f"{field_name}[2]", min_value=min_value, exclusive_min=exclusive_min, max_value=max_value
        ),
    )


def resolve_part_generator(part: Mapping[str, Any]) -> str:
    """Resolve and validate the procedural generator for a part without an explicit `mesh`.

    Uses `procedural_box` ONLY when the `generator` key is omitted. Rejects unknown strings,
    empty/whitespace strings, None, booleans, numbers, lists, and dicts.
    """
    pid = str(part.get("id") or "<unknown>").strip()
    if "generator" not in part:
        return "procedural_box"
    value = part["generator"]
    if not isinstance(value, str) or value not in SUPPORTED_GENERATORS:
        raise ValueError(
            f"Invalid value for 'parts[{pid}].generator': {value!r} "
            f"must be one of {sorted(SUPPORTED_GENERATORS)}"
        )
    return value


def validate_qa_config(qa_cfg: Any) -> dict[str, Any]:
    """Validate and normalize a manifest `qa` mapping, returning validated numeric defaults.

    Omitted keys fall back to defaults; explicit `null`/None, booleans, NaN, +/-inf, negative
    tolerances, and out-of-range overlap ratios raise ValueError naming the exact field.
    """
    if qa_cfg is None:
        cfg: Mapping[str, Any] = {}
    elif isinstance(qa_cfg, Mapping):
        cfg = qa_cfg
    else:
        raise ValueError(f"Invalid value for 'qa': expected mapping/object, got {type(qa_cfg).__name__}")

    errors: list[str] = []
    out: dict[str, Any] = {}

    def _opt_num(key: str, default: float, *, min_val: float | None = 0.0, max_val: float | None = None) -> float:
        if key not in cfg:
            return default
        try:
            return validate_finite_number(cfg[key], f"qa.{key}", min_value=min_val, max_value=max_val)
        except ValueError as exc:
            errors.append(str(exc))
            return default

    out["max_parent_gap_m"] = _opt_num("max_parent_gap_m", 0.01, min_val=0.0)
    out["max_part_overlap_ratio"] = _opt_num("max_part_overlap_ratio", 0.35, min_val=0.0, max_val=1.0)
    out["max_z_min_abs_m"] = _opt_num("max_z_min_abs_m", 0.015, min_val=0.0)
    out["ground_tolerance_m"] = _opt_num("ground_tolerance_m", 0.001, min_val=0.0)
    out["size_tolerance_m"] = _opt_num("size_tolerance_m", 0.001, min_val=0.0)

    if "ground_part" in cfg and cfg["ground_part"] is not None:
        if not isinstance(cfg["ground_part"], str) or not cfg["ground_part"].strip():
            errors.append(f"Invalid value for 'qa.ground_part': expected non-empty string, got {cfg['ground_part']!r}")
        else:
            out["ground_part"] = cfg["ground_part"].strip()
    elif "ground_part" in cfg:
        out["ground_part"] = None

    has_dim_part = "dimension_part" in cfg and cfg["dimension_part"] is not None
    if has_dim_part:
        if not isinstance(cfg["dimension_part"], str) or not cfg["dimension_part"].strip():
            errors.append(
                f"Invalid value for 'qa.dimension_part': expected non-empty string, got {cfg['dimension_part']!r}"
            )
        else:
            out["dimension_part"] = cfg["dimension_part"].strip()
    elif "dimension_part" in cfg:
        out["dimension_part"] = None

    if "expected_world_size_m" in cfg:
        try:
            vec = _validate_vec3_field(cfg["expected_world_size_m"], "qa.expected_world_size_m", min_value=0.0)
            out["expected_world_size_m"] = [vec[0], vec[1], vec[2]]
        except ValueError as exc:
            errors.append(str(exc))
    elif has_dim_part:
        errors.append("Invalid value for 'qa.expected_world_size_m': required when qa.dimension_part is specified")

    if errors:
        raise ValueError("; ".join(errors))
    return out


def validate_manifest_numeric_fields(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Validate all QA thresholds and part numeric fields (size_m, location_m, rotation_deg, bevel_m)."""
    errors: list[str] = []
    qa_validated: dict[str, Any] = {}

    if not isinstance(manifest, Mapping):
        return {"ok": False, "errors": ["invalid_manifest: manifest root must be a mapping/object"], "qa": {}}

    try:
        qa_validated = validate_qa_config(manifest.get("qa"))
    except ValueError as exc:
        errors.append(str(exc))

    raw_parts = manifest.get("parts")
    if isinstance(raw_parts, list):
        for idx, part in enumerate(raw_parts):
            if not isinstance(part, Mapping):
                continue
            pid = str(part.get("id") or f"#{idx + 1}").strip()
            has_external_mesh = "mesh" in part
            if not has_external_mesh:
                try:
                    resolve_part_generator(part)
                except ValueError as exc:
                    errors.append(str(exc))
            if "size_m" in part:
                try:
                    if has_external_mesh:
                        _validate_vec3_field(part["size_m"], f"parts[{pid}].size_m", min_value=0.0)
                    else:
                        _validate_vec3_field(part["size_m"], f"parts[{pid}].size_m", exclusive_min=0.0)
                except ValueError as exc:
                    errors.append(str(exc))
            if "location_m" in part:
                try:
                    _validate_vec3_field(part["location_m"], f"parts[{pid}].location_m")
                except ValueError as exc:
                    errors.append(str(exc))
            if "rotation_deg" in part:
                try:
                    _validate_vec3_field(part["rotation_deg"], f"parts[{pid}].rotation_deg")
                except ValueError as exc:
                    errors.append(str(exc))
            if "bevel_m" in part:
                try:
                    validate_finite_number(part["bevel_m"], f"parts[{pid}].bevel_m", min_value=0.0)
                except ValueError as exc:
                    errors.append(str(exc))
            if "material" in part and part["material"] is not None:
                mat = part["material"]
                if not isinstance(mat, Mapping):
                    errors.append(f"Invalid value for 'parts[{pid}].material': expected mapping/object")
                else:
                    if "base_color" in mat:
                        try:
                            _validate_vec3_field(
                                mat["base_color"], f"parts[{pid}].material.base_color", min_value=0.0, max_value=1.0
                            )
                        except ValueError as exc:
                            errors.append(str(exc))
                    for mkey in ("metallic", "roughness"):
                        if mkey in mat:
                            try:
                                validate_finite_number(
                                    mat[mkey], f"parts[{pid}].material.{mkey}", min_value=0.0, max_value=1.0
                                )
                            except ValueError as exc:
                                errors.append(str(exc))

    return {"ok": len(errors) == 0, "errors": errors, "qa": qa_validated}


def validate_manifest_meshes(manifest: Mapping[str, Any], manifest_dir: Path) -> dict[str, Any]:
    """Validate all explicit `mesh` references relative to the resolved manifest directory.

    Distinguishes parts without a `mesh` key (procedural fallback allowed) from parts with
    an explicit `mesh` key (must resolve to an existing, readable regular file with a
    supported extension; never falls back to procedural generation).
    """
    errors: list[str] = []
    resolved_meshes: dict[str, Path] = {}
    base_dir = Path(manifest_dir).resolve()

    raw_parts = manifest.get("parts") if isinstance(manifest, Mapping) else None
    if not isinstance(raw_parts, list):
        return {"ok": True, "errors": [], "resolved_meshes": {}}

    for idx, part in enumerate(raw_parts):
        if not isinstance(part, Mapping):
            continue
        if "mesh" not in part:
            continue
        pid = str(part.get("id") or f"#{idx + 1}").strip()
        raw_mesh = part["mesh"]
        if not isinstance(raw_mesh, str) or not raw_mesh.strip():
            errors.append(
                f"invalid_mesh: part={pid} mesh={raw_mesh!r} (explicit 'mesh' must be a non-empty file path string)"
            )
            continue

        mesh_str = raw_mesh.strip()
        cand = Path(mesh_str)
        resolved = cand.resolve() if cand.is_absolute() else (base_dir / cand).resolve()

        if not resolved.exists():
            errors.append(f"missing_mesh: part={pid} mesh={mesh_str} resolved={resolved}")
            continue
        if not resolved.is_file():
            errors.append(f"mesh_not_a_file: part={pid} mesh={mesh_str} resolved={resolved}")
            continue
        ext = resolved.suffix.lower()
        if ext not in SUPPORTED_MESH_EXTENSIONS:
            errors.append(
                f"unsupported_mesh_format: part={pid} mesh={mesh_str} ext={ext or '<none>'} "
                f"(supported={sorted(SUPPORTED_MESH_EXTENSIONS)})"
            )
            continue
        try:
            with resolved.open("rb") as fh:
                fh.read(1)
        except OSError as exc:
            errors.append(f"unreadable_mesh: part={pid} mesh={mesh_str} reason={exc}")
            continue

        resolved_meshes[pid] = resolved

    return {"ok": len(errors) == 0, "errors": errors, "resolved_meshes": resolved_meshes}


# ---------------------------------------------------------------------------
# Scale-invariant 3D triangle / segment distance & BVH surface distance
# ---------------------------------------------------------------------------


def _as_vec3(v: Sequence[float]) -> Vec3:
    return (float(v[0]), float(v[1]), float(v[2]))


def _is_finite_vec3(v: Vec3) -> bool:
    return math.isfinite(v[0]) and math.isfinite(v[1]) and math.isfinite(v[2])


def _sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dist_sq_pt(a: Vec3, b: Vec3) -> float:
    dx = a[0] - b[0]
    dy = a[1] - b[1]
    dz = a[2] - b[2]
    return dx * dx + dy * dy + dz * dz


def _box_dist_sq(a: Box6, b: Box6) -> float:
    dx = 0.0
    if a[3] < b[0]:
        dx = b[0] - a[3]
    elif b[3] < a[0]:
        dx = a[0] - b[3]
    dy = 0.0
    if a[4] < b[1]:
        dy = b[1] - a[4]
    elif b[4] < a[1]:
        dy = a[1] - b[4]
    dz = 0.0
    if a[5] < b[2]:
        dz = b[2] - a[5]
    elif b[5] < a[2]:
        dz = a[2] - b[5]
    return dx * dx + dy * dy + dz * dz


def _point_segment_dist_sq(p: Vec3, a: Vec3, b: Vec3) -> float:
    """Exact squared Euclidean distance from point `p` to segment [a, b] (scale-invariant)."""
    ab = _sub(b, a)
    f = _dot(ab, ab)
    if f == 0.0:
        return _dist_sq_pt(p, a)
    ap = _sub(p, a)
    e = _dot(ap, ab)
    if e <= 0.0:
        return _dot(ap, ap)
    if e >= f:
        return _dist_sq_pt(p, b)
    t = e / f
    q = (a[0] + t * ab[0], a[1] + t * ab[1], a[2] + t * ab[2])
    return _dist_sq_pt(p, q)


def _point_triangle_dist_sq(p: Vec3, a: Vec3, b: Vec3, c: Vec3) -> float:
    """Exact squared Euclidean distance from 3D point `p` to triangle `(a, b, c)` (Ericson §5.1.5).

    Uses dimensionless cross-product degeneracy detection `|ab x ac|^2 <= rel_eps^2 * |ab|^2 * |ac|^2`
    so small non-degenerate triangles are never misclassified as degenerate.
    """
    ab = _sub(b, a)
    ac = _sub(c, a)
    ab2 = _dot(ab, ab)
    ac2 = _dot(ac, ac)
    n = _cross(ab, ac)
    n2 = _dot(n, n)
    if ab2 == 0.0 or ac2 == 0.0 or n2 <= _REL_EPS_SQ * ab2 * ac2:
        return min(
            _point_segment_dist_sq(p, a, b),
            _point_segment_dist_sq(p, b, c),
            _point_segment_dist_sq(p, c, a),
        )

    ap = _sub(p, a)
    d1 = _dot(ab, ap)
    d2 = _dot(ac, ap)
    if d1 <= 0.0 and d2 <= 0.0:
        return _dist_sq_pt(p, a)

    bp = _sub(p, b)
    d3 = _dot(ab, bp)
    d4 = _dot(ac, bp)
    if d3 >= 0.0 and d4 <= d3:
        return _dist_sq_pt(p, b)

    vc = d1 * d4 - d3 * d2
    if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
        denom_ab = d1 - d3
        v = d1 / denom_ab if denom_ab > 0.0 else 0.0
        q = (a[0] + v * ab[0], a[1] + v * ab[1], a[2] + v * ab[2])
        return _dist_sq_pt(p, q)

    cp = _sub(p, c)
    d5 = _dot(ab, cp)
    d6 = _dot(ac, cp)
    if d6 >= 0.0 and d5 <= d6:
        return _dist_sq_pt(p, c)

    vb = d5 * d2 - d1 * d6
    if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
        denom_ac = d2 - d6
        w = d2 / denom_ac if denom_ac > 0.0 else 0.0
        q = (a[0] + w * ac[0], a[1] + w * ac[1], a[2] + w * ac[2])
        return _dist_sq_pt(p, q)

    va = d3 * d6 - d5 * d4
    if va <= 0.0 and (d4 - d3) >= 0.0 and (d5 - d6) >= 0.0:
        denom_bc = (d4 - d3) + (d5 - d6)
        w = (d4 - d3) / denom_bc if denom_bc > 0.0 else 0.0
        q = (b[0] + w * (c[0] - b[0]), b[1] + w * (c[1] - b[1]), b[2] + w * (c[2] - b[2]))
        return _dist_sq_pt(p, q)

    denom = va + vb + vc
    if denom <= 0.0:
        return min(
            _point_segment_dist_sq(p, a, b),
            _point_segment_dist_sq(p, b, c),
            _point_segment_dist_sq(p, c, a),
        )
    v = vb / denom
    w = vc / denom
    q = (
        a[0] + ab[0] * v + ac[0] * w,
        a[1] + ab[1] * v + ac[1] * w,
        a[2] + ab[2] * v + ac[2] * w,
    )
    return _dist_sq_pt(p, q)


def _segment_segment_dist_sq(p1: Vec3, q1: Vec3, p2: Vec3, q2: Vec3) -> float:
    """Exact squared Euclidean distance between 3D line segments [p1, q1] and [p2, q2] (Ericson §5.1.9).

    Separates zero-length checks from dimensionless parallelism `|d1 x d2|^2 <= rel_eps^2 * |d1|^2 * |d2|^2`
    so short orthogonal/skew edges are never misclassified as parallel.
    """
    d1 = _sub(q1, p1)
    d2 = _sub(q2, p2)
    a = _dot(d1, d1)
    e = _dot(d2, d2)

    if a == 0.0 and e == 0.0:
        return _dist_sq_pt(p1, p2)
    if a == 0.0:
        return _point_segment_dist_sq(p1, p2, q2)
    if e == 0.0:
        return _point_segment_dist_sq(p2, p1, q1)

    cross_d = _cross(d1, d2)
    cross_d2 = _dot(cross_d, cross_d)
    if cross_d2 <= _REL_EPS_SQ * a * e:
        # Parallel segments: minimum distance is always attained at one of the 4 endpoints
        return min(
            _point_segment_dist_sq(p1, p2, q2),
            _point_segment_dist_sq(q1, p2, q2),
            _point_segment_dist_sq(p2, p1, q1),
            _point_segment_dist_sq(q2, p1, q1),
        )

    r = _sub(p1, p2)
    b = _dot(d1, d2)
    c = _dot(d1, r)
    f = _dot(d2, r)
    # cross_d2 == a*e - b*b (strictly positive and cancellation-free)
    s = min(1.0, max(0.0, (b * f - c * e) / cross_d2))
    t = (b * s + f) / e
    if t < 0.0:
        t = 0.0
        s = min(1.0, max(0.0, -c / a))
    elif t > 1.0:
        t = 1.0
        s = min(1.0, max(0.0, (b - c) / a))

    c1 = (p1[0] + d1[0] * s, p1[1] + d1[1] * s, p1[2] + d1[2] * s)
    c2 = (p2[0] + d2[0] * t, p2[1] + d2[1] * t, p2[2] + d2[2] * t)
    return _dist_sq_pt(c1, c2)


def _segment_triangle_intersects(p0: Vec3, p1: Vec3, a: Vec3, b: Vec3, c: Vec3) -> bool:
    """Return True if segment [p0, p1] pierces triangle (a, b, c) (scale-invariant Möller-Trumbore)."""
    d = _sub(p1, p0)
    e1 = _sub(b, a)
    e2 = _sub(c, a)
    d2 = _dot(d, d)
    e1_2 = _dot(e1, e1)
    e2_2 = _dot(e2, e2)
    if d2 == 0.0 or e1_2 == 0.0 or e2_2 == 0.0:
        return False

    h = _cross(d, e2)
    det = _dot(e1, h)
    # Dimensionless check: det^2 <= rel_eps^2 * |d|^2 * |e1|^2 * |e2|^2 (both sides L^6)
    if det * det <= _REL_EPS_SQ * d2 * e1_2 * e2_2:
        return False

    inv_det = 1.0 / det
    s = _sub(p0, a)
    u = inv_det * _dot(s, h)
    if u < -_BARY_EPS or u > 1.0 + _BARY_EPS:
        return False
    q = _cross(s, e1)
    v = inv_det * _dot(d, q)
    if v < -_BARY_EPS or (u + v) > 1.0 + _BARY_EPS:
        return False
    t = inv_det * _dot(e2, q)
    return -_BARY_EPS <= t <= 1.0 + _BARY_EPS


def triangle_triangle_dist_sq(tri_a: Tri3, tri_b: Tri3) -> float:
    """Exact squared Euclidean distance between two 3D triangles (0.0 if intersecting/touching)."""
    a0, a1, a2 = tri_a
    b0, b1, b2 = tri_b

    # Non-coplanar intersection check: any edge of one triangle piercing the other triangle
    if (
        _segment_triangle_intersects(a0, a1, b0, b1, b2)
        or _segment_triangle_intersects(a1, a2, b0, b1, b2)
        or _segment_triangle_intersects(a2, a0, b0, b1, b2)
        or _segment_triangle_intersects(b0, b1, a0, a1, a2)
        or _segment_triangle_intersects(b1, b2, a0, a1, a2)
        or _segment_triangle_intersects(b2, b0, a0, a1, a2)
    ):
        return 0.0

    # Vertex-to-triangle distances (6 checks; also catches coplanar containment as 0.0)
    best = _point_triangle_dist_sq(a0, b0, b1, b2)
    if best == 0.0:
        return 0.0
    for pt, target in (
        (a1, tri_b),
        (a2, tri_b),
        (b0, tri_a),
        (b1, tri_a),
        (b2, tri_a),
    ):
        d = _point_triangle_dist_sq(pt, target[0], target[1], target[2])
        if d < best:
            best = d
            if best == 0.0:
                return 0.0

    # Edge-to-edge distances (9 checks; catches skew edges & coplanar edge crossings as 0.0)
    edges_a = ((a0, a1), (a1, a2), (a2, a0))
    edges_b = ((b0, b1), (b1, b2), (b2, b0))
    for p1, q1 in edges_a:
        for p2, q2 in edges_b:
            d = _segment_segment_dist_sq(p1, q1, p2, q2)
            if d < best:
                best = d
                if best == 0.0:
                    return 0.0

    return best


class _BVHNode:
    __slots__ = ("box", "left", "right", "tri_indices")

    def __init__(
        self,
        box: Box6,
        left: _BVHNode | None = None,
        right: _BVHNode | None = None,
        tri_indices: tuple[int, ...] = (),
    ) -> None:
        self.box = box
        self.left = left
        self.right = right
        self.tri_indices = tri_indices


class MeshBVH:
    """Bounding Volume Hierarchy over a triangle mesh for exact surface-to-surface distance queries."""

    def __init__(self, triangles: list[Tri3], tri_boxes: list[Box6], root: _BVHNode) -> None:
        self.triangles = triangles
        self.tri_boxes = tri_boxes
        self.root = root

    @property
    def triangle_count(self) -> int:
        return len(self.triangles)


def _triangle_has_positive_area(a: Vec3, b: Vec3, c: Vec3) -> bool:
    """Return True iff triangle (a, b, c) has strictly positive area under a scale-invariant check.

    Combines the dimensionless angle criterion `|u x v|^2 > rel_eps^2 * |u|^2 * |v|^2` with a
    coordinate-scale floating-point error bound `2 * (32 * eps_f64 * M)^2 * (|u|^2 + |v|^2)`
    (both L^4 and homogeneous of degree 4) so collinear triangles remain degenerate even after
    arbitrary 3D rotations and large translations without rejecting tiny valid triangles.
    """
    u = _sub(b, a)
    v = _sub(c, a)
    u2 = _dot(u, u)
    v2 = _dot(v, v)
    if u2 <= 0.0 or v2 <= 0.0:
        return False
    n = _cross(u, v)
    n2 = _dot(n, n)
    coord_scale = max(
        abs(a[0]), abs(a[1]), abs(a[2]),
        abs(b[0]), abs(b[1]), abs(b[2]),
        abs(c[0]), abs(c[1]), abs(c[2]),
    )
    delta = 32.0 * sys.float_info.epsilon * coord_scale
    tol_sq = max(_REL_EPS_SQ * u2 * v2, 2.0 * delta * delta * (u2 + v2))
    return n2 > tol_sq


def _float32_half_ulp(x: float) -> float:
    """Return half the IEEE-754 float32 ULP at scalar coordinate `x` (subnormal-safe)."""
    ax = abs(x)
    if ax == 0.0:
        return 2.0 ** -150
    return 2.0 ** (max(math.frexp(ax)[1] - 24, -149) - 1)


def _imported_triangle_has_area_from_origin(a: Vec3, b: Vec3, c: Vec3) -> bool:
    """Check whether triangle `(a, b, c)` has area exceeding float32 ULP error from origin `a`.

    Symmetric under swapping `b` and `c` because `|u_i*v_j - u_j*v_i|` and
    `_prod_err(i, j) + _prod_err(j, i)` are both invariant under `(u, du) <-> (v, dv)`.
    """
    if not _triangle_has_positive_area(a, b, c):
        return False

    u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    v = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
    du = (
        _float32_half_ulp(b[0]) + _float32_half_ulp(a[0]),
        _float32_half_ulp(b[1]) + _float32_half_ulp(a[1]),
        _float32_half_ulp(b[2]) + _float32_half_ulp(a[2]),
    )
    dv = (
        _float32_half_ulp(c[0]) + _float32_half_ulp(a[0]),
        _float32_half_ulp(c[1]) + _float32_half_ulp(a[1]),
        _float32_half_ulp(c[2]) + _float32_half_ulp(a[2]),
    )

    def _prod_err(i: int, j: int) -> float:
        return abs(u[i]) * dv[j] + abs(v[j]) * du[i] + du[i] * dv[j]

    return any(
        abs(u[i] * v[j] - u[j] * v[i]) > _prod_err(i, j) + _prod_err(j, i)
        for i, j in ((1, 2), (2, 0), (0, 1))
    )


def imported_triangle_has_area(a: Sequence[float], b: Sequence[float], c: Sequence[float]) -> bool:
    """Return True iff an imported float32-rounded triangle `(a, b, c)` has area exceeding float32 ULP noise.

    Evaluates all 3 vertices as origin (`(a, b, c)`, `(b, c, a)`, `(c, a, b)`) with symmetric
    edge-error bounds so the result is strictly invariant across all 6 vertex permutations
    without modifying vertex order or face normals.
    """
    va = _as_vec3(a)
    vb = _as_vec3(b)
    vc = _as_vec3(c)
    if not (_is_finite_vec3(va) and _is_finite_vec3(vb) and _is_finite_vec3(vc)):
        return False
    return any(
        _imported_triangle_has_area_from_origin(p, q, r)
        for p, q, r in ((va, vb, vc), (vb, vc, va), (vc, va, vb))
    )


def compute_local_assembly_frame(
    parts: Sequence[Mapping[str, Any]],
) -> tuple[Vec3, list[dict[str, Any]]]:
    """Shift all part `location_m` coordinates by a common float64 anchor without mutating inputs.

    Uses the first part's `location_m` (default `(0.0, 0.0, 0.0)`) as anchor (preserved for API compatibility).
    """
    if not parts:
        return (0.0, 0.0, 0.0), []
    raw_anchor = parts[0].get("location_m", (0.0, 0.0, 0.0))
    anchor: Vec3 = (float(raw_anchor[0]), float(raw_anchor[1]), float(raw_anchor[2]))
    shifted: list[dict[str, Any]] = []
    for part in parts:
        raw_loc = part.get("location_m", (0.0, 0.0, 0.0))
        local_loc = [
            float(raw_loc[0]) - anchor[0],
            float(raw_loc[1]) - anchor[1],
            float(raw_loc[2]) - anchor[2],
        ]
        cloned = dict(part)
        cloned["location_m"] = local_loc
        shifted.append(cloned)
    return anchor, shifted


def compute_order_independent_frame(
    parts: Sequence[Mapping[str, Any]],
) -> tuple[Vec3, dict[str, Vec3], dict[str, Vec3]]:
    """Compute an order-independent float64 frame origin and per-part offsets without mutating inputs.

    Uses the per-axis midpoint `(min + max) / 2` across all part `location_m` values so any
    permutation of `parts` yields identical `origin`, `locations`, and `offsets`.
    Returns `(origin, locations_by_id, offsets_by_id)`.
    """
    if not parts:
        return (0.0, 0.0, 0.0), {}, {}
    locations: dict[str, Vec3] = {}
    for part in parts:
        pid = str(part["id"]).strip()
        raw_loc = part.get("location_m", (0.0, 0.0, 0.0))
        locations[pid] = (float(raw_loc[0]), float(raw_loc[1]), float(raw_loc[2]))
    origin: Vec3 = tuple(
        (min(axis) + max(axis)) * 0.5 for axis in zip(*locations.values())
    )  # type: ignore[assignment]
    offsets: dict[str, Vec3] = {
        pid: (loc[0] - origin[0], loc[1] - origin[1], loc[2] - origin[2])
        for pid, loc in locations.items()
    }
    return origin, locations, offsets


def apply_float64_offset(local_vertices: Sequence[Sequence[float]], offset: Vec3) -> list[Vec3]:
    """Translate local vertices by a float64 `(dx, dy, dz)` offset without rounding through float32."""
    dx, dy, dz = float(offset[0]), float(offset[1]), float(offset[2])
    return [(float(x) + dx, float(y) + dy, float(z) + dz) for x, y, z in local_vertices]


def aabb_from_vertices_and_triangles(
    vertices: Sequence[Sequence[float]],
    triangles: Sequence[Sequence[int]],
) -> AABB3:
    """Compute float64 AABB over vertices used by positive-area triangles (fallback: all vertices)."""
    if vertices and triangles:
        try:
            pos_tris, _ = filter_positive_area_triangles(vertices, triangles)
        except Exception:
            pos_tris = []
        if pos_tris:
            used_idx = {i for t in pos_tris for i in t}
            pts = [_as_vec3(vertices[i]) for i in used_idx]
            return (
                (min(p[0] for p in pts), min(p[1] for p in pts), min(p[2] for p in pts)),
                (max(p[0] for p in pts), max(p[1] for p in pts), max(p[2] for p in pts)),
            )
    pts_all = [_as_vec3(v) for v in vertices]
    return (
        (min(p[0] for p in pts_all), min(p[1] for p in pts_all), min(p[2] for p in pts_all)),
        (max(p[0] for p in pts_all), max(p[1] for p in pts_all), max(p[2] for p in pts_all)),
    )


def filter_positive_area_triangles(
    vertices: Sequence[Sequence[float]],
    triangles: Sequence[Sequence[int]],
) -> tuple[list[tuple[int, int, int]], int]:
    """Filter out zero-area / collinear triangles using the scale-invariant relative area test.

    Returns `(positive_triangles, degenerate_count)`. Validates finiteness of all vertices
    and bounds of all triangle indices.
    """
    verts: list[Vec3] = []
    for idx, v in enumerate(vertices):
        vec = _as_vec3(v)
        if not _is_finite_vec3(vec):
            raise ValueError(f"Non-finite vertex coordinate at index {idx}: {vec}")
        verts.append(vec)

    n_verts = len(verts)
    positive: list[tuple[int, int, int]] = []
    degenerate_count = 0
    for t_idx, tri in enumerate(triangles):
        i0, i1, i2 = int(tri[0]), int(tri[1]), int(tri[2])
        if not (0 <= i0 < n_verts and 0 <= i1 < n_verts and 0 <= i2 < n_verts):
            raise ValueError(f"Triangle {t_idx} index out of range: {(i0, i1, i2)} (n_verts={n_verts})")
        if _triangle_has_positive_area(verts[i0], verts[i1], verts[i2]):
            positive.append((i0, i1, i2))
        else:
            degenerate_count += 1
    return positive, degenerate_count


def build_mesh_bvh(
    vertices: Sequence[Sequence[float]],
    triangles: Sequence[Sequence[int]],
    *,
    leaf_size: int = 4,
    ignore_degenerate: bool = False,
) -> MeshBVH:
    """Build a reusable BVH from world-space vertices and triangle index triples.

    When `ignore_degenerate=True`, zero-area / collinear triangles are excluded from the BVH
    so degenerate stray geometry cannot forge false surface contact; raises ValueError if no
    positive-area triangles remain. Defaults to `False` for generic collinear distance callers.
    """
    if not vertices or not triangles:
        raise ValueError("Cannot build MeshBVH from an empty mesh (0 vertices or 0 triangles)")

    verts: list[Vec3] = []
    for idx, v in enumerate(vertices):
        vec = _as_vec3(v)
        if not _is_finite_vec3(vec):
            raise ValueError(f"Non-finite vertex coordinate at index {idx}: {vec}")
        verts.append(vec)

    n_verts = len(verts)
    tri_list: list[Tri3] = []
    tri_boxes: list[Box6] = []
    centroids: list[Vec3] = []
    for t_idx, tri in enumerate(triangles):
        i0, i1, i2 = int(tri[0]), int(tri[1]), int(tri[2])
        if not (0 <= i0 < n_verts and 0 <= i1 < n_verts and 0 <= i2 < n_verts):
            raise ValueError(f"Triangle {t_idx} index out of range: {(i0, i1, i2)} (n_verts={n_verts})")
        v0, v1, v2 = verts[i0], verts[i1], verts[i2]
        if ignore_degenerate and not _triangle_has_positive_area(v0, v1, v2):
            continue
        tri_list.append((v0, v1, v2))
        tri_boxes.append(
            (
                min(v0[0], v1[0], v2[0]),
                min(v0[1], v1[1], v2[1]),
                min(v0[2], v1[2], v2[2]),
                max(v0[0], v1[0], v2[0]),
                max(v0[1], v1[1], v2[1]),
                max(v0[2], v1[2], v2[2]),
            )
        )
        centroids.append(
            (
                (v0[0] + v1[0] + v2[0]) / 3.0,
                (v0[1] + v1[1] + v2[1]) / 3.0,
                (v0[2] + v1[2] + v2[2]) / 3.0,
            )
        )

    if not tri_list:
        raise ValueError("Cannot build MeshBVH: mesh has 0 triangles with positive area")

    def _union_box(indices: list[int]) -> Box6:
        b0 = tri_boxes[indices[0]]
        x0, y0, z0, x1, y1, z1 = b0
        for i in indices[1:]:
            b = tri_boxes[i]
            if b[0] < x0:
                x0 = b[0]
            if b[1] < y0:
                y0 = b[1]
            if b[2] < z0:
                z0 = b[2]
            if b[3] > x1:
                x1 = b[3]
            if b[4] > y1:
                y1 = b[4]
            if b[5] > z1:
                z1 = b[5]
        return (x0, y0, z0, x1, y1, z1)

    def _build(indices: list[int]) -> _BVHNode:
        box = _union_box(indices)
        if len(indices) <= leaf_size:
            return _BVHNode(box=box, tri_indices=tuple(indices))
        spans = (box[3] - box[0], box[4] - box[1], box[5] - box[2])
        axis = 0 if (spans[0] >= spans[1] and spans[0] >= spans[2]) else (1 if spans[1] >= spans[2] else 2)
        indices.sort(key=lambda idx: centroids[idx][axis])
        mid = len(indices) // 2
        return _BVHNode(box=box, left=_build(indices[:mid]), right=_build(indices[mid:]))

    root = _build(list(range(len(tri_list))))
    return MeshBVH(triangles=tri_list, tri_boxes=tri_boxes, root=root)


def mesh_surface_distance(bvh_a: MeshBVH, bvh_b: MeshBVH) -> float:
    """Compute exact minimum Euclidean distance between two triangle mesh surfaces using BVH pruning.

    Returns 0.0 when surfaces intersect or touch. Never allocates all triangle pairs at once.
    """
    if bvh_a.triangle_count == 0 or bvh_b.triangle_count == 0:
        raise ValueError("Cannot compute mesh_surface_distance on an empty MeshBVH")

    tris_a, boxes_a = bvh_a.triangles, bvh_a.tri_boxes
    tris_b, boxes_b = bvh_b.triangles, bvh_b.tri_boxes

    best_sq = math.inf
    counter = 0
    heap: list[tuple[float, int, _BVHNode, _BVHNode]] = [
        (_box_dist_sq(bvh_a.root.box, bvh_b.root.box), counter, bvh_a.root, bvh_b.root)
    ]

    while heap:
        lb_sq, _, na, nb = heapq.heappop(heap)
        if lb_sq >= best_sq:
            break

        a_leaf = na.left is None
        b_leaf = nb.left is None
        if a_leaf and b_leaf:
            for ia in na.tri_indices:
                ba = boxes_a[ia]
                ta = tris_a[ia]
                for ib in nb.tri_indices:
                    if _box_dist_sq(ba, boxes_b[ib]) >= best_sq:
                        continue
                    d_sq = triangle_triangle_dist_sq(ta, tris_b[ib])
                    if d_sq < best_sq:
                        best_sq = d_sq
                        if best_sq == 0.0:
                            return 0.0
            continue

        if a_leaf:
            split_a = False
        elif b_leaf:
            split_a = True
        else:
            vol_a = (na.box[3] - na.box[0]) + (na.box[4] - na.box[1]) + (na.box[5] - na.box[2])
            vol_b = (nb.box[3] - nb.box[0]) + (nb.box[4] - nb.box[1]) + (nb.box[5] - nb.box[2])
            split_a = vol_a >= vol_b

        if split_a:
            assert na.left is not None and na.right is not None
            for child in (na.left, na.right):
                d_sq = _box_dist_sq(child.box, nb.box)
                if d_sq < best_sq:
                    counter += 1
                    heapq.heappush(heap, (d_sq, counter, child, nb))
        else:
            assert nb.left is not None and nb.right is not None
            for child in (nb.left, nb.right):
                d_sq = _box_dist_sq(na.box, child.box)
                if d_sq < best_sq:
                    counter += 1
                    heapq.heappush(heap, (d_sq, counter, na, child))

    if not math.isfinite(best_sq):
        raise ValueError("Failed to compute finite mesh surface distance")
    return math.sqrt(max(0.0, best_sq))


def aabb_gap_and_overlap_tuples(
    a_min: Sequence[float], a_max: Sequence[float], b_min: Sequence[float], b_max: Sequence[float]
) -> tuple[float, float]:
    """Pure-Python AABB gap (m) and overlap volume ratio of the smaller AABB."""
    dx = max(0.0, max(float(a_min[0]) - float(b_max[0]), float(b_min[0]) - float(a_max[0])))
    dy = max(0.0, max(float(a_min[1]) - float(b_max[1]), float(b_min[1]) - float(a_max[1])))
    dz = max(0.0, max(float(a_min[2]) - float(b_max[2]), float(b_min[2]) - float(a_max[2])))
    gap = math.sqrt(dx * dx + dy * dy + dz * dz)

    ox = max(0.0, min(float(a_max[0]), float(b_max[0])) - max(float(a_min[0]), float(b_min[0])))
    oy = max(0.0, min(float(a_max[1]), float(b_max[1])) - max(float(a_min[1]), float(b_min[1])))
    oz = max(0.0, min(float(a_max[2]), float(b_max[2])) - max(float(a_min[2]), float(b_min[2])))
    ov_vol = ox * oy * oz
    vol_a = max(1e-12, (float(a_max[0]) - float(a_min[0])) * (float(a_max[1]) - float(a_min[1])) * (float(a_max[2]) - float(a_min[2])))
    vol_b = max(1e-12, (float(b_max[0]) - float(b_min[0])) * (float(b_max[1]) - float(b_min[1])) * (float(b_max[2]) - float(b_min[2])))
    return gap, ov_vol / min(vol_a, vol_b)


def evaluate_part_contact(
    *,
    part_id: str,
    parent_id: str,
    child_bvh: MeshBVH,
    parent_bvh: MeshBVH,
    child_aabb: tuple[Sequence[float], Sequence[float]],
    parent_aabb: tuple[Sequence[float], Sequence[float]],
    max_parent_gap_m: float,
    max_part_overlap_ratio: float,
    gap_eps_m: float = DEFAULT_GAP_EPS_M,
) -> dict[str, Any]:
    """Audit a single parent-child pair using exact mesh surface distance + AABB overlap warning.

    Validates all numeric thresholds up front (rejecting NaN, +/-inf, bool, negative, out-of-range).
    """
    tol = validate_finite_number(max_parent_gap_m, "max_parent_gap_m", min_value=0.0)
    ov_limit = validate_finite_number(max_part_overlap_ratio, "max_part_overlap_ratio", min_value=0.0, max_value=1.0)
    eps = validate_finite_number(gap_eps_m, "gap_eps_m", min_value=0.0)

    aabb_gap_m, ov_ratio = aabb_gap_and_overlap_tuples(child_aabb[0], child_aabb[1], parent_aabb[0], parent_aabb[1])
    if not (math.isfinite(aabb_gap_m) and math.isfinite(ov_ratio)):
        raise ValueError(f"Non-finite AABB bounds for contact {part_id}->{parent_id}")

    failures: list[str] = []
    warnings: list[str] = []

    try:
        mesh_gap_m = mesh_surface_distance(child_bvh, parent_bvh)
    except Exception as exc:
        reason = f"unmeasurable_contact:{part_id}->{parent_id} reason={exc}"
        failures.append(reason)
        return {
            "contact": {
                "part": part_id,
                "parent": parent_id,
                "gap_m": None,
                "mesh_gap_m": None,
                "aabb_gap_m": round(aabb_gap_m, 7),
                "max_parent_gap_m": tol,
                "measurement_method": "mesh_triangle_bvh_distance",
                "overlap_ratio": round(ov_ratio, 4),
            },
            "failures": failures,
            "warnings": warnings,
        }

    if mesh_gap_m > tol + eps:
        failures.append(
            f"floating_part:{part_id}->{parent_id} mesh_gap={mesh_gap_m:.6f}m > "
            f"max_parent_gap={tol:.6f}m (aabb_gap={aabb_gap_m:.6f}m)"
        )
    if ov_ratio > ov_limit:
        warnings.append(
            f"high_overlap:{part_id}->{parent_id} overlap_ratio={ov_ratio:.3f} > {ov_limit}"
        )

    return {
        "contact": {
            "part": part_id,
            "parent": parent_id,
            "gap_m": round(mesh_gap_m, 7),
            "mesh_gap_m": round(mesh_gap_m, 7),
            "aabb_gap_m": round(aabb_gap_m, 7),
            "max_parent_gap_m": tol,
            "measurement_method": "mesh_triangle_bvh_distance",
            "overlap_ratio": round(ov_ratio, 4),
        },
        "failures": failures,
        "warnings": warnings,
    }


def validate_manifest_parts(manifest: Mapping[str, Any]) -> dict[str, Any]:
    """Validate part IDs, parent references, and parent cycles before mesh generation (order-independent).

    Allows parentless roots (parent omitted or None), multiple roots, sibling convergence, and
    child-before-parent declarations. Rejects empty/non-string IDs, duplicate IDs, self-references,
    undefined parent IDs, and parent cycles of length >= 2 (including cycles disconnected from roots).
    """
    errors: list[str] = []
    if not isinstance(manifest, Mapping):
        return {
            "ok": False,
            "errors": ["invalid_manifest: manifest root must be a mapping/object"],
            "part_ids": [],
            "expected_contact_count": 0,
        }

    raw_parts = manifest.get("parts")
    if not isinstance(raw_parts, list) or len(raw_parts) == 0:
        return {
            "ok": False,
            "errors": ["empty_manifest: 'parts' must be a non-empty list"],
            "part_ids": [],
            "expected_contact_count": 0,
        }

    defined_ids: set[str] = set()
    ordered_ids: list[str] = []
    valid_entries: list[tuple[str, Any]] = []

    # Pass 1: collect all valid unique IDs (supports child declared before parent)
    for idx, part in enumerate(raw_parts):
        if not isinstance(part, Mapping):
            errors.append(f"invalid_part: entry #{idx + 1} must be a mapping/object")
            continue
        raw_id = part.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            errors.append(f"invalid_part_id: entry #{idx + 1} has missing/empty id={raw_id!r}")
            continue
        pid = raw_id.strip()
        if pid in defined_ids:
            errors.append(f"duplicate_part_id: part={pid}")
            continue
        if "reproject_uv" in part and type(part["reproject_uv"]) is not bool:
            errors.append(
                f"invalid_reproject_uv: part={pid} reproject_uv must be a boolean "
                f"(got {type(part['reproject_uv']).__name__}: {part['reproject_uv']!r})"
            )
        defined_ids.add(pid)
        ordered_ids.append(pid)
        valid_entries.append((pid, part.get("parent")))

    # Pass 2: validate all parent references & build normalized child -> parent map
    expected_contacts = 0
    parent_of: dict[str, str | None] = {}
    for pid, raw_parent in valid_entries:
        if raw_parent is None:
            parent_of[pid] = None
            continue
        if not isinstance(raw_parent, str) or not raw_parent.strip():
            errors.append(f"invalid_parent_id: part={pid} parent={raw_parent!r}")
            parent_of[pid] = None
            continue
        parent_id = raw_parent.strip()
        if parent_id == pid:
            errors.append(f"self_parent: part={pid} parent={parent_id}")
            parent_of[pid] = None
            continue
        if parent_id not in defined_ids:
            errors.append(f"missing_parent: part={pid} parent={parent_id}")
            parent_of[pid] = None
            continue
        parent_of[pid] = parent_id
        expected_contacts += 1

    # Pass 3: detect parent cycles starting from every node (catches disconnected cycles too)
    done: set[str] = set()
    for start in ordered_ids:
        if start in done:
            continue
        path: list[str] = []
        index: dict[str, int] = {}
        node: str | None = start
        while node is not None and node not in done:
            if node in index:
                cycle = path[index[node] :] + [node]
                errors.append("parent_cycle: " + " -> ".join(cycle))
                break
            index[node] = len(path)
            path.append(node)
            node = parent_of.get(node)
        done.update(path)

    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "part_ids": ordered_ids,
        "expected_contact_count": expected_contacts,
    }


def validate_mesh_has_positive_area(
    vertices: Sequence[Sequence[float]],
    triangles: Sequence[Sequence[int]],
    part_id: str,
) -> tuple[bool, str | None]:
    """Verify that a mesh has at least one finite triangle with positive area (scale-invariant).

    Uses the dimensionless relative cross-product test `|u x v|^2 > rel_eps^2 * |u|^2 * |v|^2`
    so thin planar meshes with positive area pass while collinear / collapsed meshes fail.
    Generic `build_mesh_bvh()` and `mesh_surface_distance()` still support collinear inputs.
    """
    if not vertices or not triangles:
        return False, f"empty_mesh: part={part_id} has {len(vertices)} vertices and {len(triangles)} triangles"

    verts: list[Vec3] = []
    for idx, v in enumerate(vertices):
        vec = _as_vec3(v)
        if not _is_finite_vec3(vec):
            return False, f"non_finite_mesh: part={part_id} vertex #{idx} has non-finite coordinate {vec}"
        verts.append(vec)

    n_verts = len(verts)
    positive_tris = 0
    for t_idx, tri in enumerate(triangles):
        i0, i1, i2 = int(tri[0]), int(tri[1]), int(tri[2])
        if not (0 <= i0 < n_verts and 0 <= i1 < n_verts and 0 <= i2 < n_verts):
            return False, f"invalid_mesh_indices: part={part_id} triangle #{t_idx} index out of range {(i0, i1, i2)}"
        if _triangle_has_positive_area(verts[i0], verts[i1], verts[i2]):
            positive_tris += 1

    if positive_tris == 0:
        return (
            False,
            f"degenerate_mesh: part={part_id} has 0 triangles with positive area "
            f"(total_triangles={len(triangles)})",
        )
    return True, None


def _get_commit_thread_lock(lock_key: str) -> threading.Lock:
    with _COMMIT_THREAD_LOCKS_GUARD:
        lk = _COMMIT_THREAD_LOCKS.get(lock_key)
        if lk is None:
            lk = threading.Lock()
            _COMMIT_THREAD_LOCKS[lock_key] = lk
        return lk


def _resolve_commit_lock_path(target_dir: Path, lock_path: Path | None = None) -> Path:
    if lock_path is not None:
        return Path(lock_path).resolve()
    resolved = Path(target_dir).resolve()
    # Anchor the lock file directly to the destination path rather than TEMP/TMP/TMPDIR
    # so independent processes with separate temp directories always share the exact same lock,
    # while keeping `target_dir` itself free of dotfiles whenever its parent is writable.
    if resolved.parent != resolved and resolved.name:
        return resolved.parent / f".{resolved.name}.multiview_qa_publish.lock"
    return resolved / ".multiview_qa_publish.lock"


def _common_destination_dir(staged_to_final: Mapping[str, tuple[Path, Path]]) -> Path:
    parents = [str(Path(final).resolve().parent) for _staged, final in staged_to_final.values()]
    if not parents:
        return Path.cwd().resolve()
    try:
        return Path(os.path.commonpath(parents)).resolve()
    except ValueError:
        return Path(parents[0]).resolve()


@contextmanager
def output_commit_lock(
    target_dir: Path,
    *,
    timeout: float = DEFAULT_COMMIT_LOCK_TIMEOUT_SEC,
    lock_path: Path | None = None,
) -> Iterator[Path]:
    """Cross-process + multi-thread exclusive lock serializing output publication to `target_dir`.

    Always uses the single canonical lock path returned by `_resolve_commit_lock_path()` (default
    `<target_dir.parent>/.<target_dir.name>.multiview_qa_publish.lock`, or an explicit shared
    `lock_path` agreed on by all participating processes). Never switches to a fallback path or
    TEMP on `PermissionError`: if the lock cannot be opened or acquired, raises
    `OutputCommitLockDeniedError` / `OutputCommitLockError` / `OutputCommitLockTimeoutError`
    before any backup or final-file modification occurs.
    """
    resolved_target = Path(target_dir).resolve()
    lpath = _resolve_commit_lock_path(resolved_target, lock_path=lock_path)
    lock_key = os.path.normcase(str(lpath))
    tlock = _get_commit_thread_lock(lock_key)

    wait_sec = max(0.0, float(timeout))
    deadline = time.monotonic() + wait_sec
    if not tlock.acquire(timeout=wait_sec):
        raise OutputCommitLockTimeoutError(
            f"Timed out after {wait_sec:.2f}s waiting for in-process publish lock '{lpath}' for '{target_dir}'"
        )

    fd: int | None = None
    os_locked = False
    try:
        try:
            lpath.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(lpath), os.O_CREAT | os.O_RDWR, 0o600)
        except PermissionError as exc:
            raise OutputCommitLockDeniedError(
                f"Permission denied opening publish lock '{lpath}' for '{target_dir}': {exc}"
            ) from exc
        except OSError as exc:
            raise OutputCommitLockError(
                f"Failed to open publish lock '{lpath}' for '{target_dir}': {exc}"
            ) from exc

        if os.name == "nt":
            if os.fstat(fd).st_size == 0:
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, b"\x00")
        sleep_s = 0.005
        while True:
            try:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                os_locked = True
                break
            except OSError as exc:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise OutputCommitLockTimeoutError(
                        f"Timed out after {wait_sec:.2f}s acquiring OS publish lock '{lpath}' for '{target_dir}': {exc}"
                    ) from exc
                time.sleep(min(sleep_s, remaining))
                sleep_s = min(0.05, sleep_s * 1.5)
        yield lpath
    finally:
        if os_locked and fd is not None:
            try:
                if os.name == "nt":
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        tlock.release()


def _replace_with_retry(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(5):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 4:
                raise
            time.sleep(0.01 * (attempt + 1))


def commit_staged_outputs(
    staged_to_final: Mapping[str, tuple[Path, Path]],
    backup_dir: Path,
    *,
    lock_timeout: float = DEFAULT_COMMIT_LOCK_TIMEOUT_SEC,
    acquire_lock: bool = True,
    lock_path: Path | None = None,
) -> dict[str, str]:
    """Atomically move validated staged output files into their final destinations with rollback.

    Acquires an exclusive per-destination lock (unless `acquire_lock=False` when the caller
    already holds `output_commit_lock`), verifies every staged file exists and is non-empty
    before modifying any final target, backs up existing final files, and replaces them cleanly.

    If a replacement fails mid-commit:
    - Removes only newly created final files that did not exist before.
    - Restores only pre-existing final files that were actually replaced.
    - If rollback succeeds completely, cleans up `backup_dir` and re-raises the original error.
    - If any backup fails to restore, preserves the unrecovered `.bak` file(s) inside `backup_dir`
      and raises `RollbackIncompleteError` naming both the original failure and the backup location.
    """
    # 1. Pre-validate all staged files before acquiring lock or touching any final output
    for key, (staged, _final) in staged_to_final.items():
        sp = Path(staged)
        if not sp.is_file():
            raise RuntimeError(f"Staged output '{key}' is missing: {sp}")
        if sp.stat().st_size <= 0:
            raise RuntimeError(f"Staged output '{key}' is empty (0 bytes): {sp}")

    def _run_commit() -> dict[str, str]:
        bdir = Path(backup_dir)
        bdir.mkdir(parents=True, exist_ok=True)

        backups: dict[str, tuple[Path, Path]] = {}
        replaced_keys: list[str] = []
        newly_created: list[Path] = []
        committed: dict[str, str] = {}
        preserve_backup_dir = False

        try:
            # 2. Back up any pre-existing final files on the same filesystem
            for key, (_staged, final) in staged_to_final.items():
                fp = Path(final)
                if fp.is_file():
                    bkp = bdir / f"{key}.bak"
                    shutil.copy2(fp, bkp)
                    backups[key] = (bkp, fp)

            # 3. Replace final files one by one
            for key, (staged, final) in staged_to_final.items():
                sp = Path(staged)
                fp = Path(final)
                existed_before = key in backups
                _replace_with_retry(sp, fp)
                if existed_before:
                    replaced_keys.append(key)
                else:
                    newly_created.append(fp)
                committed[key] = str(fp)
        except Exception as commit_exc:
            rollback_failures: list[dict[str, str]] = []
            # Remove only files newly created during this aborted commit
            for created_p in reversed(newly_created):
                try:
                    created_p.unlink(missing_ok=True)
                except OSError as unlink_exc:
                    rollback_failures.append(
                        {"key": created_p.name, "backup": "", "target": str(created_p), "error": str(unlink_exc)}
                    )

            # Restore ONLY pre-existing files that were actually replaced before the error
            unrecovered_keys: set[str] = set()
            for key in reversed(replaced_keys):
                bkp, orig = backups[key]
                if not bkp.is_file():
                    unrecovered_keys.add(key)
                    rollback_failures.append(
                        {"key": key, "backup": str(bkp), "target": str(orig), "error": "backup file missing"}
                    )
                    continue
                try:
                    _replace_with_retry(bkp, orig)
                except OSError as rep_exc:
                    try:
                        shutil.copy2(bkp, orig)
                        try:
                            bkp.unlink(missing_ok=True)
                        except OSError:
                            pass
                    except OSError as copy_exc:
                        unrecovered_keys.add(key)
                        rollback_failures.append(
                            {
                                "key": key,
                                "backup": str(bkp),
                                "target": str(orig),
                                "error": f"replace failed ({rep_exc}); copy failed ({copy_exc})",
                            }
                        )

            if rollback_failures:
                preserve_backup_dir = True
                # Clean up unnecessary backups for keys that were never modified or already restored,
                # keeping unrecovered backup files intact on disk for manual recovery.
                for key, (bkp, _orig) in backups.items():
                    if key not in unrecovered_keys:
                        try:
                            bkp.unlink(missing_ok=True)
                        except OSError:
                            pass
                failed_keys = [rf["key"] for rf in rollback_failures]
                raise RollbackIncompleteError(
                    f"Output commit failed ({commit_exc}) and rollback could not restore {failed_keys}; "
                    f"preserved unrecovered backup(s) in '{bdir}'",
                    original_error=commit_exc,
                    rollback_failures=rollback_failures,
                    preserved_backup_dir=bdir,
                ) from commit_exc
            raise
        finally:
            if not preserve_backup_dir:
                shutil.rmtree(bdir, ignore_errors=True)

        return committed

    if not acquire_lock:
        return _run_commit()

    dest_dir = _common_destination_dir(staged_to_final)
    with output_commit_lock(dest_dir, timeout=lock_timeout, lock_path=lock_path):
        return _run_commit()


def evaluate_assembly_geometry(
    part_aabbs: Mapping[str, tuple[Sequence[float], Sequence[float]]],
    qa_cfg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Evaluate post-grounding world-space AABBs against overall and per-part QA rules.

    Validates `qa_cfg` strictly up front. All numeric comparisons use full floating-point precision;
    rounding is applied only when formatting display strings and serializable report fields.
    """
    validated_qa = validate_qa_config(qa_cfg)
    if not part_aabbs:
        return {
            "overall_min_m": [0.0, 0.0, 0.0],
            "overall_max_m": [0.0, 0.0, 0.0],
            "dimensions_m": [0.0, 0.0, 0.0],
            "z_min_m": 0.0,
            "parts": {},
            "checks": {},
            "failures": ["empty_assembly: no parts provided for geometry QA"],
        }

    normalized: dict[str, AABB3] = {}
    parts_report: dict[str, dict[str, Any]] = {}
    for pid, (raw_min, raw_max) in part_aabbs.items():
        p_min = _as_vec3(raw_min)
        p_max = _as_vec3(raw_max)
        if not (_is_finite_vec3(p_min) and _is_finite_vec3(p_max)):
            raise ValueError(f"Non-finite AABB bounds for part '{pid}': min={p_min}, max={p_max}")
        normalized[str(pid)] = (p_min, p_max)
        size_raw = (p_max[0] - p_min[0], p_max[1] - p_min[1], p_max[2] - p_min[2])
        parts_report[str(pid)] = {
            "z_min_m": round(p_min[2], 6),
            "z_max_m": round(p_max[2], 6),
            "world_size_m": [round(size_raw[0], 6), round(size_raw[1], 6), round(size_raw[2], 6)],
        }

    all_mins = [a[0] for a in normalized.values()]
    all_maxs = [a[1] for a in normalized.values()]
    g_min = (
        min(v[0] for v in all_mins),
        min(v[1] for v in all_mins),
        min(v[2] for v in all_mins),
    )
    g_max = (
        max(v[0] for v in all_maxs),
        max(v[1] for v in all_maxs),
        max(v[2] for v in all_maxs),
    )
    dims = (g_max[0] - g_min[0], g_max[1] - g_min[1], g_max[2] - g_min[2])

    failures: list[str] = []
    checks: dict[str, Any] = {}

    # 1. Overall assembly ground check (measured from post-grounding world AABBs)
    max_z_abs = validated_qa["max_z_min_abs_m"]
    overall_ok = math.isfinite(g_min[2]) and abs(g_min[2]) <= max_z_abs
    overall_reason: str | None = None
    if not overall_ok:
        overall_reason = (
            f"ground_contact: overall z_min={g_min[2]:.6f}m expected=0.000000m "
            f"(tolerance={max_z_abs:.6f}m)"
        )
        failures.append(overall_reason)
    checks["overall_ground"] = {
        "passed": overall_ok,
        "measured_z_min_m": round(g_min[2], 6),
        "expected_z_min_m": 0.0,
        "tolerance_m": max_z_abs,
        "reason": overall_reason,
    }

    # 2. Optional part-specific ground contact check (e.g., ground_part: keyboard_base)
    ground_part = validated_qa.get("ground_part")
    if ground_part is not None:
        ground_tol = validated_qa["ground_tolerance_m"]
        if ground_part not in normalized:
            reason = (
                f"missing_ground_part: part='{ground_part}' not found in assembled parts "
                f"{sorted(normalized.keys())}"
            )
            failures.append(reason)
            checks["ground_part"] = {
                "passed": False,
                "part": ground_part,
                "measured_z_min_m": None,
                "expected_z_min_m": 0.0,
                "tolerance_m": ground_tol,
                "reason": reason,
            }
        else:
            measured_z = normalized[ground_part][0][2]
            part_ground_ok = math.isfinite(measured_z) and abs(measured_z) <= ground_tol
            reason = None
            if not part_ground_ok:
                reason = (
                    f"part_ground_contact: part={ground_part} measured_z_min={measured_z:.6f}m "
                    f"expected=0.000000m (tolerance={ground_tol:.6f}m)"
                )
                failures.append(reason)
            checks["ground_part"] = {
                "passed": part_ground_ok,
                "part": ground_part,
                "measured_z_min_m": round(measured_z, 6),
                "expected_z_min_m": 0.0,
                "tolerance_m": ground_tol,
                "reason": reason,
            }

    # 3. Optional part-specific world-axis dimension check (e.g., dimension_part: hinge)
    dim_part = validated_qa.get("dimension_part")
    if dim_part is not None:
        expected_list = validated_qa["expected_world_size_m"]
        size_tol = validated_qa["size_tolerance_m"]
        if dim_part not in normalized:
            reason = (
                f"missing_dimension_part: part='{dim_part}' not found in assembled parts "
                f"{sorted(normalized.keys())}"
            )
            failures.append(reason)
            checks["dimension_part"] = {
                "passed": False,
                "part": dim_part,
                "measured_world_size_m": None,
                "expected_world_size_m": expected_list,
                "tolerance_m": size_tol,
                "reason": reason,
            }
        else:
            p_min, p_max = normalized[dim_part]
            measured_size = (p_max[0] - p_min[0], p_max[1] - p_min[1], p_max[2] - p_min[2])
            expected_size = _as_vec3(expected_list)
            bad_axes: list[str] = []
            for axis_label, m_val, e_val in zip(("X", "Y", "Z"), measured_size, expected_size):
                if abs(m_val - e_val) > size_tol:
                    bad_axes.append(f"{axis_label}={m_val:.6f}m!=expected {e_val:.6f}m")
            dim_ok = len(bad_axes) == 0
            reason = None
            if not dim_ok:
                reason = (
                    f"part_world_size: part={dim_part} "
                    f"measured={[round(v, 6) for v in measured_size]}m "
                    f"expected={[round(v, 6) for v in expected_size]}m "
                    f"mismatched=[{', '.join(bad_axes)}] (tolerance={size_tol:.6f}m)"
                )
                failures.append(reason)
            checks["dimension_part"] = {
                "passed": dim_ok,
                "part": dim_part,
                "measured_world_size_m": [round(v, 6) for v in measured_size],
                "expected_world_size_m": [round(v, 6) for v in expected_size],
                "tolerance_m": size_tol,
                "reason": reason,
            }

    return {
        "overall_min_m": [round(g_min[0], 6), round(g_min[1], 6), round(g_min[2], 6)],
        "overall_max_m": [round(g_max[0], 6), round(g_max[1], 6), round(g_max[2], 6)],
        "dimensions_m": [round(dims[0], 5), round(dims[1], 5), round(dims[2], 5)],
        "z_min_m": round(g_min[2], 6),
        "parts": parts_report,
        "checks": checks,
        "failures": failures,
    }
