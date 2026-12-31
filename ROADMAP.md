# Roadmap

| Version | Theme | Scope & Status |
| :--- | :--- | :--- |
| **v0.1.0** | Initial Release | ✅ Multi-agent 3+1 QA skill, critic prompts, 4-asset empirical showcase |
| **v0.1.1 / v0.2.0** | Reliability & Core Quantitative QA | ✅ `tripo_multiview_runner.py` P0/P1 fixes (`--resume`, double-billing guard, pre-validation, `--balance-only`, `--dry-run`), Blender direct FBX & GLB re-import QA, exact UV rasterization padding, `Preview/` diagnostics, `multiview_qa`, `mesh_qa`, `qa_gate`, `presets/`, `risk`, `html_report`, `multiview-qa inspect`, offline `examples/`, `tests/`, CI |
| **v0.3.0** | Deep QA, Specialist Critics, Rig/LOD & Synthetic Benchmark | ✅ Surface deviation (Hausdorff/p95/RMS), 3-axis silhouette IoU, thin-geometry detection, PBR texture QA (`check-textures`), 4 specialist critics + cross-model consensus/ablation evaluator, reusable Blender auto-rigging (Humanoid/Quadruped/Mechanical) + LOD0–LOD3 + `UCX_` collision + Unreal ORM packing, zero-API synthetic fault benchmark (`F1=1.0`), pluggable `providers/` layer |
| **v0.4.0** | Part-Split Assembly, Multi-Vendor Adapter, Full Presets & OSS Governance | ✅ Part-split planner (`plan-parts`) + Blender 5.2+ automated assembler & floating-gap/overlap QA (`blender_assemble_parts.py`), complete 16-preset & 10-critic library, Gemini/OpenAI/Anthropic multi-model critic adapter, provider registry + Meshy adapter stub, `CITATION.cff`, `ASSETS.md`, `docs/troubleshooting.md`, Issue/PR templates |
| **v0.5.0** | 7-Category Empirical Benchmark, Condition A–E Ablation & Direct FBX/UV Fixes | ✅ 3 new live Tripo3D v3.1 + Blender 5.2+ categories (`furniture`, `weapon`, `quadruped` w/ 21-bone rig + LOD0–3 + `UCX_`), 7-asset empirical dataset & Condition A–E ablation report (`F1: 0.000 → 1.000`, `-40%` credit cost), dogfooded FBX direct albedo & UV gutter padding fixes |
| **v0.6.0** | 20-Asset Benchmark Expansion & Live Cross-Vendor Condition F | ⬜ Expand empirical dataset to 20 assets + live Gemini/OpenAI/Anthropic Condition F ablation + additional provider adapters (Hunyuan3D / TRELLIS) |
| **v1.0.0** | Stable Release | ⬜ Frozen CLI & Python API schema, full compatibility matrix, published PyPI package |
