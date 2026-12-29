<p align="center">
  <img src="assets/app.png" width="84" alt="VWA アイコン">
</p>

<h1 align="center">VWA · Vocaloid Workflow Assistant</h1>

<p align="center">
  <strong>Windows 向けオープンソース歌声合成補助ワークベンチ</strong><br>
  音源分離・採譜 · 調声・歌詞入力 · ボーカル補正 · マルチトラックミックス · PV 出力 · 形式変換
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest">
    <img src="https://img.shields.io/github/v/release/Transilent/Better-Vocaloid-Workflow-Assistant?label=Release&color=3b6ce8" alt="Latest Release">
  </a>
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/Transilent/Better-Vocaloid-Workflow-Assistant/ci.yml?branch=main&label=CI" alt="CI Status">
  </a>
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6" alt="Windows x64">
  <a href="LICENSE">
    <img src="https://img.shields.io/github/license/Transilent/Better-Vocaloid-Workflow-Assistant?color=43c58e" alt="MIT License">
  </a>
  <a href="https://www.bilibili.com/video/BV1nmS3zCE4t/">
    <img src="https://img.shields.io/badge/Bilibili-%E5%AE%9F%E6%A9%9F%E3%83%87%E3%83%A2-FB7299?logo=bilibili&logoColor=white" alt="Bilibili 実機デモ動画">
  </a>
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <strong>日本語</strong>
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest"><strong>最新版をダウンロード</strong></a> ·
  <a href="https://www.bilibili.com/video/BV1nmS3zCE4t/"><strong>実機デモ動画</strong></a> ·
  <a href="docs/UserGuide.en.md">ユーザーガイド (EN)</a> ·
  <a href="docs/ROADMAP.md">ロードマップ</a> ·
  <a href="CHANGELOG.md">更新履歴</a> ·
  <a href="https://vwa.transilent.dev/feedback">フィードバック</a>
</p>

---

## 概要

VWA は、楽曲単位でカバー制作やボーカル処理の前後工程を 1 つの画面にまとめた Windows 用デスクトップツールです。編集や書き出しはデフォルトで別ファイルとして保存され、元の音声やプロジェクトを上書きしません。

<p align="center">
  <img src="docs/images/manual/preparation.png" width="880" alt="VWA 準備画面">
</p>

<p align="center">
  🎬 <strong>実機デモ動画</strong>：<a href="https://www.bilibili.com/video/BV1nmS3zCE4t/">VWA 実機デモ — パラメータ付き自動採譜・ボーカル補正・PV ワークベンチ（Bilibili · BV1nmS3zCE4t）</a>
</p>

> 商用音源や合成エンジン自体は同梱していません。最終的な歌唱合成は Synthesizer V、VOCALOID、OpenUtau、TuneLab、ACE Studio などのエディターで行います。

---

## 主な機能

- **準備（分離・採譜・既存プロジェクトへの原唱注入）**：ローカル音声/動画・Bilibili リンクの読み込み（バッチキュー・任意 N トラック干声対応）に加え、既存プロジェクトのノートと歌詞を 100% 保持したまま原唱パラメータを疎な制御点で注入するデュアルモードに対応。不変ステージキャッシュ＋4 種類のクロストーク補正＋**15 秒 A/B 試聴**、解析専用リバーブ除去、中/広東/日/英の歌詞認識・句読点保持、**TuneLab** / **ACE Studio** へのワンクリック送信を備えます。
- **校正とクイック調声（3 タブ：校正・歌詞／スタイル・書き出し／品質チェック）**：YRC/LRC 優先のフレーズ分割、ピンイン自動スペース整形＋ノートを変えない漢字参照付与、ソフトピアノ代替試聴、疎な制御点（中央値 3–6 点/ノート）による複数フレーズのマルチスタイル一括適用＆インライン蒸留、さらに外部エディターで書き出した干声を原唱と比較する **品質チェック（A/B 試聴・ホスト別ネイティブチャンネル提案）**、**`commonnote` クリップボード JSON** に対応。
- **AI Agent / MCP 連携**：クロスプラットフォーム軽量パッケージ **`vwa-mcp 4.3.3`**（[PyPI](https://pypi.org/project/vwa-mcp/)・公式 MCP Registry `io.github.Transilent/vwa-mcp`、`uvx vwa-mcp` 対応）と Windows デスクトップ完全版 MCP（10 ツール・25 種以上の `song_ops`、スコア診断 `audit_score`・ホスト納品検証 `finalize_host_project`・中国語声調チェック・自動ハモリ対応）を提供。
- **ボーカル補正（コーラス）**：連続ピッチのピアノロールによるピッチ・タイミング・ゲイン微調整。仮想歌手のみ使う場合は設定からナビゲーションを非表示にできます。
- **マルチトラックミックス**：外部 VST 不要の 16 トラックリアルタイムミキサー（音量、パン、4 バンド EQ、ディエッサー、コンプ、リバーブ、A/B 比較、スペクトラム）、±30 秒の自動位置合わせと波形ドラッグ／オフセット微調整、さらに **REAPER `.rpp` マルチトラック書き出し** に対応。
- **PV・動画出力**：コンポーネント管理対応のオフライン **JIZURA** テキスト PV（各プロジェクト形式・`.lrc`/`.srt` から歌詞軸を自動抽出）、1 枚絵 PV（16:9 / 9:16、波形・字幕・ハードウェアエンコード対応）、通常の音声差し替え書き出し。
- **形式変換**：`SVP`、`USTX`、`VPR`、`VPRX`、`VSQX`、`ACEP`、`UFData`、`TLPX` / `TLP`（TuneLab）、`UST`、`SVIP`、`CCS`、`DS`、`DSPX`、`MusicXML`、`MIDI`、`LRC` / `SRT` など 16 形式以上に対応。
- **UI・環境**：ダーク優先 **Prism Frost 液態ガラス（Liquid Glass）** Qt 6 インターフェース（中/英/日対応）、統合モーフィングドック、`Ctrl+K` コマンドパレット、`F1` / `Ctrl+/` ショートカット一覧、GPU/CPU 自動判別、内蔵モデル/コンポーネント管理、RSA-SHA256 署名検証＋WAL アトミック更新＆自動ロールバック。

---

## ダウンロードと更新

[**VWA リリースページ**](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest)から **`VWA-Setup-<バージョン>-x64.exe`** を入手してください。

- **Split Layout v2＋Pure Core 方式**：まず軽量な **Pure Core 本体**（展開時 約 689 MB）を WAL アトミック構成でインストールし、セットアップ Step 3 で必要なモデルパック（**AI 基礎パック**／**日本語歌詞パック**／**中国語歌詞パック**）を自由に選択して導入できます。手動展開向けの **`VWA-Core-<バージョン>-x64.zip`** も併せて提供します。
- **`v4.3.0` 以降からの更新**：アプリ内の **設定 → 更新とバージョン情報 → 更新を確認** から RSA-SHA256 署名検証済みのファイル差分更新（`VWA-Delta` / `VWA-Program-Update`）を安全に適用できます。小さな機能追加や不具合修正は直接 `stable` に公開し、大型機能やアーキテクチャ変更は `beta` で先行検証します。
- **`v4.0–v4.2.4` や `v3.x` からの更新**：旧版 VWA を終了し、`VWA-Setup-<バージョン>-x64.exe` で既存ルートフォルダーを指定して上書き更新すると、設定・プロジェクト・ダウンロード済みモデルを引き継いだまま Split Layout v2 へ無損移行します（未分類ファイルも `data/migrated-unclassified/` に退避保存）。

> Windows 10 / 11 x64 専用です。`VWA-Program-Update.zip`、`VWA-Delta-*.zip`、または Source code アーカイブは手動解凍しないでください。

---

## 開発参加・ドキュメント

- [ドキュメント索引](docs/README.md) · [ロードマップ](docs/ROADMAP.md) · [コントリビュートガイド (EN)](CONTRIBUTING.md) · [開発者ガイド (ZH)](docs/DeveloperGuide.zh-CN.md)
- 今後の重点開発テーマは **v4.2 実機エディター検証・品質チェック改善**、**16+ 形式の互換性向上**、**AMD/Intel WebGPU・ONNX モデル評価**、**中/広東語の音素ゴールドデータ整備**、および日本語翻訳・ドキュメントの充実です。

## 謝辞・ライセンス

コミュニティ貢献者の [@reqiqiu111](https://github.com/reqiqiu111)（ACE Studio ピッチ連携）、[@AU-ki](https://github.com/AU-ki)（BS-RoFormer ONNX / WebGPU 検証）、**@耀光听雪**（アップデーター状態整合性の調査・修正パッチ）、**@茉茶旷世奇才**（GAME 8 ステップ／モード適応デコード閾値、RMVPE 語尾トリム・同音高エネルギー谷検出、N トラック干声インポート＆声部自動分類、帯状 DP 歌詞照合・原位置換詞の設計貢献）をはじめ、すべてのオープンソース上流プロジェクトに感謝いたします。

VWA 本体コードは [MIT ライセンス](LICENSE)です。サードパーティ製コンポーネントとモデル重みは各ライセンスに従います（[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）。
