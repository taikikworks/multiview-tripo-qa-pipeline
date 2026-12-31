# Security Policy

## Handling API Keys & Credentials

- Never hardcode `TRIPO_API_KEY` or other provider tokens in source files, presets, or commit messages.
- Provide `TRIPO_API_KEY` via environment variables or a local `.env` file (which is excluded by `.gitignore`).
- `scripts/tripo_multiview_runner.py` masks `tsk_*` keys, `Bearer` headers, and signed download URL query strings in structured logs and `.state.json` / `--output-json` outputs.

## Preventing Accidental Double Billing

- Paid Tripo3D task submissions (`POST /task`) are never blindly retried on uncertain network timeouts; instead, `uncertain_submit` is recorded in `<out_glb>.state.json` so you can verify status and recover via `--resume` or `--task-id`.
- Always use `--dry-run`, `--validate-only`, and `--max-credits` when automating batch runs.

## Reporting a Vulnerability

If you discover a security issue (such as credential leakage in logs or unsafe file handling), please open a private security advisory on GitHub rather than posting exploit details in a public issue.
