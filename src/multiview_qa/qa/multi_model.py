"""Pluggable multi-vendor vision critic adapter (Gemini / OpenAI / Anthropic).

Allows comparing homogeneous (3x same model) vs heterogeneous (Gemini + GPT + Claude)
blind QA panels using a single normalized schema. Configured agent_id / vendor / model
fields are always enforced so model output can never spoof another agent's ID.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import requests

from multiview_qa.qa.consensus import evaluate_cross_model_panel

DEFAULT_BLIND_PROMPT = (
    "You are a blind 3D asset QA critic. Identify the exact subject shown in the images "
    "and list any structural, anatomical, or visual defects. Respond ONLY as compact JSON: "
    '{"identified_subject": "...", "verdict": "PASS" or "FAIL", "reason": "..."}'
)


@dataclass
class CriticBackendConfig:
    vendor: str  # "gemini" | "openai" | "anthropic" | "mock"
    model: str
    agent_id: str
    api_key_env: str | None = None
    mock_fn: Callable[[list[Path], str], dict[str, Any]] | None = None


def _encode_image_b64(path: Path) -> tuple[str, str]:
    ext = path.suffix.lower().lstrip(".")
    mime = "image/jpeg" if ext in ("jpg", "jpeg") else "image/png"
    return mime, base64.b64encode(path.read_bytes()).decode("ascii")


def _extract_json_block(text: str) -> dict[str, Any]:
    s = text.strip()
    if "```" in s:
        parts = s.split("```")
        for chunk in parts:
            c = chunk.strip()
            if c.startswith("json"):
                c = c[4:].strip()
            if c.startswith("{") and c.endswith("}"):
                s = c
                break
    try:
        data = json.loads(s)
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    verdict = "PASS" if "PASS" in s.upper() and "FAIL" not in s.upper() else "FAIL"
    return {"verdict": verdict, "reason": s[:240]}


def _finalize_vote(cfg: CriticBackendConfig, parsed: dict[str, Any]) -> dict[str, Any]:
    """Never allow model output to overwrite configured agent_id, vendor, or model."""
    out = dict(parsed) if isinstance(parsed, dict) else {"verdict": None, "reason": "Non-dict critic payload"}
    out["agent"] = cfg.agent_id
    out["vendor"] = cfg.vendor
    out["model"] = cfg.model
    return out


def invoke_critic_backend(
    cfg: CriticBackendConfig,
    image_paths: list[Path],
    prompt: str = DEFAULT_BLIND_PROMPT,
    *,
    timeout: int = 60,
) -> dict[str, Any]:
    if cfg.vendor == "mock":
        res = cfg.mock_fn(image_paths, prompt) if cfg.mock_fn else {"verdict": "PASS", "reason": "mock ok"}
        return _finalize_vote(cfg, res)

    env_name = cfg.api_key_env or {
        "gemini": "GEMINI_API_KEY",
        "openai": "OPENAI_API_KEY",
        "anthropic": "ANTHROPIC_API_KEY",
    }.get(cfg.vendor, "")
    api_key = os.environ.get(env_name, "").strip()
    if not api_key:
        raise RuntimeError(f"Missing environment variable '{env_name}' for vendor '{cfg.vendor}'")

    if cfg.vendor == "gemini":
        parts: list[dict[str, Any]] = [{"text": prompt}]
        for p in image_paths:
            mime, b64 = _encode_image_b64(p)
            parts.append({"inline_data": {"mime_type": mime, "data": b64}})
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{cfg.model}:generateContent"
        r = requests.post(url, params={"key": api_key}, json={"contents": [{"parts": parts}]}, timeout=timeout)
        r.raise_for_status()
        txt = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        return _finalize_vote(cfg, _extract_json_block(txt))

    if cfg.vendor == "openai":
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for p in image_paths:
            mime, b64 = _encode_image_b64(p)
            content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
        r = requests.post(
            "https://api.openai.com/v1/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": cfg.model, "messages": [{"role": "user", "content": content}], "temperature": 0.0},
            timeout=timeout,
        )
        r.raise_for_status()
        txt = r.json()["choices"][0]["message"]["content"]
        return _finalize_vote(cfg, _extract_json_block(txt))

    if cfg.vendor == "anthropic":
        content = []
        for p in image_paths:
            mime, b64 = _encode_image_b64(p)
            content.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}})
        content.append({"type": "text", "text": prompt})
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": cfg.model, "max_tokens": 512, "messages": [{"role": "user", "content": content}]},
            timeout=timeout,
        )
        r.raise_for_status()
        txt = r.json()["content"][0]["text"]
        return _finalize_vote(cfg, _extract_json_block(txt))

    raise ValueError(f"Unsupported critic vendor: {cfg.vendor}")


def run_multi_model_panel(
    backends: list[CriticBackendConfig],
    image_paths: list[Path],
    prompt: str = DEFAULT_BLIND_PROMPT,
) -> dict[str, Any]:
    expected_agents = [cfg.agent_id for cfg in backends]
    votes = [invoke_critic_backend(cfg, image_paths, prompt=prompt) for cfg in backends]
    consensus = evaluate_cross_model_panel(votes, expected_agents=expected_agents)
    return {"votes": votes, "consensus": consensus}
