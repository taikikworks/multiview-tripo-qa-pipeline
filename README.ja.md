# Multi-View → Tripo3D → Game-Ready FBX/GLB: マルチエージェント QA ゲート付き 3D アセット制作パイプライン

[English](README.md) | [日本語](README.ja.md)

マルチビュー正射影設定画から **Tripo3D v3.1** と **Blender 5.2+** を経て、ゲームエンジン向け 3D アセット（2K PBR 6種テクスチャ + Dual FBX / GLB）を生成するための、**マルチエージェント QA ゲート＆Human-in-the-Loop パイプライン**です。

> **このリポジトリの位置づけ（正直な前提）:**  
> これは「プロンプト 1 発で完璧な 3D モデルが全自動で出る魔法のツール」では**ありません**。AI による 3D 生成パイプラインでは、視点間のプロポーション崩れ、解剖学的・構造的な破綻、UV シーム分裂、書き出し時の無言破損が日常的に発生します。  
> 本リポジトリは、それらを **独立したブラインド検証エージェント（3体合議＋設定画照合＋定量幾何チェック）** と **再生成上限＋人間への差し戻し（エスカレーション）境界** によって制御するワークフロー設計・ポータブル CLI スクリプト群・**4 種の実証ベンチマーク（限界・差し戻し事例を含む）** をまとめたものです。

---

## アーキテクチャ概要

各工程に**独立した読み取り専用の検証サブエージェント（Critic）**と再生成の上限回数を組み込み、破綻した形状がそのままリギングやゲームエンジンへ流れない設計になっています。

```mermaid
flowchart TD
    A["Phase 1: 厳密正射影マルチビュー生成<br/>(4面または6面 + CAD 0度プロポーションガイド)"] --> B["Phase 2 ゲート（最大3ラウンド）"]
    B --> B1["@multiview-qa-critic<br/>Python 定量チェック（IoU / ズレ / 接地 / 白背景）"]
    B --> B2["@species-id-critic x 3（並列ブラインド検証）<br/>対象種別の正しく独立した認識・欠陥監査"]
    B1 --> B3{"幾何QA PASS<br/>かつ 3/3 全員OK？"}
    B2 --> B3
    B3 -- "NG（1〜2回目）" --> A
    B3 -- "NG（3回上限到達）" --> H1["ユーザーへ差し戻し<br/>（続行 / 局所修正 / 中止を判断）"]
    B3 -- "PASS" --> C["Phase 3: Tripo3D v3.1 multiview_to_model<br/>(scripts/tripo_multiview_runner.py)"]
    C --> D["Blender ヘッドレス 8方向 QA シート撮影<br/>(scripts/render_tripo_qa_sheet.py)"]
    D --> E["Phase 3 ゲート（再生成2回まで / 計3回上限）"]
    E --> E1["@species-id-critic x 3（並列ブラインド検証）<br/>3Dモデル単体での種別認識・破綻監査"]
    E --> E2["@tripo-reference-critic x 1<br/>Tripo レンダ画像 vs 承認済み設定画の照合"]
    E1 --> E3{"4/4 全会一致 PASS？"}
    E2 --> E3
    E3 -- "NG（1〜2回目）" --> C
    E3 -- "NG（3回上限到達）" --> H2["ユーザーへ差し戻し<br/>（続行 / Blender切替 / 中止を判断）"]
    E3 -- "PASS" --> F["Phase 4-5: Blender 5.2+ ポスト処理<br/>(scripts/blender_postprocess_template.py)<br/>UVシーム溶接 → デシメート → Cycles 2K PBR 6種ベイク<br/>→ リギング → FBX / GLB 出力"]
    F --> G["空シーン FBX 再インポート QA（必須）<br/>（寸法・ポリゴン数・ウェイト・Cycles 4面目視検証）"]
```

### 設計の 4 つの柱

1. **3エージェント並列ブラインド合議（`@species-id-critic` × 3）:** 検証エージェントには **ファイル名・ターゲット種別名・プロンプト履歴を一切渡しません**。画像を匿名パス（`blind_01..N`）へコピーしてから渡し、3体全員が独立に対象を正しく認識し、重大欠陥ゼロと判定した場合のみ通過します。
2. **定量＋目視の幾何 QA（`@multiview-qa-critic`）:** Python / NumPy / PIL で各視点の高さ・奥行きのズレ率、左右対称 IoU、接地面ラインの水平ズレ、白背景汚染を数値計測したうえで `PASS` / `FAIL` を判定します。
3. **設定画忠実度チェック（`@tripo-reference-critic`）:** Tripo3D 出力 GLB を Blender で 8 方向レンダリングし、承認済みの Phase 2 設定画と直接比較して、体積歪み・パーツ欠損・癒着・テクスチャ破綻を検出します。
4. **上限回数による自動停止＆人間への差し戻し:** Phase 2 は最大 3 ラウンド、Phase 3 は再生成 2 回（計 3 試行）まで。構造的に AI が苦手な題材では無駄なクレジット消費を止め、客観データを添えて人間の判断に戻します。

---

## 4 種アセットの実証ベンチマーク

テイストも形状難度も異なる 4 題材でエンドツーエンド検証を行い、強い領域と限界（差し戻し境界）の両方を記録しました。

| アセット | ルック / スタイル | Phase 2（マルチビュー QA） | Phase 3（Tripo3D v3.1 + 3+1 ゲート） | Blender 後処理・最終出力 | 結果 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1. 中世の重装騎士** | スタイライズド<br/>ダークファンタジー PBR | **PASS（3回目）**<br/>幾何 `9.18/10` · ブラインド `3/3 OK` | **PASS（1回目で 4/4 一発通過）**<br/>照合 `9.06/10` · ブラインド `3/3 OK`<br/>シルエット IoU `0.920–0.946` | 非多様体エッジ `76,318 → 7,342` 溶接 · `29,997` tris · 全高 `1.85m` · 18ボーンリグ（未割当 `0`）· 2K PBR 6種 | **全工程 PASS** |
| **2. トリケラトプス** | フォトリアル<br/>博物館 VFX 品質 | **3回目エスカレーション → 人間指示で修正 → PASS**<br/>幾何 `9.38/10` · ブラインド `3/3 OK`<br/>*(前足の蹄 4本→古生物学準拠の 3本へ修正)* | **PASS（1回目で 4/4 一発通過）**<br/>照合 `9.28/10` · ブラインド `3/3 OK`<br/>IoU `0.935–0.964` · フリル縁骨 14/14 整合（誤差 `≤2.5°`） | 非多様体エッジ `51,202 → 4` 溶接 · `29,999` tris · 実寸 `7.50m` · 21ボーン四足リグ（頭骨・フリル 100% 剛体固定）· 2K PBR 6種 | **全工程 PASS**<br/>*(Human-in-the-Loop 成功例)* |
| **3. クラシック 35mm 一眼レフカメラ** | 精密プロダクト<br/>（無銘・非ブランド） | **3回目エスカレーション → 人間承認**<br/>幾何 `9.22/10`（高さズレ `0.22%`, 上下面 IoU `0.9666`）· ブラインド `1/3 OK` *(巻上げレバー部)* | **照合 PASS / ブラインド `2/3 OK`**<br/>水平4面 IoU `0.940–0.959` · 光軸ズレ `0.08%`<br/>*(Tripo 水平4面仕様により天面・底面が死角)* | 非多様体エッジ `94,048 → 11,379` 溶接 · **法線方向正射影投影**で承認済み天面/底面ダイヤル刻印を 2K ベイク復元 · `44,813` tris · 4ボーン可動リグ | **ハイブリッド PASS**<br/>*(Tripo + Blender 正射影補完)* |
| **4. 架空 14 インチノート PC** | インダストリアル<br/>フォトリアル | **PASS**<br/>ブラインド `3/3 OK` | **エスカレーション（3/3 試行すべて NG）**<br/>Mode A / Mode B / 36°傾斜すべて失敗<br/>*(薄板ヒンジ構造の死角・底面ゴム足転写)* | ゲートが設計通り自動進行を停止してユーザーへ差し戻し。最終ショーケース（`8,016` tris）はユーザー判断で Blender 制作 | **正直な限界事例**<br/>*(安全ゲートが正常動作)* |

---

### ショーケース（実証ビジュアル）

#### 1. 中世の重装騎士（スタイライズド・ダークファンタジー PBR）
*承認済み 4 面設定画 → Tripo3D 生出力 8 方向 QA → 最終 2K PBR ベイク＆18 ボーンポーズ検証*

| Phase 2 承認済みマルチビュー | Phase 3 Tripo3D 生出力 QA シート |
| :---: | :---: |
| ![Knight Multi-View](showcase/medieval_knight/multiview_sheet.jpg) | ![Knight Tripo QA](showcase/medieval_knight/tripo_qa_sheet.jpg) |

| 再インポート済み最終 FBX（2K PBR 4 面） | 18 ボーン Generic リグ動作検証 |
| :---: | :---: |
| ![Knight Final PBR](showcase/medieval_knight/pbr_4view_sheet.jpg) | ![Knight Pose Compare](showcase/medieval_knight/pose_compare_sheet.jpg) |

---

#### 2. トリケラトプス（フォトリアル博物館 VFX）
*ブラインド検証パネルが「前足の蹄が 4 本に見える（古生物学的には内側 3 本＋外側パッド）」という微細な誤りを検出し、人間判断で局所修正した後に Tripo3D 1 回目（`9.28/10`）で一発通過した実例です。*

| Phase 2 承認済みマルチビュー | Phase 3 Tripo3D 生出力 QA シート |
| :---: | :---: |
| ![Triceratops Multi-View](showcase/triceratops/multiview_sheet.jpg) | ![Triceratops Tripo QA](showcase/triceratops/tripo_qa_sheet.jpg) |

| 再インポート済み最終 FBX（2K PBR 4 面） | 21 ボーン四足リグ（頭骨・フリル剛体固定） |
| :---: | :---: |
| ![Triceratops Final PBR](showcase/triceratops/pbr_4view_sheet.jpg) | ![Triceratops Pose Compare](showcase/triceratops/pose_compare_sheet.jpg) |

---

#### 3. クラシック 35mm 一眼レフカメラ（精密プロダクト・ハードサーフェス）
*Tripo3D `multiview_to_model` は水平 4 面入力のみのため、天面のダイヤル刻印や底面プレートが死角になります。Phase 4 の Cycles 2K ベイク時に、Blender のワールド法線マスク（`+Z` / `-Z`）を使って承認済みの `05_top` / `06_bottom` を正射影投影することで、シャッター速度刻印（`B–1000`）・フィルムカウンター `12`・被写界深度目盛・底面電池蓋を鮮明に復元しました。*

| Phase 2 承認済み 6 面設定画 | Phase 3 Tripo3D 生出力 QA シート |
| :---: | :---: |
| ![SLR Multi-View](showcase/slr_camera/multiview_sheet.jpg) | ![SLR Tripo QA](showcase/slr_camera/tripo_qa_sheet.jpg) |

| 再インポート済み最終 FBX（2K PBR＋天面/底面投影復元） | 4 ボーン機能リグ（フォーカスリング／シャッター） |
| :---: | :---: |
| ![SLR Final PBR](showcase/slr_camera/pbr_4view_sheet.jpg) | ![SLR Pose Compare](showcase/slr_camera/pose_compare_sheet.jpg) |

---

#### 4. 架空 14 インチノート PC（正直な限界・エスカレーション事例）
*6 面設定画は通過したものの、薄い板をヒンジで開いたクラムシェル構造は水平 4 面 Image-to-3D の構造的な弱点であり、Mode A / Mode B / 36° 傾斜の 3 試行すべてでキーボード死角やゴム足転写が発生しました。3+1 ゲートが仕様通り 3 回で停止してユーザーへ差し戻したため、破綻モデルが下流へ流出する事故を防げました（下記右は差し戻し後に Blender で仕上げた最終モデル）。*

| Phase 2 承認済み 6 面設定画 | ユーザー差し戻し後に Blender 制作した最終 PBR |
| :---: | :---: |
| ![Laptop Multi-View](showcase/fictional_laptop/multiview_sheet.jpg) | ![Laptop Final PBR](showcase/fictional_laptop/pbr_4view_sheet.jpg) |

---

## 実戦から得た技術知見（Tripo3D + Blender 5.2+）

検証を通じて遭遇し、スクリプトおよびスキルへ組み込んだ代表的なハマりどころです。

- **Tripo3D の UV シーム分裂（5万〜9.4万の非多様体エッジ）:** Tripo 生出力の GLB は UV アイランド境界ごとに頂点が分裂しています。デシメートやベイクの前に必ず `bmesh.ops.remove_doubles(dist=1e-4)` で溶接してください（トリケラトプスでは非多様体エッジが `51,202 → 4` へ激減）。
- **ハードサーフェスで Cycles ベイク前に `EdgeSplit` を入れてはいけない:** ローポリ側に `EdgeSplit` があると 90° エッジでベイクレイが発散し、法線・アルベドに白い斑点（欠け）が出ます。必ず**溶接された連続メッシュ**のまま MikkTSpace 接空間法線でベイクしてください。
- **ヘッドレス Blender では `transform_apply` に頼らない:** 選択コンテキスト次第で無言スキップされるケースがあるため、`ob.data.transform(Matrix)` で頂点へ直接回転・スケールを焼き込み、`matrix_world` を単位行列に戻すのが最も安全です。
- **純 Python PNG 書き出し + 18 パス UV パディング:** ヘッドレス環境の `bpy.data.images.save()` は 0 バイト出力になることがあるため、`scripts/blender_postprocess_template.py` では NumPy でピクセルを取得し、18 パスの 8 近傍 UV アイランド膨張（ミップマップのにじみ防止）をかけて `zlib`/`struct` で確実に PNG を出力します。
- **Tripo 4 スロット死角の正射影復元:** 水平 4 面入力の死角となる天面・底面ディテールは、Phase 4 の Cycles ベイク時にワールド法線マスク（`+Z` / `-Z`）で承認済み `05_top` / `06_bottom` を投影してテクスチャへ統合できます。

---

## クイックスタート

### 1. 前提環境

- **Python 3.10+** および `requirements.txt`:
  ```bash
  pip install -r requirements.txt
  ```
- **Blender 5.2+**（Blender 5.2.1 で動作確認済。Cycles CPU / GPU 対応）
- **Tripo3D API キー**（環境変数 `TRIPO_API_KEY` に設定。`.env.example` 参照）
- *（エージェント自動オーケストレーションを使う場合）* **Antigravity** などのスキル＋読み取り専用サブエージェント対応環境、およびマルチビュー画像生成ツール（Nano Banana / Gemini Image 等）。

### 2. エージェント用スキル＆検証 Critic の導入（Antigravity 例）

```bash
# オーケストレーションスキル
cp -r skill/nanobanana-tripo-fbx ~/.gemini/config/skills/

# 独立・読み取り専用 QA エージェント群
cp agents/*.md ~/.gemini/config/agents/
```

### 3. CLI スクリプト単体での実行（エージェント無しでも動作）

`scripts/` 配下の 3 スクリプトは通常のターミナルから単体実行できます。

#### Step A: 4 面画像から Tripo3D v3.1 で 3D モデル生成
`./views/` に `01_front.png`, `02_left.png`, `03_back.png`, `04_right.png` を配置して実行します。
```bash
export TRIPO_API_KEY="tsk_your_key_here"   # PowerShell: $env:TRIPO_API_KEY="tsk_your_key_here"
python scripts/tripo_multiview_runner.py \
  --input-dir ./views \
  --out-glb ./out/raw_tripo.glb \
  --geometry-quality detailed \
  --texture-quality detailed
```

#### Step B: ヘッドレス Blender で 8 方向 QA シートを撮影
```bash
blender -b --factory-startup --python-exit-code 1 \
  -P scripts/render_tripo_qa_sheet.py -- \
  --glb ./out/raw_tripo.glb \
  --out-dir ./out/qa_renders \
  --mode standard
```
6 方向正射影 + 2 方向アイソメトリック画像、結合シート `tripo_qa_sheet.png`、およびメッシュ統計 `tripo_qa_meta.json` が出力されます。

#### Step C: 溶接・デシメート・2K PBR 6 種ベイク・FBX/GLB 出力＆再インポート QA
```bash
blender -b --factory-startup --python-exit-code 1 \
  -P scripts/blender_postprocess_template.py -- \
  --glb ./out/raw_tripo.glb \
  --out-dir ./out/export \
  --name MyAsset \
  --target-height 1.85 \
  --target-tris 30000 \
  --tex-res 2048
```
以下が一括生成されます:
- `MyAsset_Static.fbx` および `MyAsset.glb`（`-Y` 正面・`+Z` 上・足元 `Z_min = 0.000m` に正規化）
- 2K PBR 6 種マップ（`_Albedo.png`, `_Normal.png`, `_MetallicSmoothness.png`, `_AO.png`, `_Roughness.png`, `_CoatMask.png`）
- 空シーンへ FBX を再インポートして検証した `reimport_qa_4view.png` および `reimport_qa_report.json`

---

## 正直な制約・コスト目安

- **コストと所要時間:** 3 体並列ブラインド検証・画像再生成・Tripo3D 再試行には、相応の VLM トークン、画像生成クォータ、Tripo3D API クレジットを消費します。1 アセットあたり **15〜45 分** 程度を見込んでください。
- **Human-in-the-Loop 前提:** 厳密な古生物学的ディテールや精密工業製品では、上限到達時の人間判断が品質とコストのバランスを取る要になります。
- **薄板ヒンジ構造の限界:** 生き物・キャラクター・甲冑・彫像・塊感のある機械ボディでは非常に高精度ですが、ノート PC のような極薄ヒンジ構造は 4 面 Image-to-3D の弱点です。Phase 3 ゲートで早期検知して Blender 制作へ切り替える運用を推奨します。
- **リギングの個別最適化:** `scripts/blender_postprocess_template.py` は静的メッシュ整形・2K PBR ベイク・再インポート QA を汎用処理します。キャラクターや四足動物のボーン構成（騎士 18 ボーン、トリケラトプス 21 ボーン等）は題材ごとの要件に応じて追加してください。

---

## リポジトリ構成

```text
multiview-tripo-qa-pipeline/
├── README.md                              # 英語版ドキュメント
├── README.ja.md                           # 日本語版ドキュメント
├── LICENSE                                # MIT ライセンス
├── .env.example                           # 環境変数テンプレート
├── requirements.txt                       # Python 依存ライブラリ（requests, Pillow, numpy）
├── agents/                                # 独立・読み取り専用 QA Critic 定義
│   ├── multiview-qa-critic.md             # 定量幾何＆視点整合性チェッカー
│   ├── species-id-critic.md               # 3体並列ブラインド種別認識＆欠陥チェッカー
│   └── tripo-reference-critic.md          # Tripo 出力 vs 承認済み設定画の照合チェッカー
├── skill/
│   └── nanobanana-tripo-fbx/
│       └── SKILL.md                       # 一気通貫オーケストレーションスキル定義
├── scripts/                               # 単体動作可能な Python / Blender 5.2+ スクリプト
│   ├── tripo_multiview_runner.py          # Tripo3D v2 OpenAPI 実行スクリプト
│   ├── render_tripo_qa_sheet.py           # ヘッドレス Blender 8方向 QA シート撮影
│   └── blender_postprocess_template.py    # 溶接・デシメート・2K PBR 6種ベイク・FBX/GLB 出力＆再インポート QA
└── showcase/                              # 4 種ベンチマークの軽量ビジュアル証拠
    ├── medieval_knight/
    ├── triceratops/
    ├── slr_camera/
    └── fictional_laptop/
```

---

## ライセンス

[MIT License](LICENSE) の下で公開しています。
