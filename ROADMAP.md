# Roadmap

| Version | Theme | Scope & Status |
| :--- | :--- | :--- |
| **v0.1.0** | Initial Release | ✅ Multi-agent 3+1 QA skill, critic prompts, 4-asset empirical showcase |
| **v0.1.1 / v0.2.0** | Reliability & Core Quantitative QA | ✅ `tripo_multiview_runner.py` P0/P1 fixes (`--resume`, double-billing guard, pre-validation, `--balance-only`, `--dry-run`), Blender direct FBX & GLB re-import QA, exact UV rasterization padding, `Preview/` diagnostics, `multiview_qa`, `mesh_qa`, `qa_gate`, `presets/`, `risk`, `html_report`, `multiview-qa inspect`, offline `examples/`, `tests/`, CI |
| **v0.3.0** | Deep Mesh & Texture Diagnostics | ⬜ Surface deviation (High-to-Low Hausdorff error), thin-geometry detector, silhouette preservation across decimation, dedicated texture/topology critic integration |
| **v0.4.0** | Cross-Model Consensus | ⬜ Multi-vendor critic panel comparison (Gemini vs GPT vs Claude) and empirical defect-detection ablation |
| **v0.5.0** | Game-Ready Rigging & LOD | ⬜ Reusable Humanoid / Quadruped / Mechanical rig templates, bone weight & pose deformation QA, LOD0–LOD3 chain + collision proxy generation |
| **v0.6.0** | Part-Split Generation | ⬜ Automated part-split assembly workflow for high-risk hard-surface subjects (laptops, vehicles, furniture) |
| **v0.7.0** | 20-Asset Benchmark & Synthetic Fault Suite | ⬜ Expanded 20-asset benchmark across 8 categories + synthetic defect injection suite (Condition A–F ablation) |
| **v0.8.0+** | Multi-Provider Extensibility | ⬜ Pluggable 3D generation providers (Tripo3D, Meshy, Hunyuan3D, TRELLIS, local models) behind a unified provider interface |
