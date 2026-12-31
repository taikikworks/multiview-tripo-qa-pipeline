"""Resilient Tripo3D v2 OpenAPI Multiview-to-Model CLI runner.

Features:
- Accepts both numbered (01_front.png) and plain (front.png) view naming
- Pre-flight input image validation (corruption, format, resolution, required views)
- Pre-flight output directory creation & writability check BEFORE spending credits
- Immediate task ID state persistence + --resume / --task-id recovery
- Double-billing guard (refuses blind retry on uncertain POST /task timeout or active state)
- --balance-only (no input/output args required), --validate-only, --dry-run
- Retry with exponential backoff on 429 / 5xx / transient errors
- Atomic .part download with GLB binary header integrity verification
- Credit budget cap (--max-credits), credit delta logging, .env auto-loading, secret masking
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import struct
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import requests
from PIL import Image

BASE_URL = "https://api.tripo3d.ai/v2/openapi"
DEFAULT_MODEL_FALLBACKS = ["v3.1-20260211", "v3.0-20250812", "v2.5-20250123", None]
VIEW_SLOTS = [
    ("front", ("01_front", "front")),
    ("left", ("02_left", "left")),
    ("back", ("03_back", "back")),
    ("right", ("04_right", "right")),
]
VALID_EXTS = (".png", ".jpg", ".jpeg")
MIN_IMAGE_DIM = 256
ESTIMATED_CREDITS = {
    ("detailed", True): 50,
    ("standard", True): 30,
    ("detailed", False): 25,
    ("standard", False): 15,
}
_SECRET_RX = re.compile(r"(tsk_[A-Za-z0-9_-]{6,}|Bearer\s+[A-Za-z0-9._-]+)", re.IGNORECASE)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def mask_url(url: str) -> str:
    if not url:
        return ""
    parts = urlsplit(url)
    query = "<redacted>" if parts.query else ""
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def mask_secrets(text: str) -> str:
    masked = _SECRET_RX.sub("<redacted>", text)
    masked = re.sub(r"(https?://[^\s\"']+\?)([^\s\"']+)", r"\1<redacted>", masked)
    return masked


def sanitize_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            lk = str(k).lower()
            if any(s in lk for s in ("token", "secret", "apikey", "api_key", "authorization")):
                out[k] = "<redacted>"
            elif isinstance(v, str) and v.startswith(("http://", "https://")):
                out[k] = mask_url(v)
            else:
                out[k] = sanitize_obj(v)
        return out
    if isinstance(obj, list):
        return [sanitize_obj(x) for x in obj]
    if isinstance(obj, str):
        return mask_secrets(obj)
    return obj


def log_event(level: str, event: str, **fields: Any) -> None:
    payload = {"ts": utc_now(), "level": level, "event": event, **sanitize_obj(fields)}
    stream = sys.stderr if level in ("ERROR", "WARN") else sys.stdout
    print(json.dumps(payload, ensure_ascii=False), file=stream)


def load_dotenv(search_paths: list[Path] | None = None) -> list[str]:
    """Load unset environment variables from .env without overriding existing env."""
    loaded: list[str] = []
    candidates = search_paths or [Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env"]
    seen: set[Path] = set()
    for env_path in candidates:
        resolved = env_path.resolve()
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        for raw_line in resolved.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
                loaded.append(key)
    return loaded


def headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(sanitize_obj(data), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def ensure_writable_output(out_glb: Path) -> None:
    out_glb.parent.mkdir(parents=True, exist_ok=True)
    probe = out_glb.parent / f".write_probe_{os.getpid()}.tmp"
    try:
        probe.write_bytes(b"ok")
    finally:
        if probe.exists():
            probe.unlink()


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def find_view_file(input_dir: Path, stems: tuple[str, ...]) -> tuple[Path | None, list[str]]:
    found: list[Path] = []
    for stem in stems:
        for ext in VALID_EXTS:
            cand = input_dir / f"{stem}{ext}"
            if cand.is_file():
                found.append(cand)
    warnings: list[str] = []
    if len(found) > 1:
        warnings.append(
            f"Multiple candidate files for slot {stems[-1]}: {[p.name for p in found]}; using {found[0].name}"
        )
    return (found[0] if found else None), warnings


def validate_input_views(input_dir: Path, strict_views: bool = False) -> dict[str, Any]:
    errors: list[str] = []
    warnings: list[str] = []
    views: dict[str, dict[str, Any] | None] = {}

    if not input_dir.is_dir():
        return {
            "ok": False,
            "errors": [f"Input directory does not exist: {input_dir}"],
            "warnings": [],
            "views": {},
        }

    for slot, stems in VIEW_SLOTS:
        path, slot_warns = find_view_file(input_dir, stems)
        warnings.extend(slot_warns)
        if path is None:
            views[slot] = None
            if slot == "front" or strict_views:
                errors.append(f"Required view '{slot}' missing (expected one of {[s + '.png/.jpg' for s in stems]})")
            continue

        try:
            with Image.open(path) as im:
                im.verify()
            with Image.open(path) as im:
                im.load()
                fmt = (im.format or "").upper()
                w, h = im.size
        except Exception as exc:
            errors.append(f"Corrupted or unreadable image '{path.name}': {exc}")
            views[slot] = None
            continue

        if fmt not in ("PNG", "JPEG"):
            errors.append(f"Unsupported image format for '{path.name}': {fmt} (expected PNG or JPEG)")
        if min(w, h) < MIN_IMAGE_DIM:
            errors.append(f"Image '{path.name}' resolution too small: {w}x{h} (min {MIN_IMAGE_DIM}px)")
        aspect = max(w, h) / max(1, min(w, h))
        if aspect > 2.5:
            warnings.append(f"Extreme aspect ratio on '{path.name}': {w}x{h} ({aspect:.2f}:1)")

        views[slot] = {
            "path": str(path),
            "name": path.name,
            "format": fmt,
            "width": w,
            "height": h,
            "bytes": path.stat().st_size,
            "sha256": file_sha256(path),
        }

    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings, "views": views}


def verify_glb_file(path: Path) -> tuple[bool, str]:
    if not path.is_file():
        return False, "File does not exist"
    size = path.stat().st_size
    if size < 20:
        return False, f"File too small for GLB ({size} bytes)"
    with path.open("rb") as f:
        header = f.read(12)
    magic, version, declared_len = struct.unpack("<4sII", header)
    if magic != b"glTF":
        return False, f"Invalid GLB magic header: {magic!r}"
    if version != 2:
        return False, f"Unsupported GLB version: {version}"
    if declared_len != size:
        return False, f"GLB declared length ({declared_len}) != actual file size ({size})"
    return True, f"Valid GLB v2 ({size:,} bytes)"


def request_with_retry(
    method: str,
    url: str,
    *,
    max_retries: int,
    timeout: int,
    allow_retry_on_timeout: bool = True,
    session: requests.Session | None = None,
    **kwargs: Any,
) -> requests.Response:
    sess = session or requests
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        try:
            resp = sess.request(method, url, timeout=timeout, **kwargs)
        except requests.Timeout as exc:
            last_exc = exc
            if not allow_retry_on_timeout or attempt >= max_retries:
                raise
            delay = min(30.0, 2.0 ** attempt)
            log_event("WARN", "http_timeout_retry", attempt=attempt + 1, delay_s=delay, url=mask_url(url))
            time.sleep(delay)
            continue
        except requests.RequestException as exc:
            last_exc = exc
            if not allow_retry_on_timeout or attempt >= max_retries:
                raise
            delay = min(30.0, 2.0 ** attempt)
            log_event("WARN", "http_error_retry", attempt=attempt + 1, delay_s=delay, error=str(exc))
            time.sleep(delay)
            continue

        if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
            retry_after = resp.headers.get("Retry-After")
            try:
                delay = float(retry_after) if retry_after else min(30.0, 2.0 ** (attempt + 1))
            except ValueError:
                delay = min(30.0, 2.0 ** (attempt + 1))
            log_event("WARN", "http_status_retry", status=resp.status_code, attempt=attempt + 1, delay_s=delay)
            time.sleep(delay)
            continue
        return resp
    assert last_exc is not None
    raise last_exc


def extract_balance_number(data: dict[str, Any]) -> float | None:
    d = data.get("data", {})
    if isinstance(d, dict):
        for key in ("balance", "credits", "available"):
            val = d.get(key)
            if isinstance(val, (int, float)):
                return float(val)
    return None


def check_balance(api_key: str, *, max_retries: int = 3, timeout: int = 30) -> dict[str, Any]:
    r = request_with_retry(
        "GET",
        f"{BASE_URL}/user/balance",
        headers=headers(api_key),
        max_retries=max_retries,
        timeout=timeout,
    )
    r.raise_for_status()
    data = r.json()
    log_event("INFO", "balance_checked", balance=extract_balance_number(data), raw=data)
    return data


def upload_image(api_key: str, path: Path, *, max_retries: int = 3, timeout: int = 60) -> str:
    mime = "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    raw = path.read_bytes()
    r = request_with_retry(
        "POST",
        f"{BASE_URL}/upload",
        headers=headers(api_key),
        files={"file": (path.name, raw, mime)},
        max_retries=max_retries,
        timeout=timeout,
    )
    r.raise_for_status()
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"Upload failed for {path.name}: {data}")
    tok = data["data"]["image_token"]
    log_event("INFO", "view_uploaded", file=path.name, token_prefix=tok[:8] + "...")
    return tok


def resolve_model_candidates(model_arg: str) -> list[str | None]:
    if not model_arg or model_arg.lower() == "auto":
        return list(DEFAULT_MODEL_FALLBACKS)
    return [model_arg]


def submit_task(
    api_key: str,
    files_payload: list[dict[str, Any]],
    args: argparse.Namespace,
    state_path: Path,
    state: dict[str, Any],
) -> tuple[str, str | None]:
    models = resolve_model_candidates(args.model)
    last_err: Any = None
    for mv in models:
        payload: dict[str, Any] = {
            "type": "multiview_to_model",
            "files": files_payload,
            "texture": not args.no_texture,
            "pbr": (not args.no_texture) and (not args.no_pbr),
        }
        if mv:
            payload["model_version"] = mv
        if args.geometry_quality and mv and mv.startswith(("v3.", "v2.5")):
            payload["geometry_quality"] = args.geometry_quality
        if (not args.no_texture) and args.texture_quality:
            payload["texture_quality"] = args.texture_quality

        log_event(
            "INFO",
            "task_submitting",
            model=mv or "<default>",
            geometry_quality=args.geometry_quality,
            texture=not args.no_texture,
            texture_quality=args.texture_quality,
        )
        try:
            # Double-billing guard: NEVER auto-retry POST /task on ReadTimeout/unknown response
            r = request_with_retry(
                "POST",
                f"{BASE_URL}/task",
                headers={**headers(api_key), "Content-Type": "application/json"},
                json=payload,
                max_retries=0,
                timeout=args.timeout,
                allow_retry_on_timeout=False,
            )
        except requests.RequestException as exc:
            state.update(
                {
                    "status": "uncertain_submit",
                    "updated_at": utc_now(),
                    "model_version": mv,
                    "error": mask_secrets(str(exc)),
                }
            )
            atomic_write_json(state_path, state)
            raise RuntimeError(
                "POST /task ended with an uncertain network/timeout error. "
                "Automatic re-submission was halted to prevent double billing. "
                f"Check your Tripo dashboard; if a task was created, resume via --task-id <id>. Details: {exc}"
            ) from exc

        try:
            data = r.json()
        except Exception:
            data = {"raw": r.text[:300]}
        if r.status_code == 200 and data.get("code") == 0:
            tid = data["data"]["task_id"]
            state.update(
                {
                    "task_id": tid,
                    "model_version": mv,
                    "status": "submitted",
                    "submitted_at": utc_now(),
                    "updated_at": utc_now(),
                }
            )
            atomic_write_json(state_path, state)
            log_event("INFO", "task_accepted", task_id=tid, model=mv or "<default>", state_file=str(state_path))
            return tid, mv
        log_event("WARN", "task_rejected", status_code=r.status_code, model=mv or "<default>", response=data)
        last_err = (r.status_code, data)
    raise RuntimeError(f"Tripo task submission failed across candidates {models}: {last_err}")


def poll_task(
    api_key: str,
    task_id: str,
    *,
    poll_timeout_sec: int = 600,
    req_timeout: int = 30,
    max_retries: int = 3,
    state_path: Path | None = None,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    t0 = time.time()
    last = None
    while time.time() - t0 < poll_timeout_sec:
        r = request_with_retry(
            "GET",
            f"{BASE_URL}/task/{task_id}",
            headers=headers(api_key),
            max_retries=max_retries,
            timeout=req_timeout,
        )
        r.raise_for_status()
        data = r.json()
        if data.get("code") != 0:
            raise RuntimeError(f"Poll error: {data}")
        td = data["data"]
        st, prog = td.get("status"), td.get("progress", 0)
        if (st, prog) != last:
            log_event("INFO", "task_progress", task_id=task_id, elapsed_s=int(time.time() - t0), status=st, progress=prog)
            last = (st, prog)
            if state_path is not None and state is not None:
                state.update({"status": st, "progress": prog, "updated_at": utc_now()})
                atomic_write_json(state_path, state)
        if st == "success":
            return td
        if st in ("failed", "cancelled", "banned", "expired", "unknown"):
            raise RuntimeError(f"Task failed ({st}): {json.dumps(sanitize_obj(td), ensure_ascii=False)}")
        time.sleep(5)
    raise TimeoutError(f"Task {task_id} timed out after {poll_timeout_sec}s (resume safely with --resume)")


def download_atomic(
    url: str,
    dst: Path,
    *,
    verify_glb: bool = False,
    max_retries: int = 3,
    timeout: int = 120,
) -> dict[str, Any]:
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_suffix(dst.suffix + ".part")
    r = request_with_retry(
        "GET",
        url,
        stream=True,
        max_retries=max_retries,
        timeout=timeout,
    )
    r.raise_for_status()
    with part.open("wb") as f:
        for chunk in r.iter_content(chunk_size=65536):
            if chunk:
                f.write(chunk)
    if verify_glb:
        ok, msg = verify_glb_file(part)
        if not ok:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"Downloaded GLB failed integrity check: {msg}")
    os.replace(part, dst)
    size = dst.stat().st_size
    log_event("INFO", "file_downloaded", path=str(dst), bytes=size, source=mask_url(url))
    return {"path": str(dst), "bytes": size}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Resilient Tripo3D multiview_to_model CLI runner")
    ap.add_argument("--input-dir", help="Directory containing 01_front..04_right or front..right images")
    ap.add_argument("--out-glb", help="Output .glb file path")
    ap.add_argument("--model", default="auto", help="Model version or 'auto' for fallback chain (default: auto)")
    ap.add_argument("--geometry-quality", choices=["standard", "detailed"], default="detailed")
    ap.add_argument("--texture-quality", choices=["fast", "standard", "detailed"], default="detailed")
    ap.add_argument("--no-texture", action="store_true", help="Geometry-only mode (saves credits)")
    ap.add_argument("--no-pbr", action="store_true", help="Disable PBR maps")
    ap.add_argument("--balance-only", action="store_true", help="Only print credit balance and exit (no paths required)")
    ap.add_argument("--validate-only", action="store_true", help="Validate input images and exit without calling API")
    ap.add_argument("--dry-run", action="store_true", help="Validate inputs, output writability, and show planned payload without billing")
    ap.add_argument("--resume", action="store_true", help="Resume polling/download from saved <out-glb>.state.json")
    ap.add_argument("--task-id", help="Resume an existing Tripo3D task ID directly without submitting a new task")
    ap.add_argument("--force-new", action="store_true", help="Allow submitting a new task even if a prior state file exists")
    ap.add_argument("--strict-views", action="store_true", help="Require all 4 views (front, left, back, right)")
    ap.add_argument("--max-credits", type=float, default=None, help="Abort if estimated cost exceeds this cap or balance is insufficient")
    ap.add_argument("--max-retries", type=int, default=3, help="Max retries for transient GET/upload/download errors (default: 3)")
    ap.add_argument("--timeout", type=int, default=60, help="HTTP request timeout in seconds (default: 60)")
    ap.add_argument("--poll-timeout", type=int, default=600, help="Max task polling duration in seconds (default: 600)")
    ap.add_argument("--output-json", help="Write sanitized execution summary JSON to this path")
    return ap


def write_summary(args: argparse.Namespace, summary: dict[str, Any]) -> None:
    if args.output_json:
        atomic_write_json(Path(args.output_json), summary)


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    ap = build_parser()
    args = ap.parse_args(argv)
    summary: dict[str, Any] = {"status": "init", "started_at": utc_now()}

    # 1. --balance-only works without --input-dir or --out-glb
    if args.balance_only:
        api_key = os.environ.get("TRIPO_API_KEY", "").strip()
        if not api_key:
            log_event("ERROR", "missing_api_key", message="TRIPO_API_KEY environment variable is not set.")
            return 1
        bal = check_balance(api_key, max_retries=args.max_retries, timeout=args.timeout)
        summary.update({"status": "ok", "mode": "balance_only", "balance": extract_balance_number(bal)})
        write_summary(args, summary)
        return 0

    # 2. --validate-only requires only --input-dir
    if args.validate_only:
        if not args.input_dir:
            ap.error("--validate-only requires --input-dir")
        val = validate_input_views(Path(args.input_dir), strict_views=args.strict_views)
        summary.update({"status": "ok" if val["ok"] else "validation_failed", "mode": "validate_only", "validation": val})
        log_event("INFO" if val["ok"] else "ERROR", "input_validation", **val)
        write_summary(args, summary)
        return 0 if val["ok"] else 1

    if not args.out_glb:
        ap.error("--out-glb is required unless --balance-only or --validate-only is set")

    out_glb = Path(args.out_glb)
    state_path = out_glb.with_suffix(".state.json")
    ensure_writable_output(out_glb)

    # 3. Validate inputs unless resuming an existing task without re-uploading
    is_resuming = bool(args.resume or args.task_id)
    validation: dict[str, Any] | None = None
    if not is_resuming:
        if not args.input_dir:
            ap.error("--input-dir is required unless --resume or --task-id is used")
        validation = validate_input_views(Path(args.input_dir), strict_views=args.strict_views)
        for w in validation["warnings"]:
            log_event("WARN", "input_warning", message=w)
        if not validation["ok"]:
            log_event("ERROR", "input_validation_failed", errors=validation["errors"])
            summary.update({"status": "validation_failed", "validation": validation})
            write_summary(args, summary)
            return 1

    est_cost = ESTIMATED_CREDITS.get((args.geometry_quality, not args.no_texture), 50)

    # 4. --dry-run does not require an API key and never bills
    if args.dry_run:
        summary.update(
            {
                "status": "dry_run_ok",
                "mode": "dry_run",
                "out_glb": str(out_glb),
                "state_file": str(state_path),
                "model_candidates": resolve_model_candidates(args.model),
                "estimated_credits": est_cost,
                "max_credits": args.max_credits,
                "validation": validation,
            }
        )
        if args.max_credits is not None and est_cost > args.max_credits:
            summary["status"] = "budget_exceeded"
            log_event("ERROR", "budget_cap_exceeded", estimated_credits=est_cost, max_credits=args.max_credits)
            write_summary(args, summary)
            return 3
        log_event("INFO", "dry_run_complete", **summary)
        write_summary(args, summary)
        return 0

    api_key = os.environ.get("TRIPO_API_KEY", "").strip()
    if not api_key:
        log_event("ERROR", "missing_api_key", message="TRIPO_API_KEY environment variable is not set.")
        return 1

    # Load existing state for double-billing guard / resume
    existing_state: dict[str, Any] = {}
    if state_path.is_file():
        try:
            existing_state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            existing_state = {}

    if not is_resuming and existing_state and not args.force_new:
        prev_st = existing_state.get("status")
        prev_tid = existing_state.get("task_id")
        if prev_st == "uncertain_submit" or prev_tid:
            log_event(
                "ERROR",
                "double_billing_guard",
                message="Existing state file detected. Pass --resume to recover existing task or --force-new to start a new paid task.",
                state_file=str(state_path),
                previous_status=prev_st,
                previous_task_id=prev_tid,
            )
            return 4

    pre_bal_data = check_balance(api_key, max_retries=args.max_retries, timeout=args.timeout)
    credits_before = extract_balance_number(pre_bal_data)

    if not is_resuming and args.max_credits is not None:
        if est_cost > args.max_credits:
            log_event("ERROR", "budget_cap_exceeded", estimated_credits=est_cost, max_credits=args.max_credits)
            return 3
        if credits_before is not None and credits_before < est_cost:
            log_event("ERROR", "insufficient_credits", credits_before=credits_before, estimated_credits=est_cost)
            return 3

    state: dict[str, Any] = dict(existing_state)
    state.setdefault("created_at", utc_now())
    state["credits_before"] = credits_before
    state["out_glb"] = str(out_glb)

    if is_resuming:
        tid = args.task_id or existing_state.get("task_id")
        if not tid:
            log_event("ERROR", "resume_missing_task_id", state_file=str(state_path))
            return 1
        log_event("INFO", "task_resuming", task_id=tid, state_file=str(state_path))
    else:
        assert validation is not None
        files_payload: list[dict[str, Any]] = []
        for slot, _ in VIEW_SLOTS:
            vinfo = validation["views"].get(slot)
            if vinfo is None:
                files_payload.append({})
            else:
                p = Path(vinfo["path"])
                tok = upload_image(api_key, p, max_retries=args.max_retries, timeout=args.timeout)
                ext = "jpg" if p.suffix.lower() in (".jpg", ".jpeg") else "png"
                files_payload.append({"type": ext, "file_token": tok})
        state["input_views"] = validation["views"]
        tid, _ = submit_task(api_key, files_payload, args, state_path, state)

    res = poll_task(
        api_key,
        tid,
        poll_timeout_sec=args.poll_timeout,
        req_timeout=args.timeout,
        max_retries=args.max_retries,
        state_path=state_path,
        state=state,
    )

    meta_p = out_glb.with_suffix(".task.json")
    atomic_write_json(meta_p, res)

    out = res.get("output", {})
    url = out.get("pbr_model") or out.get("model") or out.get("base_model")
    if not url:
        log_event("ERROR", "missing_model_url", task_id=tid)
        return 2

    dl_info = download_atomic(url, out_glb, verify_glb=True, max_retries=args.max_retries, timeout=max(120, args.timeout))
    preview_info = None
    if out.get("rendered_image"):
        preview_info = download_atomic(
            out["rendered_image"],
            out_glb.with_name(out_glb.stem + "_preview.png"),
            verify_glb=False,
            max_retries=args.max_retries,
            timeout=args.timeout,
        )

    post_bal_data = check_balance(api_key, max_retries=args.max_retries, timeout=args.timeout)
    credits_after = extract_balance_number(post_bal_data)
    credits_used = (
        round(credits_before - credits_after, 3)
        if credits_before is not None and credits_after is not None
        else None
    )

    state.update(
        {
            "status": "completed",
            "completed_at": utc_now(),
            "credits_after": credits_after,
            "credits_used": credits_used,
            "glb_bytes": dl_info["bytes"],
        }
    )
    atomic_write_json(state_path, state)

    summary.update(
        {
            "status": "completed",
            "task_id": tid,
            "out_glb": str(out_glb),
            "glb_bytes": dl_info["bytes"],
            "preview": preview_info,
            "credits_before": credits_before,
            "credits_after": credits_after,
            "credits_used": credits_used,
            "state_file": str(state_path),
            "finished_at": utc_now(),
        }
    )
    write_summary(args, summary)
    log_event("INFO", "run_completed", task_id=tid, credits_used=credits_used, out_glb=str(out_glb))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
