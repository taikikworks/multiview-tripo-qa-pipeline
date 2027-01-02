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
5. **課金前の失敗リスク判定 & 正直な限界事例:** ノート PC のような薄板ヒンジ構造を課金前に `EXTREME` リスクとして警告。**7 カテゴリの作例公開**、4 題材・14 工程記録を用いた **条件 A〜E 比較分析**、および API 不要の **合成欠陥テスト**（`F1 = 1.000`）を分けて公開しています。

---

## 10 秒クイックスタート（API キー・Blender 不要！）

### パターン A: `pip` 導入後、手元の `.glb` / `.obj` をすぐ検査する

通常インストール（wheel / Git URL）には 16 種のプリセット・2 種の分割定義・合成ベンチマークがすべて同梱されています（※Git URL からの `pip install` だけではカレントディレクトリに `examples/` は展開されません）：

```bash
pip install "git+https://github.com/taikikworks/multiview-tripo-qa-pipeline.git@v0.5.11"

# 1. 同梱の 16 プリセット・2 分割定義を確認
multiview-qa presets

# 2. 手元の GLB を Unity 基準で検査し、HTML レポートを出力
multiview-qa inspect path/to/your_model.glb --preset unity --html-out out/report.html

# 3. 課金前に失敗リスクとパーツ分割案を判定
#    （通常インストール後も任意ディレクトリから実行できる絶対パスの `assembly_argv` / `assembly_command` を返します。
#      `laptop_assembly.yaml` では本体 `keyboard_base` の接地検査と `hinge` のワールド寸法検査を自動実行します）
multiview-qa risk "fictional 14-inch laptop"
multiview-qa plan-parts "fictional 14-inch laptop"

# 4. API 不要の合成欠陥テスト（手続き生成 7 メッシュ・F1 = 1.000）を実行
multiview-qa benchmark-synthetic
```

### パターン B: リポジトリを取得して同梱 `examples/` で試す

```bash
git clone https://github.com/taikikworks/multiview-tripo-qa-pipeline.git
cd multiview-tripo-qa-pipeline
pip install -e .

# 1. 同梱サンプル GLB を検査し、HTML レポートを出力（../examples/sample_asset.glb を相対参照）
multiview-qa inspect examples/sample_asset.glb --preset unity --html-out out/demo_report.html

# 2. 同梱マルチビュー画像の定量 QA を実行
multiview-qa check-views examples/sample_views --preset humanoid

# 3. API キー無しで Tripo3D Runner の入力・出力・予算チェックをドライラン
python scripts/tripo_multiview_runner.py \
  --dry-run --input-dir examples/sample_views --out-glb out/demo.glb --strict-views --max-credits 60
```

*（`out/demo_report.html` 内のスコア・チェック一覧・埋め込み画像・JSON は HTML 単体でオフライン閲覧できます。対話 3D ビューアを表示する場合はリポジトリ直下で `python -m http.server` を起動し `http://localhost:8000/out/demo_report.html` を開いてください）*

---

## 本番パイプライン実行（Tripo3D v3.1 + Blender 5.2+）

### 1. Tripo3D マルチビュー生成（安全・復旧対応）
`TRIPO_API_KEY` を環境変数または `.env` に設定します（`.env.example` 参照）：

```bash
# 入出力パス指定なしで残高だけ確認
python scripts/tripo_multiview_runner.py --balance-only

# 4 面画像（01_front..04_right または front..right 両対応）を単発上限・セッション総予算付きで送信
#   --max-credits    : 単発タスクの上限
#   --session-budget : セッション全体の総予算（GateSession.max_credits と対応）
#   --session-spent  : 今回送信前の累計消費済みクレジット
python scripts/tripo_multiview_runner.py \
  --input-dir ./views \
  --out-glb ./out/raw_tripo.glb \
  --strict-views \
  --max-credits 60 \
  --session-budget 120 \
  --session-spent 60 \
  --output-json ./out/tripo_summary.json

# 途中で中断した場合、再課金せずタスクを復旧
python scripts/tripo_multiview_runner.py --resume --out-glb ./out/raw_tripo.glb
```

> **公開前 GLB/FBX 再読込 QA・遠方書き出し精度・UV 和集合上限・4 視点フレーミング・YAML インラインコメント対応 (`v0.5.11`):**
> - **状態ファイル共有条件（`GateSession`）:** 同一ローカルファイルシステム上で複数スレッドや別プロセスが同じ `--state-json` を共有する場合、固定の別ファイル `<state>.lock`（Windows: `msvcrt.locking` / POSIX: `fcntl.flock`＋プロセス内スレッドロック）と一意な一時ファイル経由の `os.replace()` で「最新読込 → 検証 → 判定 → 保存」を直列化します（古いスナップショットの直接 `save()` は `ConcurrentStateModificationError` で拒否）。
> - **予算入力検証と「見積省略／明示 `0`」:** Gate・Runner・`TripoProvider` は負数・`NaN`・`±inf`・真偽値を計算や状態更新・API 送信の前に拒否し、破損 state は `CORRUPTED_STATE`（終了コード `2`）で原本を保護します。有効上限（`0` を含む）の下で `next_attempt_estimated_credits` の省略・`null` は費用不明として停止し、明示的な `0` のみ 0 クレジット見積として扱います。
> - **複数部品の遠方書き出し精度・公開前 GLB/FBX 再読込 QA・UV 上限・4 視点撮影・単一ロック（`qa/assembly.py` + `blender_assemble_parts.py`）:**
>   - **対応する `generator`:** `mesh` 未指定の部品は `procedural_box`（省略時の既定）と `procedural_cylinder` のみ対応します。未知文字列・空文字・空白のみ・`null`・真偽値・数値・配列・オブジェクトは事前検査で部品 ID・項目名・入力値付きエラー（終了コード `2`）として拒否します。
>   - **遠方配置の書き出し精度保持と公開前 GLB/FBX 再読込 QA:** 手続き立体部品の `size_m` は 3 成分すべて有限かつ `> 0` が必須です。外部メッシュの退化面判定（`imported_triangle_has_area()`）は全 6 順列で一致し（正面積面 0 枚は `degenerate_mesh`）、変換前後に退化面と孤立頂点を除去します。複数部品の配置・接地・BVH 接触距離は記載順非依存の `(min + max) / 2` 原点（`compute_order_independent_frame`）と `float64` オフセットで計算します。書き出し時は `split_float32_translation()` により各部品の配置を GLB・FBX（100 倍 cm スケーリング）の両方で厳密な float32 ノード平行移動と微小な float64 残差（一時メッシュ複製へ適用、終了時復元）へ分解し、`0 m`・`150 m`・`±4,096 m` でも GLB・FBX 双方で 7.900 / 7.999 mm の隙間を 0.001 mm 以内で保持します。さらに最終公開前に **staging 上の GLB・FBX の両方を空シーンへ再読込して Python `float64` で距離・寸法・UV 数を再計測**し、片方のみに異常や精度逸脱があっても公開を中止（`verdict="FAIL"`・終了コード `2`・`outputs=null`・既存の GLB/FBX/PNG をバイト一致で保護）します。※ファイル内の幾何座標精度の保持と、ゲームエンジン側の float32 描画シェーダ精度は別個の問題です。
>   - **外部メッシュ UV 和集合上限・`reproject_uv` 厳密検証・簡易 YAML コメント対応:** 明示した `mesh`（`.glb/.gltf/.fbx/.obj`）は既存 UV・シーム・範囲外 UV・材質参照を既定で保持します（UV 未設定オブジェクトのみ結合前に自動展開）。結合時はアクティブ UV 名が一致する場合も含め、早期リターン前に `compute_required_uv_layers()` で全 UV 名の和集合＋共通レイヤー要否を評価し、**Blender 再読込互換の上限 8 レイヤー**（一般的な glTF 2.0 仕様上限とは区別）を超える場合（`same9` / `different9`）は書き出し前に `uv_layer_limit_exceeded` で停止します（8 レイヤー以内の `same8` / `different8` は GLB・FBX 再読込後も 8 レイヤーを保持）。`reproject_uv` は厳密な真偽値のみを受け付け、PyYAML 非搭載時の簡易 YAML パーサー（`parse_simple_yaml()`）も引用符外の `# ...` インラインコメントを PyYAML 互換で除去し、引用符内の `#`（`'panel #1.obj'`）や空白無しの `false#literal`（文字列として拒否）を正しく扱います。
>   - **スケール・縦横比非依存の 4 視点プレビューフレーミング:** `compute_preview_camera_framing()` が接地後 AABB の 8 頂点を各視点カメラ基底（`front` / `side` / `top` / `hero`）へ投影し、正射影 `ortho_scale`・透視距離（占有率 88%）・視点別 `clip_start`/`clip_end` を厳密算出することで、`1 m`〜`800 m` 超や細長形状でも 4 視点すべての見切れ・クリップ消失を防ぎます。
>   - **単一ロック固定・取得失敗時の即時停止・4 ファイル一括保存:** すべての出力先書き込みは `TEMP`/`TMP`/`TMPDIR` に依存しない単一の既定ロック `<out_dir.parent>/.<out_dir.name>.multiview_qa_publish.lock`（または全プロセス共通の `lock_path`）で直列化します。取得失敗時は別パスへフォールバックせず即座に停止し（`OutputCommitLockDeniedError` / `OutputCommitLockTimeoutError`、既存ファイル・レポートを 1 バイトも変更せず終了コード `2`）、取得後の置換・復元・失敗レポート記録は同一ロック区間で完結します（二重失敗時は未復旧 `.bak` を保全して `RollbackIncompleteError`）。
> - **ブラインド作業フォルダ保護:** `stage_blind_images()` は実行ごとの専用 `blind_<unique>` サブディレクトリを使用し、コピー途中で一部書き込み後に失敗した場合も今回分の残骸のみを除去して元画像・既存ファイル・過去実行分を保護します。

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

## ベンチマークと検証範囲の整理

本リポジトリでは、対象と計算条件を混同しないよう以下の 3 つを明確に分けて公開しています：

1. **7 カテゴリの作例紹介:** 騎士・トリケラトプス・35mm 一眼レフ・架空ノート PC・オーク木製アームチェア・ヴァイキング戦斧・赤柴の 7 題材。`v0.5.0` で新規生成した 3 題材（椅子・斧・柴犬）の Tripo3D 実支払額は **計 180 クレジット**（各 60 クレジット、いずれも Attempt 1 通過）です。
2. **条件 A〜E 比較（4 題材・14 件の工程記録）:** 7 カテゴリの作例を公開しています。条件 A〜E の比較には、椅子・斧・柴犬・ノート PC の 4 題材から得た 14 件の工程記録を使用しました。人間の承認を含む条件 E では、欠陥あり 8 件・正常 6 件で記録上の正解と一致し、F1 は 1.000 でした。正常通過した工程 1 件あたりの集計値は、条件 A の 100 クレジット（600÷6）から条件 E の 60 クレジット（360÷6）へ 40% 低下しました。同じ題材の複数工程を含むため、完成品 1 点あたりの実請求額や未知の題材での検出率は別途検証が必要です。
3. **合成欠陥テスト (`multiview-qa benchmark-synthetic`):** 手続き生成した 7 メッシュ（正常 2＋意図的欠陥 5）によるオフライン定量検査（API 消費 0、`F1 = 1.000`）。

詳細な分析レポート・元データ・再集計手順: [benchmarks/BENCHMARK_REPORT.md](benchmarks/BENCHMARK_REPORT.md) · [benchmarks/empirical_ablation_v05.json](benchmarks/empirical_ablation_v05.json)

### 条件 A〜E 比較（4 題材・14 工程記録による条件別試算）

| 条件 | ゲート構成 | 欠陥検出率 (TPR) | 欠陥見逃し率 (FNR) | 誤棄却率 (FPR) | F1 | 正常通過工程 1 件あたり試算値 |
| :--- | :--- | :-: | :-: | :-: | :-: | :-: |
| **A** | QA なし *(条件別試算)* | `0.0%` (0/8) | `100.0%` (8/8) | `0.0%` (0/6) | `0.000` | `100.0` (`600÷6`) |
| **B** | 1 エージェント QA *(Agent B 単体・試算)* | `50.0%` (4/8) | `50.0%` (4/8) | `0.0%` (0/6) | `0.667` | `90.0` (`540÷6`) |
| **C** | 3 エージェント全員一致ブラインド *(試算)* | `87.5%` (7/8) | `12.5%` (1/8) | `16.7%` (1/6) | `0.875` | `60.0` (`300÷5`) |
| **D** | 定量 QA + 3 エージェント *(試算)* | `87.5%` (7/8) | `12.5%` (1/8) | `16.7%` (1/6) | `0.875` | `60.0` (`300÷5`) |
| **E** | **フル構成** *(定量 + 3体 + 3+1照合 + FBX/GLB直接QA & Texture QA + `HUMAN_APPROVED`)* | **`100.0%`** (8/8) | **`0.0%`** (0/8) | **`0.0%`** (0/6) | **`1.000`** | **`60.0`** (`360÷6`) |

### 7 カテゴリ実測結果

| アセット | カテゴリ / ルック | Phase 2（マルチビュー QA） | Phase 3（Tripo3D v3.1 + 3+1） | Blender 後処理・最終出力 | 結果 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. 中世の重装騎士** | `humanoid` · スタイライズド | **PASS (R3)** · 幾何 `9.18/10` · 3/3 OK | **PASS（1回目 4/4）** · 照合 `9.06/10` | 非多様体 `76,318 → 7,342` · `29,997` tris · `1.85m` · 18ボーン | **PASS** |
| **2. トリケラトプス** | `dinosaur` · 博物館 VFX | **R3 差し戻し → 修正 → PASS** · 幾何 `9.38/10` | **PASS（1回目 4/4）** · 照合 `9.28/10` | 非多様体 `51,202 → 4` · `29,999` tris · `7.50m` · 21ボーン | **PASS** *(Human-in-the-Loop)* |
| **3. 35mm 一眼レフカメラ** | `hard_surface` · 精密製品 | **R3 差し戻し → `HUMAN_APPROVED`** · `9.22/10` | **照合 PASS / ブラインド `2/3 OK`** | 非多様体 `94,048 → 11,379` · 法線正射影でダイヤル復元 · `44,813` tris | **ハイブリッド `HUMAN_APPROVED`** |
| **4. 架空 14 インチノート PC** | `difficult_hinged` · 工業製品 | **PASS** · 3/3 OK | **エスカレーション（3/3 NG）** · 薄板死角 | ゲートが仕様通り停止して差し戻し。最終 `8,016` tris は Blender 制作 | **正直な限界事例** |
| **5. オーク木製アームチェア** | `furniture` · フォトリアル | **R1 検出 (`0/3`) → R2 PASS** · 定量 `PASS` (`1.000`) | **PASS（1回目 4/4）** · 照合 **`9.30/10`** · 背板9本完全分離 | 非多様体 `89,858 → 1,991` · `19,992` tris · 直接FBX/GLB & 7種PBR `PASS` · LOD0–3 + `UCX` | **PASS** |
| **6. ヴァイキング戦斧** | `weapon` · リアル鋼＆革 | **R1・R2 検出 (`1/3`) → R3 `HUMAN_APPROVED`** · 定量 `PASS` | **PASS（1回目 4/4）** · 照合 **`9.00/10`** · IoU `0.926–0.944` | 非多様体 `33,316 → 468` · `15,000` tris · 直接FBX/GLB & 7種PBR `PASS` · LOD0–3 + `compare PASS` | **PASS** *(P2 `HUMAN_APPROVED`)* |
| **7. 赤柴（成犬）** | `quadruped` · フォトリアル | **R1〜R3 検出（定量 `0.862`）→ 左側面修正 → 定量 `0.995`** | **PASS（1回目 4/4）** · 照合 **`8.90/10`** · 4肢5肉球造形 | 非多様体 `49,024 → 24` · `28,000` tris · **21ボーン四足自動リグ（体積変化 `-0.74%`）** · LOD0–3 + `UCX` | **PASS** *(P2 `HUMAN_APPROVED`)* |

### ショーケースハイライト（v0.5.0 直接 FBX/GLB/PBR 比較 & 四足自動リグ）

| オーク木製アームチェア（FBX / GLB / PBR 比較） | ヴァイキング戦斧（FBX / GLB / PBR 比較） | 赤柴（21ボーン四足 Rest vs Action ポーズ） |
| :---: | :---: | :---: |
| ![Armchair Comparison](showcase/wooden_armchair/material_comparison.jpg) | ![Axe Comparison](showcase/battle_axe/material_comparison.jpg) | ![Shiba Pose](showcase/shiba_inu/pose_compare_sheet.jpg) |

| トリケラトプス（最終 2K PBR） | 35mm 一眼レフ（天面/底面正射影復元） | 架空ノート PC（差し戻し後 Blender 制作） |
| :---: | :---: | :---: |
| ![Triceratops PBR](showcase/triceratops/pbr_4view_sheet.jpg) | ![SLR PBR](showcase/slr_camera/pbr_4view_sheet.jpg) | ![Laptop PBR](showcase/fictional_laptop/pbr_4view_sheet.jpg) |

---

## 開発ロードマップとライセンス

今後の計画（`v0.6.0`〜`v1.0.0`：20 アセット拡張・異種モデル実測・マルチプロバイダー実装・PyPI 公開）は [ROADMAP.md](ROADMAP.md)、変更履歴は [CHANGELOG.md](CHANGELOG.md) を参照してください。

[MIT License](LICENSE) の下で公開しています。
