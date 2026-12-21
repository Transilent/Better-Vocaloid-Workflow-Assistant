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
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <strong>日本語</strong>
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest"><strong>最新版をダウンロード</strong></a> ·
  <a href="docs/UserGuide.en.md">ユーザーガイド (EN)</a> ·
  <a href="docs/ROADMAP.md">ロードマップ</a> ·
  <a href="CHANGELOG.md">更新履歴</a> ·
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose">Issue</a>
</p>

---

## 概要

VWA は、楽曲単位でカバー制作やボーカル処理の前後工程を 1 つの画面にまとめた Windows 用デスクトップツールです。編集や書き出しはデフォルトで別ファイルとして保存され、元の音声やプロジェクトを上書きしません。

<p align="center">
  <img src="docs/images/manual/preparation.png" width="880" alt="VWA 準備画面">
</p>

> 商用音源や合成エンジン自体は同梱していません。最終的な歌唱合成は Synthesizer V、VOCALOID、OpenUtau、TuneLab、ACE Studio などのエディターで行います。

---

## 主な機能

- **準備（分離・採譜・歌詞）**：ローカル音声/動画または Bilibili リンクの読み込み（バッチキュー対応）、リード/コーラス/伴奏分離（不変ステージキャッシュ＋4 種類のクロストーク補正ポリシー切替＋**15 秒ラウドネス一致 A/B 試聴**）、解析専用リバーブ除去、テンポ推定・ノート抽出・ピッチ抽出・独立した MIDI 共有音符抑制・形式連動の歌唱パラメータ選択、中/広東/日/英の歌詞認識・アライメント、**TuneLab** / **ACE Studio** へのワンクリック送信。
- **調声・一括歌詞入力**：非破壊 3 レイヤー編集（ノート、スタイル/参照区間、手描きピッチ）、**`commonnote` クリップボード JSON** のコピー＆貼り付け（1 ステップ Undo/Redo 対応）、最大 4,096 ノートの一括歌詞入力、VOCALOID 向けの**中国語ピンイン（声調なし）**変換。
- **ボーカル補正（コーラス）**：連続ピッチのピアノロールによるピッチ・タイミング・ゲイン微調整。仮想歌手のみ使う場合は設定からナビゲーションを非表示にできます。
- **マルチトラックミックス**：外部 VST 不要の 16 トラックリアルタイムミキサー（音量、パン、4 バンド EQ、ディエッサー、コンプ、リバーブ、A/B 比較、スペクトラム）、±30 秒の自動位置合わせと波形ドラッグ／オフセット微調整、さらに **REAPER `.rpp` マルチトラック書き出し** に対応。
- **PV・動画出力**：コンポーネント管理対応のオフライン **JIZURA** テキスト PV（各プロジェクト形式・`.lrc`/`.srt` から歌詞軸を自動抽出）、1 枚絵 PV（16:9 / 9:16、波形・字幕・ハードウェアエンコード対応）、通常の音声差し替え書き出し。
- **形式変換**：`SVP`、`USTX`、`VPR`、`VPRX`、`VSQX`、`ACEP`、`UFData`、`TLPX` / `TLP`（TuneLab）、`UST`、`SVIP`、`CCS`、`DS`、`DSPX`、`MusicXML`、`MIDI`、`LRC` / `SRT` など 16 形式以上に対応。
- **UI・環境**：Qt 6 インターフェース（ライト/ダーク、中/英/日対応）、`Ctrl+K` コマンドパレット、`F1` / `Ctrl+/` ショートカット一覧、GPU/CPU 自動判別、内蔵モデル/コンポーネント管理、更新適用後の自動ヘルスチェック＆ロールバック。

---

## ダウンロードと更新

[**VWA リリースページ**](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest)から **`VWA-Setup-<バージョン>-x64.exe`** を入手してください。

- **Core 軽量版**（約 512 MB、大型モデルは必要に応じてアプリ内から追加）または **Full 完全版**（約 4.67 GB、主要モデル同梱）を選択できます。
- **`v4.x` からの更新**：アプリ内の **設定 → 更新とバージョン情報 → 更新を確認** から約 3.5 MB のホットフィックスを適用できます。小さな機能追加や不具合修正は直接 `stable` に公開し、大型機能やランタイム変更のみ `beta` で先行公開します。
- **`v3.0.0` 以前からの更新**：旧版 VWA を終了し、`VWA-Setup-<バージョン>-x64.exe` で既存ルートフォルダーを指定して上書き更新してください（設定・プロジェクト・モデルは引き継がれます）。

> Windows 10 / 11 x64 専用です。`VWA-Program-Update.zip` や Source code アーカイブは手動解凍しないでください。

---

## 開発参加・ドキュメント

- [ドキュメント索引](docs/README.md) · [ロードマップ](docs/ROADMAP.md) · [コントリビュートガイド (EN)](CONTRIBUTING.md) · [開発者ガイド (ZH)](docs/DeveloperGuide.zh-CN.md)
- 今後の重点開発テーマは **M6 ホワイトボックス原唱模倣**、**M7 楽曲単位 MCP 2.0＆デスクトップ連携**、**M8 SynthV 2 Pro ライブブリッジ**、各形式の互換性向上と日本語翻訳の充実です。

## 謝辞・ライセンス

コミュニティ貢献者の [@reqiqiu111](https://github.com/reqiqiu111)（ACE Studio ピッチ連携）、[@AU-ki](https://github.com/AU-ki)（BS-RoFormer ONNX / WebGPU 検証）、**@耀光听雪**（アップデーター状態整合性の調査・修正パッチ）、**@茉茶旷世奇才**（GAME 8 ステップ／モード適応デコード閾値、RMVPE 語尾トリム・同音高エネルギー谷検出、N トラック干声インポート＆声部自動分類、帯状 DP 歌詞照合・原位置換詞の設計貢献）をはじめ、すべてのオープンソース上流プロジェクトに感謝いたします。

VWA 本体コードは [MIT ライセンス](LICENSE)です。サードパーティ製コンポーネントとモデル重みは各ライセンスに従います（[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)）。
