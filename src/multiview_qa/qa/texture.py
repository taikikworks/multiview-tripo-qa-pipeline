"""Quantitative PBR texture set QA (resolution, power-of-two, flat-color, normal-map unit length)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

EXPECTED_MAP_SUFFIXES = {
    "albedo": ("_albedo", "_basecolor", "_color", "_diffuse"),
    "normal": ("_normal", "_nrm"),
    "roughness": ("_roughness", "_rgh"),
    "metallic_smoothness": ("_metallicsmoothness", "_orm", "_metallic"),
    "ao": ("_ao", "_occlusion"),
    "coat": ("_coatmask", "_coat"),
}


def _is_pow2(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def _classify_map(stem: str) -> str | None:
    low = stem.lower()
    for role, suffixes in EXPECTED_MAP_SUFFIXES.items():
        if any(low.endswith(s) or s in low for s in suffixes):
            return role
    return None


def inspect_texture_dir(tex_dir: Path, *, expected_res: int | None = None) -> dict[str, Any]:
    path = Path(tex_dir).resolve()
    if not path.is_dir():
        raise FileNotFoundError(f"Texture directory not found: {path}")

    files = sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".tga"))
    maps: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    warnings: list[str] = []
    resolutions: set[tuple[int, int]] = set()
    found_roles: set[str] = set()

    if not files:
        return {
            "verdict": "FAIL",
            "texture_dir": str(path),
            "maps": {},
            "failures": ["No texture images found in directory"],
            "warnings": [],
        }

    for f in files:
        role = _classify_map(f.stem)
        if role:
            found_roles.add(role)
        with Image.open(f) as im:
            mode = im.mode
            w, h = im.size
            arr = np.asarray(im.convert("RGBA"), dtype=np.float32) / 255.0
        resolutions.add((w, h))
        rgb = arr[:, :, :3]
        alpha = arr[:, :, 3]
        std_rgb = float(rgb.std())
        mean_rgb = [round(float(v), 4) for v in rgb.mean(axis=(0, 1))]
        black_ratio = float(np.all(rgb < 0.01, axis=2).mean())

        entry: dict[str, Any] = {
            "file": f.name,
            "role": role or "unknown",
            "mode": mode,
            "width": w,
            "height": h,
            "power_of_two": _is_pow2(w) and _is_pow2(h),
            "mean_rgb": mean_rgb,
            "std_rgb": round(std_rgb, 5),
            "near_black_ratio": round(black_ratio, 5),
        }

        if not entry["power_of_two"]:
            warnings.append(f"{f.name}: non-power-of-two dimensions {w}x{h}")
        if expected_res is not None and (w != expected_res or h != expected_res):
            failures.append(f"{f.name}: expected {expected_res}x{expected_res}, got {w}x{h}")

        if role == "albedo":
            if std_rgb < 0.005:
                warnings.append(f"{f.name}: Albedo appears nearly flat/solid color (std={std_rgb:.4f})")
            if black_ratio > 0.35:
                failures.append(f"{f.name}: Excessive near-black Albedo area ({black_ratio:.1%}) — possible bake error")

        if role == "normal":
            # Tangent-space normal map sanity: decode [0,1] -> [-1,1], check Z > 0 and vector length ~ 1.0
            nx = rgb[:, :, 0] * 2.0 - 1.0
            ny = rgb[:, :, 1] * 2.0 - 1.0
            nz = rgb[:, :, 2] * 2.0 - 1.0
            vlen = np.sqrt(nx * nx + ny * ny + nz * nz)
            bad_len_ratio = float((np.abs(vlen - 1.0) > 0.25).mean())
            neg_z_ratio = float((nz <= 0.0).mean())
            entry["normal_bad_length_ratio"] = round(bad_len_ratio, 5)
            entry["normal_negative_z_ratio"] = round(neg_z_ratio, 5)
            if bad_len_ratio > 0.10:
                failures.append(f"{f.name}: Invalid tangent-space normal vector lengths ({bad_len_ratio:.1%})")
            if neg_z_ratio > 0.05:
                failures.append(f"{f.name}: Negative Z normals detected ({neg_z_ratio:.1%}) — possible color-space or bake error")

        if role == "metallic_smoothness" and "A" in mode:
            entry["alpha_mean"] = round(float(alpha.mean()), 4)
            entry["alpha_std"] = round(float(alpha.std()), 5)

        maps[f.name] = entry

    if len(resolutions) > 1:
        warnings.append(f"Mixed texture resolutions in set: {sorted(resolutions)}")
    for req in ("albedo", "normal"):
        if req not in found_roles:
            warnings.append(f"Expected PBR role '{req}' not detected by filename")

    verdict = "FAIL" if failures else ("WARN" if warnings else "PASS")
    return {
        "verdict": verdict,
        "texture_dir": str(path),
        "texture_count": len(files),
        "detected_roles": sorted(found_roles),
        "maps": maps,
        "failures": failures,
        "warnings": warnings,
    }
