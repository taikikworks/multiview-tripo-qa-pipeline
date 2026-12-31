"""Generic Tripo3D v2 OpenAPI Multiview-to-Model CLI runner.
Works in any project folder using environment variable TRIPO_API_KEY.

Example:
  python tripo_multiview_runner.py --input-dir ./views --out-glb ./out/asset.glb
  python tripo_multiview_runner.py --input-dir ./views --out-glb ./out/asset.glb --no-texture
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path
import requests

BASE_URL = "https://api.tripo3d.ai/v2/openapi"


def headers(api_key: str) -> dict:
    return {"Authorization": f"Bearer {api_key}"}


def check_balance(api_key: str) -> dict:
    r = requests.get(f"{BASE_URL}/user/balance", headers=headers(api_key), timeout=20)
    r.raise_for_status()
    data = r.json()
    print("Balance:", json.dumps(data, ensure_ascii=False))
    return data


def upload_image(api_key: str, path: Path) -> str:
    mime = "image/jpeg" if path.suffix.lower() in (".jpg", ".jpeg") else "image/png"
    with path.open("rb") as f:
        r = requests.post(
            f"{BASE_URL}/upload",
            headers=headers(api_key),
            files={"file": (path.name, f, mime)},
            timeout=60,
        )
    r.raise_for_status()
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"Upload failed for {path.name}: {data}")
    tok = data["data"]["image_token"]
    print(f"Uploaded {path.name} -> {tok[:16]}...")
    return tok


def find_view_file(input_dir: Path, stem: str) -> Path | None:
    for cand in (f"{stem}.png", f"{stem}.jpg", f"{stem}.jpeg"):
        p = input_dir / cand
        if p.exists():
            return p
    return None


def submit_task(api_key: str, files_payload: list[dict], args) -> str:
    models = [args.model] if args.model else ["v3.1-20260211", "v3.0-20250812", "v2.5-20250123", None]
    last_err = None
    for mv in models:
        payload = {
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

        print(f"Submitting multiview_to_model (model={mv or '<default>'}, geo={args.geometry_quality}, tex={not args.no_texture}/{args.texture_quality})...")
        r = requests.post(
            f"{BASE_URL}/task",
            headers={**headers(api_key), "Content-Type": "application/json"},
            json=payload,
            timeout=60,
        )
        try:
            data = r.json()
        except Exception:
            data = {"raw": r.text}
        if r.status_code == 200 and data.get("code") == 0:
            tid = data["data"]["task_id"]
            print(f"Task accepted: {tid}")
            return tid
        print(f"  Rejected ({r.status_code}): {data}")
        last_err = (r.status_code, data)
    raise RuntimeError(f"Tripo task submission failed: {last_err}")


def poll_task(api_key: str, task_id: str, timeout_sec: int = 600) -> dict:
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout_sec:
        r = requests.get(f"{BASE_URL}/task/{task_id}", headers=headers(api_key), timeout=30)
        r.raise_for_status()
        data = r.json()
        if data.get("code") != 0:
            raise RuntimeError(f"Poll error: {data}")
        td = data["data"]
        st, prog = td.get("status"), td.get("progress", 0)
        if (st, prog) != last:
            print(f"[{int(time.time() - t0):3d}s] status={st} progress={prog}%")
            last = (st, prog)
        if st == "success":
            return td
        if st in ("failed", "cancelled", "banned", "expired", "unknown"):
            raise RuntimeError(f"Task failed ({st}): {json.dumps(td, ensure_ascii=False)}")
        time.sleep(5)
    raise TimeoutError(f"Task {task_id} timed out after {timeout_sec}s")


def download(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with dst.open("wb") as f:
            for chunk in r.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)
    print(f"Saved {dst} ({dst.stat().st_size:,} bytes)")


def main() -> int:
    ap = argparse.ArgumentParser(description="Generic Tripo3D multiview_to_model runner")
    ap.add_argument("--input-dir", required=True, help="Directory containing front/left/back/right images")
    ap.add_argument("--out-glb", required=True, help="Output .glb file path")
    ap.add_argument("--model", default="v3.1-20260211", help="Model version (default: v3.1-20260211)")
    ap.add_argument("--geometry-quality", choices=["standard", "detailed"], default="detailed")
    ap.add_argument("--texture-quality", choices=["fast", "standard", "detailed"], default="detailed")
    ap.add_argument("--no-texture", action="store_true", help="Geometry-only mode (saves credits)")
    ap.add_argument("--no-pbr", action="store_true", help="Disable PBR maps")
    ap.add_argument("--balance-only", action="store_true", help="Only print credit balance and exit")
    args = ap.parse_args()

    api_key = os.environ.get("TRIPO_API_KEY", "").strip()
    if not api_key:
        print("ERROR: TRIPO_API_KEY environment variable is not set.", file=sys.stderr)
        return 1

    print("=== Pre-run Balance ===")
    check_balance(api_key)
    if args.balance_only:
        return 0

    in_dir = Path(args.input_dir)
    order = ["front", "left", "back", "right"]
    files_payload = []
    for slot in order:
        p = find_view_file(in_dir, slot)
        if p is None:
            if slot == "front":
                print(f"ERROR: required view 'front.png/.jpg' missing in {in_dir}", file=sys.stderr)
                return 1
            files_payload.append({})
        else:
            tok = upload_image(api_key, p)
            ext = "jpg" if p.suffix.lower() in (".jpg", ".jpeg") else "png"
            files_payload.append({"type": ext, "file_token": tok})

    tid = submit_task(api_key, files_payload, args)
    res = poll_task(api_key, tid)

    out_glb = Path(args.out_glb)
    meta_p = out_glb.with_suffix(".task.json")
    meta_p.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")

    out = res.get("output", {})
    url = out.get("pbr_model") or out.get("model") or out.get("base_model")
    if not url:
        print("ERROR: no model URL in task output", file=sys.stderr)
        return 2
    download(url, out_glb)
    if out.get("rendered_image"):
        download(out["rendered_image"], out_glb.with_name(out_glb.stem + "_preview.png"))

    print("=== Post-run Balance ===")
    check_balance(api_key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
