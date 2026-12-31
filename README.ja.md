# Multi-View → Tripo3D → Game-Ready FBX/GLB (`multiview-qa`)

[English](README.md) | [日本語](README.ja.md)

**AI が生成した 3D モデルをゲームエンジンへそのまま入れてよいか——課金前・書き出し後に定量＋マルチエージェントで判定し、破綻を食い止める 3D QA パイプライン＆インスペクタです。**

| Phase 2 承認済みマルチビュー | Phase 3 Tripo3D 生出力 8 方向 QA | Phase 5 最終 2K PBR & リグ FBX |
| :---: | :---: | :---: |
| ![Knight Multi-View](showcase/medieval_knight/multiview_sheet.jpg) | ![Knight Tripo QA](showcase/medieval_knight/tripo_qa_sheet.jpg) | ![Knight Final PBR](showcase/medieval_knight/pbr_4view_sheet.jpg) |

---

## 5 つの特徴

1. **API キー不要の 3D メッシュ検査 (`multiview-qa inspect`):** 既存の `.glb` / `.obj` / `.fbx` をゲームエンジン／カテゴリ別プリセット（`unity`, `unreal`, `mobile`, `humanoid`, `quadruped`, `hard_surface`）で即診断。Blender が無い環境でも純 Python で GLB/OBJ のトポロジー・UV を計測でき、Blender ありなら `bmesh` + `BVHTree` の自己交差検査まで自動実行します。
2. **定量マルチビュー QA & 合議ゲートのコード化 (`multiview_qa` + `qa_gate`):** 解像度・白背景率・見切れ・高さ/接地ズレ・左右非対称オプトアウト対応の Mirror IoU・重複画像・浮遊パーツを再現可能に数値化。3/3・3+1 合議、ブラインド匿名化、予算上限、`PASS` と `HUMAN_APPROVED` の厳密分離をコードで強制します。
3. **二重課金防止＆復旧対応の Tripo3D Runner:** `01_front.png` / `front.png` 両対応、課金前の出力先書込チェック＆画像検証、受付直後のタスク ID 保存と `--resume` / `--task-id` 復旧、タイムアウト時の安易な再送信防止、クレジット上限（`--max-credits`）を備えています。
4. **ごまかしのない Blender 5.2+ 直接再インポート QA:** マテリアル再構築前の **FBX 直接インポート** と **GLB 直接インポート** を空シーンで個別に検査・撮影し、外部 PBR 再構築と 3 枚並べて比較（`Preview/material_comparison.png`）。実 UV 三角形ラスタライズによる正確なパディング・UV 重複・ベイク漏れ検出と `Preview/reimport_qa_report.json` の合否終了コード出力に対応します。
5. **課金前の失敗リスク判定 & 正直な限界事例:** ノート PC のような薄板ヒンジ構造を課金前に `EXTREME` リスクとして警告。4 アセットの実証ベンチマーク（限界・差し戻し事例を含む）を公開しています。

---

## 10 秒クイックスタート（API キー・Blender 不要！）

同梱のオフラインサンプルで、今すぐ定量 QA と HTML レポートを体験できます：

```bash
pip install -e .

# 1. サンプル GLB を Unity 基準で検査し、HTML ダッシュボードを出力
multiview-qa inspect examples/sample_asset.glb --preset unity --html-out out/demo_report.html

# 2. マルチビュー正射影画像の定量 QA を実行
multiview-qa check-views examples/sample_views --preset humanoid

# 3. 課金前に題材の Image-to-3D 失敗リスクを事前判定
multiview-qa risk "fictional 14-inch laptop"

# 4. API 不要の合成欠陥ベンチマーク（欠陥検出率 / 誤検出率 / F1）を実行
multiview-qa benchmark-synthetic

# 5. API キー無しで Tripo3D Runner の入力・出力・予算チェックをドライラン
python scripts/tripo_multiview_runner.py \
  --dry-run --input-dir examples/sample_views --out-glb out/demo.glb --strict-views
```

*（`pip install -e .` なしでも `python scripts/mesh_qa.py ...` や `python scripts/multiview_qa.py ...` を直接実行できます）*

---

## 本番パイプライン実行（Tripo3D v3.1 + Blender 5.2+）

### 1. Tripo3D マルチビュー生成（安全・復旧対応）
`TRIPO_API_KEY` を環境変数または `.env` に設定します（`.env.example` 参照）：

```bash
# 入出力パス指定なしで残高だけ確認
python scripts/tripo_multiview_runner.py --balance-only

# 4 面画像（01_front..04_right または front..right 両対応）を予算上限付きで送信
python scripts/tripo_multiview_runner.py \
  --input-dir ./views \
  --out-glb ./out/raw_tripo.glb \
  --strict-views \
  --max-credits 60 \
  --output-json ./out/tripo_summary.json

# 途中で中断した場合、再課金せずタスクを復旧
python scripts/tripo_multiview_runner.py --resume --out-glb ./out/raw_tripo.glb
```

### 2. ヘッドレス Blender で 8 方向 QA シート撮影
```bash
blender -b --factory-startup --python-exit-code 1 \
  -P scripts/render_tripo_qa_sheet.py -- \
  --glb ./out/raw_tripo.glb \
  --out-dir ./out/qa_renders \
  --mode standard
```

### 3. 溶接・デシメート・2K PBR 6 種ベイク＆FBX/GLB 直接再インポート QA
```bash
blender -b --factory-startup --python-exit-code 1 \
  -P scripts/blender_postprocess_template.py -- \
  --glb ./out/raw_tripo.glb \
  --out-dir ./out/export \
  --name MyAsset \
  --target-height 1.85 \
  --target-tris 30000 \
  --tex-res 2048 \
  --normal-format opengl \
  --device auto
```

`Models/`（`_Static.fbx`, `.glb`）、`Textures/`（PBR 6 マップ）に加えて、`Preview/` に以下が出力されます：
- `fbx_direct_import.png` / `glb_direct_import.png`（マテリアル再構築前のそのまま再インポート撮影）
- `pbr_reconstructed.png` / `material_comparison.png`（FBX 直接・GLB 直接・外部 PBR 再構築の 3 者比較）
- `uv_layout.png`, `uv_overlap.png`, `normal_visualization.png`, `wireframe.png`, `bake_error_map.png`
- `reimport_qa_report.json`（`PASS` / `WARN` / `FAIL` 判定。`FAIL` 時は終了コード `2`）

さらに全結果を単一 HTML ダッシュボードにまとめられます：
```bash
multiview-qa report \
  --name MyAsset \
  --reimport-qa ./out/export/Preview/reimport_qa_report.json \
  --preview-dir ./out/export/Preview \
  --out ./out/export/qa_report.html
```

### 4. 自動リギング・LOD0〜LOD3・凸包コリジョン生成（任意）
```bash
blender -b --factory-startup --python-exit-code 1 \
  -P scripts/blender_rig_and_lod.py -- \
  --model ./out/export/Models/MyAsset.glb \
  --out-dir ./out/rig_lod \
  --name MyAsset \
  --rig-template humanoid \
  --generate-lods \
  --generate-collision

# LOD0 と LOD1 の表面誤差（Hausdorff/p95/RMS）＆3軸シルエット維持率を計測
multiview-qa compare ./out/rig_lod/Models/MyAsset_LOD0.glb ./out/rig_lod/Models/MyAsset_LOD1.glb

# PBR テクスチャ一式の解像度・2の冪乗・法線ベクトル整合性を定量チェック
multiview-qa check-textures ./out/export/Textures --expected-res 2048
```

### 5. Antigravity エージェントスキル＆検証 Critic の導入（任意）
```bash
cp -r skill/nanobanana-tripo-fbx ~/.gemini/config/skills/
cp agents/*.md ~/.gemini/config/agents/
```

---

## アーキテクチャ概要

```mermaid
flowchart TD
    R["課金前リスク判定<br/>(multiview-qa risk)"] --> A["Phase 1: 正射影マルチビュー生成<br/>(4面または6面 + CAD 0度ガイド)"]
    A --> B["Phase 2 ゲート（最大3ラウンド）"]
    B --> B1["定量画像QA (multiview_qa)<br/>+ @multiview-qa-critic"]
    B --> B2["@species-id-critic x 3（並列ブラインド）"]
    B1 --> B3{"PASS かつ 3/3 OK？"}
    B2 --> B3
    B3 -- "NG（R1-R2）" --> A
    B3 -- "NG（R3上限）" --> H1["人間へ差し戻し<br/>(HUMAN_APPROVED / 修正 / 中止)"]
    B3 -- "PASS" --> C["Phase 3: Tripo3D v3.1 Runner<br/>(--resume / 二重課金防止)"]
    C --> D["8方向QA撮影 + 3+1ゲート<br/>（再生成2回 / 計3回上限）"]
    D -- "PASS" --> F["Phase 4-5: Blender 5.2+ 後処理<br/>溶接 → 実UVマスクベイク → FBX/GLB"]
    D -- "上限到達" --> H2["人間へ差し戻し<br/>(パーツ分割 / Blender切替)"]
    F --> G["FBX & GLB 直接再インポートQA<br/>+ reimport_qa_report.json + HTMLレポート"]
```

---

## 4 アセット実証ベンチマーク

| アセット | ルック / スタイル | Phase 2（マルチビュー QA） | Phase 3（Tripo3D v3.1 + 3+1） | Blender 後処理・最終出力 | 結果 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. 中世の重装騎士** | スタイライズド PBR | **PASS (R3)** · 幾何 `9.18/10` · 3/3 OK | **PASS（1回目 4/4）** · 照合 `9.06/10` · IoU `0.920–0.946` | 非多様体 `76,318 → 7,342` · `29,997` tris · `1.85m` · 18ボーン | **全工程 PASS** |
| **2. トリケラトプス** | フォトリアル博物館 VFX | **R3 エスカレーション → 人間指示で修正 → PASS** · 幾何 `9.38/10` | **PASS（1回目 4/4）** · 照合 `9.28/10` · IoU `0.935–0.964` | 非多様体 `51,202 → 4` · `29,999` tris · `7.50m` · 21ボーン | **全工程 PASS** *(Human-in-the-Loop)* |
| **3. 35mm 一眼レフカメラ** | 精密プロダクト（無銘） | **R3 エスカレーション → `HUMAN_APPROVED`** · 幾何 `9.22/10` | **照合 PASS / ブラインド `2/3 OK`** · 水平 IoU `0.940–0.959` | 非多様体 `94,048 → 11,379` · 法線正射影で天面ダイヤル復元 · `44,813` tris | **ハイブリッド PASS** *(Tripo + 正射影補完)* |
| **4. 架空 14 インチノート PC** | インダストリアル | **PASS** · 3/3 OK | **エスカレーション（3/3 試行すべて NG）** · 薄板ヒンジ死角 | ゲートが仕様通り停止して差し戻し。最終 `8,016` tris は Blender 制作 | **正直な限界事例** |

### ショーケースハイライト

| トリケラトプス（最終 2K PBR） | 35mm 一眼レフ（天面/底面正射影復元） | 架空ノート PC（差し戻し後 Blender 制作） |
| :---: | :---: | :---: |
| ![Triceratops PBR](showcase/triceratops/pbr_4view_sheet.jpg) | ![SLR PBR](showcase/slr_camera/pbr_4view_sheet.jpg) | ![Laptop PBR](showcase/fictional_laptop/pbr_4view_sheet.jpg) |

---

## 開発ロードマップとライセンス

今後の計画（`v0.3.0`〜`v1.0.0`：表面誤差・異種モデル比較・リグテンプレート・20 アセット比較実験・マルチプロバイダー化）は [ROADMAP.md](ROADMAP.md)、変更履歴は [CHANGELOG.md](CHANGELOG.md) を参照してください。

[MIT License](LICENSE) の下で公開しています。
