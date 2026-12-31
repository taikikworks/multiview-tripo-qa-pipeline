"""Resilient Tripo3D v2 OpenAPI Multiview-to-Model CLI runner.

Features:
- Accepts both numbered (01_front.png) and plain (front.png) view naming
- Pre-flight input image validation (corruption, format, resolution, required views)
- Pre-flight output directory creation & writability check BEFORE spending credits
- Pre-submit `submitting` state persistence + immediate `submitted` task ID persistence
- Strict double-billing guard: never retries POST /task on timeout, network error, 5xx,
  malformed JSON, or missing task_id; only falls back on allowlisted explicit model-unsupported errors
- Corrupted state files are never silently treated as empty history
- Parameter-aware credit estimation (model, geometry/texture quality, texture, PBR) with
  fail-safe budget checks shared identically across --dry-run, production, and fallback candidates
- Preserves original credits_before across --resume and distinguishes estimated vs observed spend
- Atomic .part download with GLB binary header integrity verification & secret/URL masking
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

from multiview_qa.validation import validate_finite_sum, validate_non_negative_number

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
PRICING_VERIFIED_DATE = "2026-12-31"

# Legacy dict preserved for backward compatibility; use estimate_task_credits() for all decisions.
ESTIMATED_CREDITS = {
    ("detailed", True): 60,
    ("standard", True): 40,
    ("detailed", False): 30,
    ("standard", False): 20,
}

# Explicit allowlist of Tripo OpenAPI error codes/patterns proving the task was NOT accepted
# solely because the requested model_version is unsupported.
MODEL_UNSUPPORTED_ERROR_CODES = {2006, 2007}
_MODEL_UNSUPPORTED_MSG_RX = re.compile(
    r"(unsupported|invalid|unknown|deprecated).{0,40}model[_\s-]?version|model[_\s-]?version.{0,40}(unsupported|invalid|unknown|deprecated)",
    re.IGNORECASE,
)
_DEFINITE_REJECT_HTTP_CODES = {400, 401, 402, 403, 404, 422, 429}
_SECRET_RX = re.compile(r"(tsk_[A-Za-z0-9_-]{6,}|Bearer\s+[A-Za-z0-9._-]+)", re.IGNORECASE)


class BudgetExceededError(RuntimeError):
    """Raised when estimated credits exceed single-task cap, session budget, or account balance."""


class AmbiguousSubmissionError(RuntimeError):
    """Raised when POST /task outcome cannot be verified as rejected (must not auto-retry)."""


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
    candidates = search_paths or [Path.cwd() / ".env", Path(__file__).resolve().parents[3] / ".env"]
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


def load_state_file(state_path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Load persisted state JSON. Never silently treat corrupted files as empty history."""
    if not state_path.is_file():
        return None, None
    try:
        parsed = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"Corrupted state file '{state_path}': {exc}"
    if not isinstance(parsed, dict):
        return None, f"Corrupted state file '{state_path}': top-level JSON value is not an object"
    return parsed, None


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


def resolve_model_candidates(model_arg: str) -> list[str | None]:
    if not model_arg or model_arg.lower() == "auto":
        return list(DEFAULT_MODEL_FALLBACKS)
    return [model_arg]


def estimate_task_credits(
    *,
    model_version: str | None,
    geometry_quality: str = "detailed",
    texture: bool = True,
    texture_quality: str = "detailed",
    pbr: bool = True,
    official_quote: float | None = None,
) -> dict[str, Any]:
    """Estimate credit cost from all billing-relevant parameters with explicit basis & verification date."""
    params = {
        "model_version": model_version or "<default>",
        "geometry_quality": geometry_quality,
        "texture": bool(texture),
        "texture_quality": texture_quality if texture else None,
        "pbr": bool(texture and pbr),
    }
    if official_quote is not None:
        quote_val = validate_non_negative_number(official_quote, "official_quote", allow_none=False)
        assert quote_val is not None
        return {
            "estimated_credits": quote_val,
            "reliable": True,
            "source": "official_quote",
            "basis": "Pre-submit official API quote",
            "verified_at": utc_now()[:10],
            "parameters": params,
        }

    mv = model_version or ""
    if mv.startswith("v3.1"):
        if not texture:
            cost = 30.0 if geometry_quality == "detailed" else 20.0
        elif geometry_quality == "detailed" and texture_quality == "detailed" and pbr:
            cost = 60.0
        elif geometry_quality == "detailed":
            cost = 50.0
        else:
            cost = 40.0 if pbr else 30.0
        return {
            "estimated_credits": cost,
            "reliable": True,
            "source": "pricing_table",
            "basis": (
                f"Observed Tripo3D v3.1 multiview_to_model pricing table "
                f"(geometry={geometry_quality}, texture={texture}, tex_q={texture_quality}, pbr={bool(texture and pbr)}; "
                f"60 credits observed on v3.1 detailed+texture+pbr on {PRICING_VERIFIED_DATE})"
            ),
            "verified_at": PRICING_VERIFIED_DATE,
            "parameters": params,
        }

    if mv == "" or mv.startswith(("v3.0", "v2.5")):
        if not texture:
            cost = 25.0 if geometry_quality == "detailed" else 15.0
        elif geometry_quality == "detailed":
            cost = 50.0 if (pbr and texture_quality == "detailed") else 40.0
        else:
            cost = 35.0 if pbr else 30.0
        return {
            "estimated_credits": cost,
            "reliable": True,
            "source": "pricing_table",
            "basis": (
                f"Tripo3D {mv or 'default'} multiview_to_model estimated pricing table "
                f"(verified {PRICING_VERIFIED_DATE})"
            ),
            "verified_at": PRICING_VERIFIED_DATE,
            "parameters": params,
        }

    return {
        "estimated_credits": None,
        "reliable": False,
        "source": "unknown",
        "basis": f"No verified pricing rule for custom model_version '{model_version}'",
        "verified_at": PRICING_VERIFIED_DATE,
        "parameters": params,
    }


def check_credit_budget(
    estimate: dict[str, Any],
    *,
    max_credits: float | None = None,
    session_budget: float | None = None,
    session_spent: float = 0.0,
    credits_before: float | None = None,
) -> tuple[bool, str | None]:
    """Unified fail-safe credit budget check shared across --dry-run, main(), and candidate fallback.

    Validates all budget/spend/estimate inputs first and raises ValueError on negative, NaN,
    infinite, boolean, or non-numeric values.
    """
    if not isinstance(estimate, dict):
        raise ValueError(f"Invalid value for 'estimate': expected dict, got {type(estimate).__name__}")

    cap = validate_non_negative_number(max_credits, "max_credits", allow_none=True)
    sess_budget = validate_non_negative_number(session_budget, "session_budget", allow_none=True)
    sess_spent = validate_non_negative_number(session_spent, "session_spent", allow_none=False)
    bal_before = validate_non_negative_number(credits_before, "credits_before", allow_none=True)
    assert sess_spent is not None

    est_raw = estimate.get("estimated_credits")
    est_val = validate_non_negative_number(est_raw, "estimated_credits", allow_none=True)
    reliable = bool(estimate.get("reliable")) and (est_val is not None)
    has_cap = (cap is not None) or (sess_budget is not None)

    if has_cap and not reliable:
        return (
            False,
            f"Budget cap is active (max_credits={cap}, session_budget={sess_budget}) "
            f"but no reliable credit estimate is available: {estimate.get('basis')}",
        )

    if reliable:
        assert est_val is not None
        if cap is not None and est_val > cap:
            return False, f"Estimated credits ({est_val}) exceeds single-task --max-credits ({cap})"
        if sess_budget is not None:
            projected = validate_finite_sum(sess_spent, est_val, "session_spent + estimated_credits")
            remaining = round(sess_budget - sess_spent, 3)
            if projected > sess_budget:
                return (
                    False,
                    f"Estimated credits ({est_val}) exceeds remaining session budget ({remaining}; "
                    f"spent={sess_spent}, session_budget={sess_budget})",
                )
        if bal_before is not None and bal_before < est_val:
            return False, f"Account balance ({bal_before}) is below estimated credits ({est_val})"

    return True, None


def is_explicit_model_unsupported(status_code: int, data: Any) -> bool:
    """Return True ONLY when the API explicitly proves non-acceptance due to unsupported model_version."""
    if status_code not in (400, 422):
        return False
    if not isinstance(data, dict):
        return False
    code = data.get("code")
    if code == 0 or code is None:
        return False
    if code in MODEL_UNSUPPORTED_ERROR_CODES:
        return True
    msg = str(data.get("message") or data.get("msg") or data.get("error") or "")
    return bool(_MODEL_UNSUPPORTED_MSG_RX.search(msg))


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
    sess = session or requests.Session()
    close_after = session is None
    last_exc: Exception | None = None
    try:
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
    finally:
        if close_after:
            sess.close()


def extract_balance_number(data: dict[str, Any]) -> float | None:
    d = data.get("data", {})
    if isinstance(d, dict):
        for key in ("balance", "credits", "available"):
            val = d.get(key)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                fval = float(val)
                if fval == fval and abs(fval) != float("inf"):
                    return fval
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


def submit_task(
    api_key: str,
    files_payload: list[dict[str, Any]],
    args: argparse.Namespace,
    state_path: Path,
    state: dict[str, Any],
    *,
    credits_before: float | None = None,
) -> tuple[str, str | None]:
    models = resolve_model_candidates(args.model)
    auto_mode = not args.model or args.model.lower() == "auto"
    last_err: Any = None
    session_budget = getattr(args, "session_budget", None)
    raw_spent = getattr(args, "session_spent", 0.0)
    session_spent = 0.0 if raw_spent is None else raw_spent
    # Validate budget parameters up front before any model loop or state write
    validate_non_negative_number(getattr(args, "max_credits", None), "max_credits", allow_none=True)
    validate_non_negative_number(session_budget, "session_budget", allow_none=True)
    validate_non_negative_number(session_spent, "session_spent", allow_none=False)

    for idx, mv in enumerate(models):
        est = estimate_task_credits(
            model_version=mv,
            geometry_quality=args.geometry_quality,
            texture=not args.no_texture,
            texture_quality=args.texture_quality,
            pbr=(not args.no_texture) and (not args.no_pbr),
        )
        budget_ok, budget_err = check_credit_budget(
            est,
            max_credits=getattr(args, "max_credits", None),
            session_budget=session_budget,
            session_spent=session_spent,
            credits_before=credits_before,
        )
        if not budget_ok:
            state.update(
                {
                    "status": "budget_exceeded",
                    "model_version": mv,
                    "credit_estimate": est,
                    "updated_at": utc_now(),
                    "error": budget_err,
                }
            )
            atomic_write_json(state_path, state)
            raise BudgetExceededError(budget_err or "Budget exceeded")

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

        # Persist 'submitting' BEFORE sending POST so crashes mid-flight never allow silent re-submit
        state.update(
            {
                "status": "submitting",
                "model_version": mv,
                "credit_estimate": est,
                "submitting_at": utc_now(),
                "updated_at": utc_now(),
            }
        )
        atomic_write_json(state_path, state)

        log_event(
            "INFO",
            "task_submitting",
            model=mv or "<default>",
            geometry_quality=args.geometry_quality,
            texture=not args.no_texture,
            texture_quality=args.texture_quality,
            estimated_credits=est["estimated_credits"],
        )

        try:
            # Double-billing guard: NEVER auto-retry POST /task at HTTP layer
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
            raise AmbiguousSubmissionError(
                "POST /task ended with an uncertain network/timeout error. "
                "Automatic re-submission was halted to prevent double billing. "
                f"Check your Tripo dashboard; if a task was created, resume via --task-id <id>. Details: {exc}"
            ) from exc

        parse_failed = False
        try:
            data = r.json()
            if not isinstance(data, dict):
                parse_failed = True
                data = {"raw": str(data)[:300]}
        except Exception:
            parse_failed = True
            data = {"raw": r.text[:300]}

        # 1. Definite acceptance ONLY with HTTP 200, code==0, and non-empty string task_id
        if not parse_failed and r.status_code == 200 and data.get("code") == 0:
            tid = (data.get("data") or {}).get("task_id") if isinstance(data.get("data"), dict) else None
            if isinstance(tid, str) and tid.strip():
                tid = tid.strip()
                state.update(
                    {
                        "task_id": tid,
                        "model_version": mv,
                        "status": "submitted",
                        "credit_estimate": est,
                        "submitted_at": utc_now(),
                        "updated_at": utc_now(),
                    }
                )
                atomic_write_json(state_path, state)
                log_event("INFO", "task_accepted", task_id=tid, model=mv or "<default>", state_file=str(state_path))
                return tid, mv
            # HTTP 200 + code==0 but missing/empty task_id -> ambiguous acceptance!
            state.update(
                {
                    "status": "uncertain_submit",
                    "updated_at": utc_now(),
                    "model_version": mv,
                    "http_status": r.status_code,
                    "error": "HTTP 200 code=0 returned without a valid task_id",
                    "response": data,
                }
            )
            atomic_write_json(state_path, state)
            raise AmbiguousSubmissionError(
                "POST /task returned code=0 without a valid task_id. Halting to prevent double billing; "
                "check your Tripo dashboard and recover via --task-id <id>."
            )

        # 2. Ambiguous responses: 5xx, unreadable/non-JSON body, or HTTP 200 with unreadable body -> HALT
        if r.status_code >= 500 or parse_failed:
            state.update(
                {
                    "status": "uncertain_submit",
                    "updated_at": utc_now(),
                    "model_version": mv,
                    "http_status": r.status_code,
                    "error": f"Ambiguous POST /task response (http={r.status_code}, parse_failed={parse_failed})",
                    "response": data,
                }
            )
            atomic_write_json(state_path, state)
            raise AmbiguousSubmissionError(
                f"POST /task returned an ambiguous response (HTTP {r.status_code}, parse_failed={parse_failed}). "
                "Automatic re-submission and model fallback were halted to prevent double billing. "
                "Check your Tripo dashboard; if a task was created, resume via --task-id <id>, "
                "or pass --force-new only after verifying no task was created."
            )

        # 3. Allowlisted model-unsupported rejection ONLY in --model auto mode
        if auto_mode and is_explicit_model_unsupported(r.status_code, data) and idx + 1 < len(models):
            log_event(
                "WARN",
                "model_version_unsupported_fallback",
                status_code=r.status_code,
                model=mv or "<default>",
                next_model=models[idx + 1] or "<default>",
                response=data,
            )
            last_err = (r.status_code, data)
            continue

        # 4. Definite non-acceptance (auth/balance/input/429) vs unclassifiable response
        if r.status_code in _DEFINITE_REJECT_HTTP_CODES:
            state.update(
                {
                    "status": "rejected",
                    "updated_at": utc_now(),
                    "model_version": mv,
                    "http_status": r.status_code,
                    "response": data,
                }
            )
            atomic_write_json(state_path, state)
            log_event("ERROR", "task_rejected_halted", status_code=r.status_code, model=mv or "<default>", response=data)
            raise RuntimeError(
                f"POST /task rejected (HTTP {r.status_code}) for model '{mv or '<default>'}': {sanitize_obj(data)}. "
                "Submission halted without retry. Fix credentials, credits, or inputs before retrying."
            )

        # Any remaining unclassified response: fail safe as uncertain_submit
        state.update(
            {
                "status": "uncertain_submit",
                "updated_at": utc_now(),
                "model_version": mv,
                "http_status": r.status_code,
                "error": f"Unclassified POST /task response (http={r.status_code})",
                "response": data,
            }
        )
        atomic_write_json(state_path, state)
        raise AmbiguousSubmissionError(
            f"POST /task returned unclassified HTTP {r.status_code} response. "
            "Halted as uncertain_submit to prevent double billing."
        )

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
    ap.add_argument(
        "--max-credits",
        type=float,
        default=None,
        help="Single-task credit cap: abort (exit 3) if estimated cost exceeds this cap or cannot be reliably estimated",
    )
    ap.add_argument(
        "--session-budget",
        type=float,
        default=None,
        help="Total session credit budget across retries/assets (subtracting --session-spent)",
    )
    ap.add_argument(
        "--session-spent",
        type=float,
        default=0.0,
        help="Credits already consumed in this session prior to this run (used with --session-budget)",
    )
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

    # 0. Validate numeric budget/spend flags up front (rejects negative, NaN, +/-inf, bool, non-numeric)
    try:
        args.max_credits = validate_non_negative_number(args.max_credits, "max_credits", allow_none=True)
        args.session_budget = validate_non_negative_number(args.session_budget, "session_budget", allow_none=True)
        validated_spent = validate_non_negative_number(args.session_spent, "session_spent", allow_none=False)
        assert validated_spent is not None
        args.session_spent = validated_spent
    except ValueError as exc:
        log_event("ERROR", "invalid_budget_input", error=str(exc))
        summary.update({"status": "invalid_input", "error": str(exc)})
        write_summary(args, summary)
        return 2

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

    candidates = resolve_model_candidates(args.model)
    primary_model = candidates[0]
    credit_estimate = estimate_task_credits(
        model_version=primary_model,
        geometry_quality=args.geometry_quality,
        texture=not args.no_texture,
        texture_quality=args.texture_quality,
        pbr=(not args.no_texture) and (not args.no_pbr),
    )

    # 4. --dry-run does not require an API key and uses the EXACT same budget check as production
    if args.dry_run:
        budget_ok, budget_err = check_credit_budget(
            credit_estimate,
            max_credits=args.max_credits,
            session_budget=args.session_budget,
            session_spent=args.session_spent,
        )
        summary.update(
            {
                "status": "dry_run_ok" if budget_ok else "budget_exceeded",
                "mode": "dry_run",
                "out_glb": str(out_glb),
                "state_file": str(state_path),
                "model_candidates": candidates,
                "estimated_credits": credit_estimate["estimated_credits"],
                "credit_estimate": credit_estimate,
                "max_credits": args.max_credits,
                "session_budget": args.session_budget,
                "session_spent": args.session_spent,
                "validation": validation,
            }
        )
        if not budget_ok:
            summary["error"] = budget_err
            log_event(
                "ERROR",
                "budget_cap_exceeded",
                estimated_credits=credit_estimate["estimated_credits"],
                max_credits=args.max_credits,
                session_budget=args.session_budget,
                session_spent=args.session_spent,
                reason=budget_err,
            )
            write_summary(args, summary)
            return 3
        log_event("INFO", "dry_run_complete", **summary)
        write_summary(args, summary)
        return 0

    api_key = os.environ.get("TRIPO_API_KEY", "").strip()
    if not api_key:
        log_event("ERROR", "missing_api_key", message="TRIPO_API_KEY environment variable is not set.")
        return 1

    # Load existing state for double-billing guard / resume (NEVER ignore corrupted state!)
    existing_state, state_err = load_state_file(state_path)
    if state_err is not None:
        if args.task_id:
            log_event("WARN", "corrupted_state_bypassed_with_task_id", message=state_err, task_id=args.task_id)
            existing_state = {}
        elif args.force_new and not is_resuming:
            log_event("WARN", "corrupted_state_overwritten_force_new", message=state_err)
            existing_state = {}
        else:
            log_event(
                "ERROR",
                "corrupted_state_file",
                message=state_err,
                guidance="Inspect the state file and Tripo dashboard. Use --task-id <id> to recover an existing task, or --force-new only after confirming no paid task exists.",
            )
            summary.update({"status": "corrupted_state", "error": state_err, "state_file": str(state_path)})
            write_summary(args, summary)
            return 4

    existing_state = existing_state or {}

    if not is_resuming and existing_state and not args.force_new:
        prev_st = existing_state.get("status")
        prev_tid = existing_state.get("task_id")
        if prev_st in ("submitting", "uncertain_submit", "submitted", "queued", "running", "completed") or prev_tid:
            log_event(
                "ERROR",
                "double_billing_guard",
                message=(
                    "Existing state file detected. Pass --resume (or --task-id <id>) to recover existing task, "
                    "or verify on Tripo dashboard before passing --force-new."
                ),
                state_file=str(state_path),
                previous_status=prev_st,
                previous_task_id=prev_tid,
            )
            summary.update(
                {
                    "status": "double_billing_blocked",
                    "state_file": str(state_path),
                    "previous_status": prev_st,
                    "previous_task_id": prev_tid,
                }
            )
            write_summary(args, summary)
            return 4

    # Budget check BEFORE any paid upload/submit (consistent with --dry-run)
    if not is_resuming:
        budget_ok, budget_err = check_credit_budget(
            credit_estimate,
            max_credits=args.max_credits,
            session_budget=args.session_budget,
            session_spent=args.session_spent,
        )
        if not budget_ok:
            log_event(
                "ERROR",
                "budget_cap_exceeded",
                estimated_credits=credit_estimate["estimated_credits"],
                max_credits=args.max_credits,
                session_budget=args.session_budget,
                session_spent=args.session_spent,
                reason=budget_err,
            )
            summary.update(
                {
                    "status": "budget_exceeded",
                    "estimated_credits": credit_estimate["estimated_credits"],
                    "credit_estimate": credit_estimate,
                    "max_credits": args.max_credits,
                    "session_budget": args.session_budget,
                    "session_spent": args.session_spent,
                    "error": budget_err,
                }
            )
            write_summary(args, summary)
            return 3

    pre_bal_data = check_balance(api_key, max_retries=args.max_retries, timeout=args.timeout)
    balance_now = extract_balance_number(pre_bal_data)

    if not is_resuming:
        budget_ok, budget_err = check_credit_budget(
            credit_estimate,
            max_credits=args.max_credits,
            session_budget=args.session_budget,
            session_spent=args.session_spent,
            credits_before=balance_now,
        )
        if not budget_ok:
            log_event(
                "ERROR",
                "insufficient_credits",
                credits_before=balance_now,
                estimated_credits=credit_estimate["estimated_credits"],
                reason=budget_err,
            )
            summary.update(
                {
                    "status": "budget_exceeded",
                    "credits_before": balance_now,
                    "estimated_credits": credit_estimate["estimated_credits"],
                    "credit_estimate": credit_estimate,
                    "error": budget_err,
                }
            )
            write_summary(args, summary)
            return 3

    state: dict[str, Any] = dict(existing_state) if (is_resuming or not args.force_new) else {}
    state.setdefault("created_at", utc_now())
    state["out_glb"] = str(out_glb)

    if is_resuming:
        tid = args.task_id or existing_state.get("task_id")
        if not tid:
            log_event(
                "ERROR",
                "resume_missing_task_id",
                state_file=str(state_path),
                guidance="No task_id in state file. Check your Tripo dashboard and pass --task-id <id>.",
            )
            return 1
        # Preserve original pre-submit credits_before; never overwrite it on resume!
        credits_before = state.get("credits_before")
        state["balance_on_resume"] = balance_now
        state["task_id"] = tid
        atomic_write_json(state_path, state)
        log_event("INFO", "task_resuming", task_id=tid, state_file=str(state_path))
    else:
        assert validation is not None
        credits_before = balance_now
        state["credits_before"] = credits_before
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
        try:
            tid, _ = submit_task(api_key, files_payload, args, state_path, state, credits_before=credits_before)
        except ValueError as exc:
            log_event("ERROR", "invalid_budget_input", error=str(exc))
            summary.update({"status": "invalid_input", "error": str(exc), "state_file": str(state_path)})
            write_summary(args, summary)
            return 2
        except BudgetExceededError as exc:
            log_event("ERROR", "budget_cap_exceeded", reason=str(exc))
            summary.update({"status": "budget_exceeded", "error": str(exc), "state_file": str(state_path)})
            write_summary(args, summary)
            return 3
        except AmbiguousSubmissionError as exc:
            log_event("ERROR", "uncertain_submit", reason=str(exc), state_file=str(state_path))
            summary.update({"status": "uncertain_submit", "error": str(exc), "state_file": str(state_path)})
            write_summary(args, summary)
            return 5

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

    # Preserve already-recorded credits_used if resuming an already-accounted task (avoid double counting)
    if state.get("credits_used") is not None and state.get("credits_accounted_task_id") == tid:
        credits_used = state["credits_used"]
        credits_used_source = state.get("credits_used_source", "balance_delta_estimated")
    elif credits_before is not None and credits_after is not None:
        credits_used = round(float(credits_before) - float(credits_after), 3)
        credits_used_source = "balance_delta_estimated"
    else:
        credits_used = None
        credits_used_source = "unavailable_missing_pre_submit_balance"

    active_est = state.get("credit_estimate") or credit_estimate
    state.update(
        {
            "status": "completed",
            "completed_at": utc_now(),
            "credits_after": credits_after,
            "credits_used": credits_used,
            "credits_used_source": credits_used_source,
            "credits_accounted_task_id": tid,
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
            "estimated_credits": active_est.get("estimated_credits"),
            "credit_estimate": active_est,
            "max_credits": args.max_credits,
            "session_budget": args.session_budget,
            "session_spent": args.session_spent,
            "credits_before": credits_before,
            "credits_after": credits_after,
            "credits_used": credits_used,
            "credits_used_source": credits_used_source,
            "state_file": str(state_path),
            "finished_at": utc_now(),
        }
    )
    write_summary(args, summary)
    log_event(
        "INFO",
        "run_completed",
        task_id=tid,
        credits_used=credits_used,
        credits_used_source=credits_used_source,
        out_glb=str(out_glb),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
