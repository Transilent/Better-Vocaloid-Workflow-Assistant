<p align="center">
  <img src="assets/app.png" width="84" alt="VWA アイコン">
</p>

<h1 align="center">VWA · Vocaloid Workflow Assistant</h1>

<p align="center">
  <strong>Windows 向けオールインワン歌声合成ワークフロー支援デスクトップアプリ</strong><br>
  楽曲準備 · 歌詞連動調声 · マルチトラック・コーラス修音 · 12 形式プロジェクト変換 · 16 トラック・ネイティブミックス · 動画合成＆投稿準備
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest">
    <img src="https://img.shields.io/github/v/release/Transilent/Better-Vocaloid-Workflow-Assistant?label=Release&color=3b6ce8" alt="Latest Release">
  </a>
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/Transilent/Better-Vocaloid-Workflow-Assistant/ci.yml?branch=main&label=CI" alt="CI Status">
  </a>
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/actions/workflows/codeql.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/Transilent/Better-Vocaloid-Workflow-Assistant/codeql.yml?branch=main&label=CodeQL" alt="CodeQL">
  </a>
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6" alt="Windows x64">
  <a href="LICENSE">
    <img src="https://img.shields.io/github/license/Transilent/Better-Vocaloid-Workflow-Assistant?color=43c58e" alt="MIT License">
  </a>
  <img src="https://img.shields.io/badge/QQ%20Group-490619616-12B7F5" alt="QQ Group 490619616">
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <strong>日本語</strong>
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest"><strong>v4.0.0 をダウンロード</strong></a> ·
  <a href="docs/UserGuide.en.md">利用ガイド (EN)</a> ·
  <a href="docs/UserGuide.zh-CN.md">利用ガイド (中文)</a> ·
  <a href="CHANGELOG.md">変更履歴</a> ·
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose">不具合報告</a>
</p>

---

## v4.0.0 の主な新機能

- **純 MIT C++17 ネイティブ 5 スロット・ミックスコア（GPL 外部依存ゼロ）**：標準同梱の `vwa_mixdown_core.dll`（MIT）がディエッサー、4 バンド EQ、ゲート、コンプレッサー、リバーブ、トゥルーピーク・リミッターを高速処理（**25x+**）。GPL Pedalboard および LGPL `vwa_limiter.dll` を完全廃止し、初期状態からすぐ利用できます。
- **次世代ボーカル分離＆ピッチ解析パイプライン**：オプションの **Mel-Band RoFormer Duality+KARA2** 3 ステム高精度分離（Apache-2.0・WebGPU/CPU 自動フォールバック）、**SwiftF0 + RMVPE** 協調ピッチ抽出と異常スパイク抑制、非破壊の **FoxJoy Reverb_HQ** 解析専用デ・リバーブ、**広東語**歌詞認識、Auto-BPM・ドライボーカル診断、調声画面の対話型ノート検品を追加。
- **Studio A + Liquid Glass ネイティブ UI（Qt 6.10.3）**：`CNDY1390/liquid-glass-surfaces` と `Kyant0/AndroidLiquidGlass` に着想を得た Qt Quick 6 リキッドグラス表現＆スプリング動力学（ソフトウェア描画時は自動降格）、ネイティブ `Win32FramelessHost`、全エディター共通 `QUndoStack`、`pageActive` 休止、8 ドメイン分割の日本語・英語・簡体字中国語 UI を実装。
- **統合セットアップ＆メンテナンスツール（`VWA-Setup-4.0.0-x64.exe`）＋軽量化ポータブル版**：オンライン導入、ゼロコピーのトランザクション上書き更新（自動ロールバック対応）、旧版からのオフライン移行を 1 本に統合。不要ランタイムを 150 MiB 以上削減し、全コア・オプションモデルを ModelScope の固定コミットにミラー済み。
- **信頼性強化・コーラス修音・12 形式安全変換**：`Win32JobObject` による子プロセス一括終了、2 世代 `.bak` 原子復旧、SQLite WAL プリセット索引、`lxml` 優先の安全な XML 解析、Signalsmith Stretch（MIT）ネイティブ修音、および **ACE Studio CLI ピッチ転送**・ACEP2 アンカー解析を含む 12 形式非破壊変換を提供。

---

## 主なワークスペース

| ワークスペース | 内容 |
| --- | --- |
| **準備** | ローカル音声や Bilibili の BV 番号・リンクを読み込み（一括キュー・安全一時停止対応）、メインボーカル・コーラス・伴奏を分離。日本語・英語・中国語・広東語の歌詞と音符を認識し、Auto-BPM・解析専用デ・リバーブを経て MIDI、USTX、VSQX、VPR、ACEP、UFData、SVP（SV1/SV2）を書き出します。 |
| **調声** | タスクやローカルの SVP / SV2（`version: 203+` 独立グループ対応）、USTX、VPR、VSQX、ACEP、UFData を開き、対話型ノート検品・歌詞連動編集・ピッチ描画・参照歌唱マッピング・実測校正を行い、別ファイルに保存します。 |
| **コーラス修音** | 複数トラックの歌声ステムと参照 MIDI を使ったフレーズ単位のピッチ／ダイナミクス修音と Signalsmith Stretch 連続試聴・ステム書き出し。 |
| **プロジェクト変換** | 12 種類の歌声合成プロジェクト形式を元ファイル非破壊で相互変換し、トラック分割・読み込み整合性検証・ACE Studio CLI ピッチ転送・LRC / SRT 書き出しを行います。 |
| **かんたんミックス** | 標準内蔵の MIT `vwa_mixdown_core.dll` による最大 16 トラック連続 PCM ミキサー。音量・パン・ミュート／ソロ・タイミング補正・リバーブセンド・共有ボーカルバス EQ／ディエッサー／コンプレッサー／リミッター・A/B 試聴・WASAPI ホットプラグ復旧に対応。 |
| **動画合成＆投稿** | 元動画または静止画カバーと Mixdown の自動位置合わせ・プレビュー試聴・合成、サムネイル・タイトル・クレジット整理（Bilibili アップロード支援、小紅書向けローカル引き渡しパッケージ）。 |
| **モデル・部品＆設定** | 言語・機能別に Qwen3-ASR（必要時の Qwen ランタイム補完含む）、Mel-Band RoFormer Duality+KARA2、BS-RoFormer ONNX/PyTorch、FoxJoy 解析デ・リバーブを一括導入・SHA-256 検証。テーマ（ダーク／ライト）・リキッドグラス・表示言語（日本語／英語／簡体字中国語）・[プリセット管理](docs/PresetLibrary.en.md)に対応。 |
| **Agent／MCP（任意）** | 互換ホスト向け 8 個の制作・診断ツールを提供する独立オプション（汎用コマンド実行機能は含みません）。 |

---

## ダウンロードとインストール

[**VWA v4.0.0 リリースページ**](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest)から用途に合わせて選択してください。全パッケージで日本語・英語・簡体字中国語の UI を切り替えられます。

| 導入方法 | おすすめ対象 | ダウンロードファイル | 特徴 |
| --- | --- | --- | --- |
| **⭐ 統合セットアップ（推奨）** | 新規導入＆旧版からの非破壊上書き更新・移行 | `VWA-Setup-4.0.0-x64.exe`（単一実行ファイル） | 日本語 UI・ダーク／ライト対応のゼロ依存ブートストラッパー。画面上で **Core 軽量版 / Full 完全版** と保存先を選び、ModelScope 優先ミラー・マルチスレッド再開・SHA-256 検証・ロールバック付き上書き更新を行います。 |
| **ポータブル版 · Core 軽量版** | 軽量ダウンロード・必要なモデルだけ後入れしたい方・v3 からの移行 | `VWA-Windows-x64-Core.zip`（単一 ZIP） | 全ワークベンチ、Qt 6.10.3、内蔵 MIT ミックスコア、基礎ランタイムを同梱。大型 AI モデルは「モデル・部品」から必要時にワンクリック追加または旧版から移行できます。 |
| **ポータブル版 · Full 完全版** | オフライン保管・全モデル同梱 | `VWA-Windows-x64.zip.001`… + `portable-metadata-full.json` + `Merge-PortableParts.ps1` | 中国語／広東語／英語 Qwen3-ASR 重み＆ランタイムを含む完全構成。 |

> **ご注意**：GitHub 自動生成の **Source code** および更新用 ZIP（`VWA-Program-Update.zip`、`VWA-App-Update-*.zip`、`VWA-Runtime-Upgrade-*.zip`）は単体では起動できません。

### ポータブル版 Full の結合手順

`VWA-Windows-x64.zip.001`…、`portable-metadata-full.json`、`Merge-PortableParts.ps1` を同じフォルダーに保存し、PowerShell で次を実行します。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Merge-PortableParts.ps1
```

生成された `VWA-Windows-x64.zip`（または単一の `VWA-Windows-x64-Core.zip`）を短い書き込み可能なパス（例：`D:\Apps`）に展開し、`VWA` フォルダー内の **`VWA.exe`** を起動してください。各ファイルは `SHA256SUMS.txt` で検証できます。

---

## 旧バージョンからのアップグレード

| 現在のバージョン | アップグレード手順 | データの保持 |
| --- | --- | --- |
| **`v3.0.0`** | **`VWA-Setup-4.0.0-x64.exe`** を起動し、既存の v3.0.0 フォルダーを指定して**非破壊上書き更新**してください（または新フォルダー導入後に内蔵オフライン移行を実行）。 | `config.json`（出力先・外観設定含む）、`jobs/`、`user-presets/`、`cache/accounts/`、`cache/tuning-sessions/`、`publish-packages/`、`dependencies/optional/`、追加済みモデルを自動保持（失敗時は自動ロールバック）。 |
| **`v4.0.0-beta.1` ～ `beta.5`** | **`VWA-Setup-4.0.0-x64.exe`** で既存フォルダーを上書き更新して正式版へ移行します（`beta.5` はアプリ内更新確認にも対応）。 | 設定・タスク・プリセット・ログイン状態・WebGPU ランタイム・追加済み重みをすべて保持。 |
| **`v0.3.x` ～ `v2.1.0`** | **`VWA-Setup-4.0.0-x64.exe`** で非破壊上書き更新または新フォルダーへのオフライン移行を実行します。 | 既存の設定・タスク・プリセット・追加モデルを保持します。 |

---

## 動作環境と GPU サポート

- **対応 OS**：Windows 10 / 11 x64（Python 3.12 および Qt 6.10.3 ランタイム同梱）。歌声合成には別途対応エディターと歌声ライブラリが必要です。
- **NVIDIA / AMD / Intel GPU**：基本 DirectML ＋ オプション **Mel-Band RoFormer Duality+KARA2（ONNX WebGPU）** で 3 ステム高精度分離が可能（NVIDIA では旧 PyTorch CUDA BS-RoFormer も選択可）。
- **内蔵 GPU・VRAM 8 GB 以下**：ソフトウェアアダプターを自動回避し、OOM / TDR 発生時は自動的に CPU へフォールバックして処理を継続します。
- **CPU・リモートデスクトップ環境**：ソフトウェア描画を自動検出し GPU シェーダー効果を安全に無効化。分離・ピッチ抽出・ミックスすべて CPU のみで動作します。

---

## ドキュメントとお問い合わせ

- **ユーザーコミュニティ**：QQ グループ **`490619616`**
- **不具合報告・要望**：[GitHub Issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose)（日本語・英語・中国語に対応。設定 → 更新とこのアプリについて → 環境サマリーをコピーで匿名化済み診断情報を添付できます）
- **関連ドキュメント**：[利用ガイド (EN)](docs/UserGuide.en.md) · [利用ガイド (中文)](docs/UserGuide.zh-CN.md) · [調声ガイド (EN)](docs/TuningWorkflow.en.md) · [ポータブル版ガイド (EN)](docs/Portable.en.md) · [更新プロトコル (EN)](docs/UpdateProtocol.en.md) · [変更履歴](CHANGELOG.md)

---

## 謝辞とライセンス

以下のオープンソースプロジェクト・コントリビューターの皆様に感謝いたします。

| プロジェクト / コントリビューター | VWA での用途 |
| --- | --- |
| [Vocal2Midi](https://github.com/Xiantaidu/Vocal2Midi) | 音符認識と日・英・中・広東語歌詞アラインメント。 |
| [LibreSVIP](https://github.com/SoulMelody/LibreSVIP) | 12 形式の歌声合成プロジェクト読み書き・変換。 |
| [Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch) | コーラス修音ワークベンチの高品質連続ピッチシフト・フォルマント保持（MIT）。 |
| [SwiftF0](https://github.com/lars76/swift-f0) | 高速・高精度ピッチ抽出とスパイク抑制（MIT）。 |
| [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui)／[UVR モデル](https://github.com/TRvlvr/model_repo) | MDX 歌声分離・FoxJoy 解析デ・リバーブモデル重み。 |
| [Mel-Band RoFormer Duality+KARA2](https://huggingface.co/datasets/Transilent/vwa-release-mirror)／[Pymss](https://github.com/pymss-project/pymss)／[becruily BS-RoFormer karaoke](https://huggingface.co/becruily/bs-roformer-karaoke) | 追加の分離エンジンと高精度 3 ステムモデル。 |
| [CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces)／[Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass) | Qt Quick 6 リキッドグラス光学シェーダー＆スプリング動力学（Apache-2.0）。 |
| [@reqiqiu111](https://github.com/reqiqiu111) | [ACE Studio CLI ピッチ転送](https://github.com/reqiqiu111/ace-studio-ufdata-pitch-importer) · UFData のピッチ出力と再読込検証、ACEP2 のピッチアンカー解析。 [#42](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/42) |
| [@AU-ki](https://github.com/AU-ki) | BS-RoFormer ONNX エクスポートツール（`tools/export_roformer_onnx.py`）および各種 GPU での WebGPU 検証。 |
| [Pymss Studio](https://github.com/pymss-project/pymss-studio) | UI・モデル管理設計参考。 |
| [PyWORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder)／[WORLD](https://github.com/mmorise/World) | 参照歌唱の音響分析。 |
| [163MusicLyrics](https://github.com/jitwxs/163MusicLyrics) / [yt-dlp](https://github.com/yt-dlp/yt-dlp) / [FFmpeg](https://ffmpeg.org/) / [Playwright](https://github.com/microsoft/playwright-python) | 歌詞検索・メディア取得・音動画処理・投稿支援。 |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime)／[PyTorch](https://pytorch.org/)／[Qt Quick・PySide6](https://doc.qt.io/qtforpython-6.10/) | 推論ランタイム・デスクトップ UI。 |
| [NumPy](https://numpy.org/)、[SciPy](https://scipy.org/)、[librosa](https://librosa.org/)、[SoundFile](https://github.com/bastibe/python-soundfile)、[Mido](https://github.com/mido/mido)、[Pillow](https://python-pillow.org/) | 数値・音声・MIDI・画像処理。 |

組み込まれた Vocal2Midi 処理には [GAME](https://github.com/openvpi/GAME)、[HubertFA](https://github.com/wolfgitpr/HubertFA)、[LyricFA](https://github.com/wolfgitpr/LyricFA)、[RomajiASR](https://github.com/Xiantaidu/RomajiASR)、[llama.cpp](https://github.com/ggml-org/llama.cpp) も使用されています（詳細は[上流プロジェクトの謝辞](dependencies/vocal2midi2/ACKNOWLEDGEMENTS.md)を参照）。

- **ライセンス**：VWA 独自のコード（ネイティブ C++17 `vwa_mixdown_core.dll` を含む）は [MIT ライセンス](LICENSE)です。第三者コード・ランタイム・モデルのライセンスは[第三者に関する通知](THIRD_PARTY_NOTICES.md)および [v4.0.0 ランタイム通知](docs/ThirdPartyRuntime.md)をご確認ください。
