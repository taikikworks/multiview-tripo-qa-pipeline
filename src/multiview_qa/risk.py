"""Pre-generation failure risk classifier for multi-view Image-to-3D workflows.

Provides heuristic risk scoring before spending Tripo3D API credits so thin-plate
hinged assemblies or high-occlusion subjects are routed to part-splitting or
procedural Blender modeling instead of failing repeatedly.
"""

from __future__ import annotations

from typing import Any

RISK_PROFILES: list[dict[str, Any]] = [
    {
        "id": "thin_hinged_clamshell",
        "keywords": ("laptop", "notebook", "clamshell", "ノートpc", "ノートパソコン", "folding"),
        "risk": "EXTREME",
        "score": 0.92,
        "recommended_mode": "part_split_or_blender_procedural",
        "recommended_preset": "hard_surface",
        "reasons": [
            "Ultra-thin hinged panels suffer severe horizontal occlusion in 4-view Image-to-3D.",
            "Tilted/upright projections frequently bleed bottom rubber feet onto keyboard/palmrest.",
        ],
    },
    {
        "id": "thin_wireframe_eyewear",
        "keywords": ("glasses", "eyewear", "spectacles", "メガネ", "眼鏡", "sunglasses"),
        "risk": "EXTREME",
        "score": 0.90,
        "recommended_mode": "procedural_curve_blender",
        "recommended_preset": "hard_surface",
        "reasons": ["Thin frames, transparent lenses, and open loops collapse or fuse in voxel/implicit 3D reconstruction."],
    },
    {
        "id": "spoked_vehicle",
        "keywords": ("bicycle", "bike", "motorcycle", "自転車", "バイク", "spoked"),
        "risk": "EXTREME",
        "score": 0.88,
        "recommended_mode": "part_split_assembly",
        "recommended_preset": "hard_surface",
        "reasons": ["Wheel spokes, handlebars, and open tubular frames fuse into solid webs in 4-view reconstruction."],
    },
    {
        "id": "precision_camera_instrument",
        "keywords": ("camera", "slr", "dslr", "一眼レフ", "カメラ", "watch", "腕時計", "microscope"),
        "risk": "HIGH",
        "score": 0.72,
        "recommended_mode": "6view_plus_blender_world_normal_projection",
        "recommended_preset": "hard_surface",
        "reasons": [
            "Horizontal 4-view APIs cannot see top dials or bottom baseplates.",
            "Recommended: generate 6-view sheet + recover top/bottom markings via Blender World-Normal projection during Phase 4 bake.",
        ],
    },
    {
        "id": "insect_thin_legs",
        "keywords": ("beetle", "stag", "insect", "ant", "spider", "カブトムシ", "クワガタ", "昆虫"),
        "risk": "HIGH",
        "score": 0.70,
        "recommended_mode": "6view_upright_rotated_4slot",
        "recommended_preset": "insect",
        "reasons": ["Flat dorsal profile and 6 slender legs require upright rotation mode (Top/Bottom/Left/Right) for crisp reconstruction."],
    },
    {
        "id": "open_furniture",
        "keywords": ("chair", "stool", "table", "desk", "椅子", "イス", "テーブル"),
        "risk": "MEDIUM_HIGH",
        "score": 0.58,
        "recommended_mode": "4view_plus_leg_separation_qa",
        "recommended_preset": "hard_surface",
        "reasons": ["Slender legs and backrest gaps can bridge or skew; verify leg separation and ground plane contact."],
    },
    {
        "id": "dinosaur_horns_frill",
        "keywords": ("triceratops", "dinosaur", "t-rex", "tyrannosaurus", "stegosaurus", "トリケラトプス", "恐竜"),
        "risk": "MEDIUM",
        "score": 0.45,
        "recommended_mode": "4view_plus_anatomy_and_horn_qa",
        "recommended_preset": "dinosaur",
        "reasons": ["Generally strong volume fidelity; check digit/hoof count and rigid frill/horn alignment in Phase 2."],
    },
    {
        "id": "quadruped_animal",
        "keywords": ("dog", "cat", "horse", "wolf", "lion", "bear", "deer", "犬", "猫", "馬", "四足"),
        "risk": "LOW_MEDIUM",
        "score": 0.35,
        "recommended_mode": "4view_standard_plus_anatomy_qa",
        "recommended_preset": "quadruped",
        "reasons": ["Well-suited for 4-view reconstruction; verify 4-limb separation and symmetric paw/hoof contact."],
    },
    {
        "id": "humanoid_character",
        "keywords": ("knight", "warrior", "mage", "character", "robot", "human", "soldier", "騎士", "人型", "ロボット"),
        "risk": "LOW_MEDIUM",
        "score": 0.30,
        "recommended_mode": "4view_standard_apose",
        "recommended_preset": "humanoid",
        "reasons": ["Strongest category for 4-view Tripo3D; use A-pose/T-pose with separated arms and cloak/weapon clearance."],
    },
]


def assess_risk(subject: str, category: str | None = None) -> dict[str, Any]:
    text = f"{subject} {category or ''}".lower()
    for prof in RISK_PROFILES:
        if any(kw in text for kw in prof["keywords"]):
            return {
                "subject": subject,
                "matched_profile": prof["id"],
                "risk_level": prof["risk"],
                "risk_score": prof["score"],
                "recommended_mode": prof["recommended_mode"],
                "recommended_preset": prof["recommended_preset"],
                "reasons": list(prof["reasons"]),
                "note": "Heuristic pre-generation classification; refine thresholds with empirical benchmark logs.",
            }
    return {
        "subject": subject,
        "matched_profile": "generic_compact_asset",
        "risk_level": "MEDIUM",
        "risk_score": 0.50,
        "recommended_mode": "4view_standard",
        "recommended_preset": "unity",
        "reasons": ["No specialized risk signature matched; start with standard 4-view + Phase 2 geometry QA."],
        "note": "Heuristic pre-generation classification; refine thresholds with empirical benchmark logs.",
    }
