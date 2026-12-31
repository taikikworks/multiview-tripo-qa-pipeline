# Asset & Content Licensing (`ASSETS.md`)

This file clarifies the usage terms separating source code from visual showcase evidence and synthetic test fixtures in this repository.

## 1. Source Code, Scripts, Presets & Agent Prompts
- All files under `src/`, `scripts/`, `presets/`, `agents/`, `skill/`, `benchmarks/`, `tests/`, and `.github/` are licensed under the **MIT License** (see [LICENSE](LICENSE)).

## 2. Offline Synthetic Test Fixtures (`examples/`)
- `examples/sample_views/*.png` and `examples/sample_asset.glb` are procedurally generated, non-copyrighted geometric test fixtures created solely for offline CLI verification and automated CI testing. They are released under the same **MIT License**.

## 3. Visual Benchmark Showcase (`showcase/`)
- Preview contact sheets under `showcase/` document empirical pipeline runs across 7 categories (medieval knight, Triceratops, unbranded 35mm SLR camera, fictional 14-inch laptop, mid-century oak armchair, Viking bearded battle axe, and red Shiba Inu).
- They are provided for **documentation, educational, and benchmark verification purposes**. Heavy raw Tripo3D `.glb` outputs, `.blend` working files, and `.fbx` binaries are intentionally excluded from this repository.
- Users generating new 3D assets via Tripo3D, Meshy, or third-party image models remain responsible for complying with each provider's terms of service and commercial licensing rules.
