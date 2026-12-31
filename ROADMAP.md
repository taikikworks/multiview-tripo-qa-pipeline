# Roadmap

| Version | Theme | Scope & Status |
| :--- | :--- | :--- |
| **v0.1.0** | Initial Release | ✅ Multi-agent 3+1 QA skill, critic prompts, 4-asset empirical showcase |
| **v0.1.1 / v0.2.0** | Reliability & Core Quantitative QA | ✅ `tripo_multiview_runner.py` P0/P1 fixes (`--resume`, double-billing guard, pre-validation, `--balance-only`, `--dry-run`), Blender direct FBX & GLB re-import QA, exact UV rasterization padding, `Preview/` diagnostics, `multiview_qa`, `mesh_qa`, `qa_gate`, `presets/`, `risk`, `html_report`, `multiview-qa inspect`, offline `examples/`, `tests/`, CI |
| **v0.3.0** | Deep QA, Specialist Critics, Rig/LOD & Synthetic Benchmark | ✅ Surface deviation (Hausdorff/p95/RMS), 3-axis silhouette IoU, thin-geometry detection, PBR texture QA (`check-textures`), 4 specialist critics + cross-model consensus/ablation evaluator, reusable Blender auto-rigging (Humanoid/Quadruped/Mechanical) + LOD0–LOD3 + `UCX_` collision + Unreal ORM packing, zero-API synthetic fault benchmark (`F1=1.0`), pluggable `providers/` layer |
| **v0.4.0** | Multi-Vendor Empirical Ablation & Part-Split Assembly | ⬜ Live Gemini vs GPT vs Claude critic panel empirical study (Conditions A–F) + automated part-split assembly workflow for high-risk hard-surface subjects |
| **v0.5.0** | 20-Asset Benchmark & Additional 3D Providers | ⬜ Expanded 20-asset benchmark across 8 categories + Meshy / Hunyuan3D / TRELLIS provider adapters |
| **v1.0.0** | Stable Release | ⬜ Frozen CLI & Python API schema, full compatibility matrix, published PyPI package |
