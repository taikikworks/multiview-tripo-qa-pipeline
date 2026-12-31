# Contributing

Thank you for your interest in improving `multiview-tripo-qa-pipeline`!

## Development Setup

```bash
git clone https://github.com/taikikworks/multiview-tripo-qa-pipeline.git
cd multiview-tripo-qa-pipeline
pip install -e ".[dev]"
```

## Running Automated Tests (No API Key Required)

```bash
pytest -v
# or using Python's built-in unittest:
PYTHONPATH=src python -m unittest discover -s tests -v
```

## Verifying Offline CLI Examples

```bash
multiview-qa presets
multiview-qa risk "fictional 14-inch laptop"
multiview-qa check-views examples/sample_views --preset humanoid
multiview-qa inspect examples/sample_asset.glb --preset unity --html-out out/demo_report.html
python scripts/tripo_multiview_runner.py --dry-run --input-dir examples/sample_views --out-glb out/dry.glb --strict-views
```

## Guidelines

1. **Never commit secrets or heavy raw binaries:** Keep `.env`, API keys, `.blend`, and large raw Tripo `.glb`/`.fbx` outputs out of Git (only tiny synthetic test fixtures under `examples/` are tracked).
2. **Preserve honest benchmarks:** If adding new showcase assets or benchmarks, report both pass rates and failure/escalation rounds transparently.
3. **Add tests for every QA metric or bug fix:** Especially for billing safety (`tripo_multiview_runner.py`) and quantitative thresholds (`multiview_qa`, `mesh_qa`, `qa_gate`).
