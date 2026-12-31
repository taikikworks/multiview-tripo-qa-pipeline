---
name: nanobanana-tripo-fbx
description: キャラクター・動物・モンスター・武器・家具・プロップ等のあらゆる 3D アセットを「Nano Banana 厳密正射影マルチビュー生成（CAD 0°ガイド併用）→ 独立幾何 QA（multiview-qa-critic）＋ 3エージェント種別認識＆確認ゲート（3/3合格まで再生成・3回NGでユーザー差し戻し）→ Tripo3D v3.1 API 3D化 → Tripo上り 3エージェント種別チェック＋1エージェント設定画照合ゲート（再生成2回までOK・NGでユーザー差し戻し）→ Blender 5.2+ UVシーム溶接＆AI欠陥リペア → ゲーム用ローポリ最適化・2K PBR 6種ベイク・リギング → Unity/Unreal/Godot 向け FBX/GLB 出力＆再インポート QA」まで一気通貫で制作する汎用ハイブリッドパイプライン。
---

# Multi-View → Tripo3D → Blender → Game FBX/GLB QA-Gated Pipeline

あらゆる 3D アセット（人型キャラ・動物・モンスター・乗り物・武器・プロップ等）を、**①厳密正射影マルチビュー生成＆独立幾何 QA＋3エージェント種別認識ゲート合格（最大3回、NG時はユーザー戻し） → ②Tripo3D v3.1 API でハイディテール 3D 素体取得＆3エージェント種別チェック＋1エージェント設定画照合ゲート合格（再生成2回までOK、NG時はユーザー戻し） → ③Blender 5.2+ で UV シーム溶接・AI 欠陥リペア・最適化・2K PBR ベイク・リギング → ④Unity / Unreal / Godot 向け FBX/GLB 出力＆空シーン再インポート QA** まで一貫制作する標準手順。

---

## 作業ディレクトリ規約（プロジェクト非依存）
- 出力先：カレントワークスペース配下の `tripo_assets/<asset_name>/`
  - `views/`：`01_front.png`, `02_left.png`, `03_back.png`, `04_right.png`（必要に応じ `05_top.png`, `06_bottom.png`）＋ `<asset_name>_multiview_sheet.png`
  - `tripo/`：Tripo 投入用 4面セット、`<asset_name>_attempt1.glb`, `*.task.json`, `qa_renders/`（Tripo 上り検証用多方向レンダリング）
  - `blend/`：`<asset_name>_refined.blend`, `<asset_name>_game_ready.blend`
  - `export/`：ゲームエンジン別パッケージ（`Models/*.fbx` / `*.glb`, `Textures/*.png`, `Preview/*.png`, `README.md`）

---

## Phase 0：ターゲット仕様＆ビュー戦略の決定
1. **対象カテゴリと Tripo 4面投入モードの選択**（Tripo `multiview_to_model` は `[front, left, back, right]` の 4スロット仕様）：
   - **モード A（通常 4面 — 人型キャラ・四足動物・直立モンスター・武器・プロップ）**：
     - `[front (0°), left (90°: 正面が左向き), back (180°), right (270°: 正面が右向き)]` を生成・投入。
   - **モード B（直立回転 4面 — 昆虫・魚・平たい対象など上面情報が支配的な対象）**：
     - 6面（上・下・前・後・左・右）を生成し、Tripo 投入時のみ上面を `front` 側へ直立回転した 4面へ変換。Blender インポート後に水平復元する。
2. **ターゲットエンジン＆ポリゴン予算の確定**：
   - Mobile: `5–15k tris` / 1024–2048px
   - Unity / PC / Console 標準: `20–50k tris` / 2048px（Unity 6種 PBR: `Albedo`, `Normal` [+Y OpenGL], `MetallicSmoothness`, `AO`, `Roughness`, `CoatMask`）
   - Godot / Web: `10–30k tris` / `.glb`
   - Unreal: FBX（DirectX `-Y` Normal 変換に注意）

---

## Phase 1：厳密正射影マルチビュー生成（CAD 0°ガイド併用）
1. **マスター基準ビュー（1枚目）を単独生成＆目視ロック**：
   - 最も情報量が多い面を最初に 1枚だけ生成。
   - 必須指定：**正方形 1:1**、**純白 `#FFFFFF` 無影背景**（ドロップシャドウ・床線・文字ゼロ）、**フラット拡散スタジオ光**、**厳密正射影（0° アイレベル）**、細いパーツが本体と癒着しない清潔な白い隙間ポーズ。
2. **直交軸の生成（1〜2 並列・503 対策）**：
   - 側面図は学習バイアスで俯瞰になりやすいため、**「厳密 0.0° 水平アイレベル」「反対側のパーツは手前側の裏に完全に隠れること」「足元が 1 本の水平ラインに揃うこと」**を明示する。
3. **CAD シルエットガイド併用（仰角ズレ・自動ズーム防止）**：
   - 既存 2 面の X/Y 実測 BBox から Python（PIL/NumPy）で **純白背景＋グレーシルエットのみの 0° ガイド図**を生成し参照入力する。
4. **左右対称対象のミラー整合＆等倍スケール正規化**：
   - 左右対称な対象は `right` を `left` の完全水平ミラーで生成し、縦横比を崩さない等倍スケーリングで接地ライン `ymax` と全高を一致させる。

---

## Phase 2：独立 QA 検証ゲート（幾何 QA ＋ 3エージェント種別認識＆確認ゲート）
**自己合格禁止**。Tripo3D へ送る前に、以下の 2 段階を **両方合格** させる。

### 2-A. 幾何・正射影・背景 QA（`@multiview-qa-critic`）
- Python 定量計測（解像度・純白背景・左右対称 IoU・クロスビュースケール・接地ライン誤差）＋全ビュー目視監査＋3D 整合性チェックを行い、`VERDICT: PASS [accepted]` を取得する。

### 2-B. 3エージェント種別認識＆確認ゲート（`@species-id-critic` × 3体並列・ブラインド）
- **ブラインド厳守**：フォルダ名・ファイル名から対象名を除去した中立ステージングフォルダ（例：`_blind_review/batch_01/view_01.png`）を用意し、3 体のプロンプトには正解の対象名を一切書かない。
- **3 体の独立ロール**：
  1. `Agent A`（全体シルエット・プロポーション・分類同定）
  2. `Agent B`（診断的細部特徴：角・指蹄・操作部・模様・構造細部）
  3. `Agent C`（類似種／類似カテゴリ鑑別・クロスビュー矛盾および破綻検出）
- **合格条件（3/3 全員一致必須）**：3 体全員が対象を正しく認識し、かつ全員 `CONFIRMATION: OK`。
- **再生成ループ＆ユーザー差し戻しルール（最大 3 回）**：
  - 幾何 QA 不合格または 3 体中 1 体でも `NG` なら該当ビューを修正して再チェック。
  - **3 回連続で 3/3 合格に至らなかった場合は自動生成を停止し、3 体の指摘一覧と最新シートを添えてユーザーへ差し戻す。**

---

## Phase 3：Tripo3D v3.1 API による 3D 素体生成 ＆ 3+1 エージェント上り検証ゲート

### 3-A. Tripo3D API 実行
環境変数 `TRIPO_API_KEY` を設定し、`scripts/tripo_multiview_runner.py` を実行する：
```bash
python scripts/tripo_multiview_runner.py \
  --input-dir tripo_assets/<asset_name>/tripo/input_views \
  --out-glb tripo_assets/<asset_name>/tripo/<asset_name>_attempt1.glb \
  --model v3.1-20260211 --geometry-quality detailed --texture-quality detailed
```

### 3-B. Tripo 上り多方向 QA レンダリング撮影
取得した生 `.glb` を `scripts/render_tripo_qa_sheet.py` で Blender 5.2+ ヘッドレス撮影し、正射影 6 面＋斜め 3/4 2 面のシート（`tripo_qa_sheet.png`, `tripo_qa_iso_sheet.png`）を書き出す：
```bash
blender -b --factory-startup --python-exit-code 1 -P scripts/render_tripo_qa_sheet.py -- \
  --glb tripo_assets/<asset_name>/tripo/<asset_name>_attempt1.glb \
  --out-dir tripo_assets/<asset_name>/tripo/qa_renders/attempt_1 --mode standard
```

### 3-C. Tripo 上り 3+1 エージェント独立検証ゲート（計 4 体並列）
1. **種別チェック × 3 エージェント（`@species-id-critic` × 3、完全ブラインド）**：Tripo レンダリング画像のみを中立パスで渡し、3/3 全員 `CONFIRMATION: OK` を確認。
2. **設定画照合チェック × 1 エージェント（`@tripo-reference-critic` × 1）**：承認済みマルチビューと Tripo レンダリングを比較し、`VERDICT: PASS [accepted]` を確認。

### 3-D. Tripo 再生成ループ＆ユーザー差し戻しルール（再生成は 2 回まで OK）
- **総合合格条件**：種別チェック 3/3 合格 AND 設定画照合 1/1 合格（計 4/4）。
- 不合格時は指摘を踏まえて最大 2 回まで再生成（計 3 回試行）。2 回の再生成でも合格しない場合、または `@tripo-reference-critic` が設定画側起因（`REFERENCE_ISSUE_DETECTED`）と診断した場合は自動処理を停止してユーザーへ差し戻す。

---

## Phase 4–5：Blender 5.2+ 溶接・2K PBR 6種ベイク・リギング・Dual FBX / GLB 出力＆空シーン再インポート QA
1. **座標・実寸正規化＆UV シーム溶接（必須）**：`ob.data.transform(Matrix)` で Unity 標準（`-Y` 前方、`+Z` 上、`Z_min = 0.000 m`、実寸メートル）へ正規化し、`bmesh.ops.remove_doubles` で Tripo の UV 境界頂点分離を溶接する。
2. **ローポリ最適化＆2K PBR 6種ベイク**：溶接済み連続 MikkTSpace メッシュのまま `Smart UV Project`＋Selected-to-Active Cycles ベイク＋**18パス NumPy UV パディング**＋Pure-Python PNG 書き出し（`Albedo`, `Normal` [+Y OpenGL], `MetallicSmoothness`, `AO`, `Roughness`, `CoatMask`）。必要に応じて承認済み `05_top.png` / `06_bottom.png` を World Normal マスク経由で正射影投影補修する。
3. **リギング＆Dual FBX / GLB エクスポート**：領域分離ウェイト（未割当頂点 `0`・最大 4 ボーン影響）を設定し、`Rigged.fbx`＋`Static.fbx`＋`.glb` を出力。
4. **空シーン再インポート QA（必須）**：新しい空の Blender シーンへ FBX を再インポートし、`scale == (1,1,1)`・実寸・`z_min ≈ 0.000`・未割当頂点 `0` を検証。書き出した 2K PNG テクスチャのみで Cycles PBR 4面シートおよび Rest vs Action ポーズ比較シートを撮影し、必ず目視確認してから完了とする。
