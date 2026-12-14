<p align="center">
  <img src="assets/app.png" width="84" alt="VWA アイコン">
</p>

<h1 align="center">VWA · Vocaloid Workflow Assistant</h1>

<p align="center">
  <strong>楽曲準備から動画投稿まで、1 本で完結する Windows 向けオープンソース歌声合成スタジオ</strong><br>
  ボーカル分離 · 採譜＆歌詞認識 · 調声 · コーラス修音 · 12 形式変換 · 16 トラックミックス · 動画出力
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
  <img src="https://img.shields.io/badge/QQ%20Group-490619616-12B7F5" alt="QQ Group 490619616">
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <strong>日本語</strong>
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest"><strong>v4.0.2 をダウンロード</strong></a> ·
  <a href="docs/UserGuide.en.md">利用ガイド (EN)</a> ·
  <a href="docs/UserGuide.zh-CN.md">利用ガイド (中文)</a> ·
  <a href="CHANGELOG.md">変更履歴</a> ·
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose">不具合報告</a>
</p>

---

## VWA の強み

- **いくつものツールを行き来しないオールインワン制作**：音声ファイル（または Bilibili リンク）を入れるだけで、ボーカル・コーラス・伴奏の分離、採譜と歌詞認識、調声・修音、16 トラックミックス、動画合成と投稿準備まで一気通貫で進められます。
- **12 形式の歌声合成プロジェクトを非破壊で相互変換**：Synthesizer V（SV1 / SV2）、OpenUtau（USTX）、VOCALOID（VPR / VSQX）、ACE Studio（ACEP / UFData・ピッチ直接転送）、MIDI など主要 12 形式に対応し、元ファイルは一切上書きしません。
- **環境構築不要・完全無料（MIT）・幅広い GPU 対応**：Python の導入や有料プラグインは不要。NVIDIA / AMD / Intel 内蔵 GPU および CPU 環境でそのまま動作します。

---

## v4.0 の主な進化

- **よりクリアな分離と自然なピッチ抽出**
  - メイン・コーラス・伴奏を 1 回で高精度に分離する次世代 3 ステムモデル（各社 GPU 加速＆CPU 自動フォールバック対応）を追加；
  - ピッチ解析を刷新し、不自然な落ち込みやスパイクを大幅低減。解析専用の非破壊デ・リバーブ（書き出しボーカルには一切手を付けず採譜精度のみ向上）も搭載；
  - **日本語・英語・中国語・広東語**の歌詞認識、Auto-BPM、調声画面での対話型ノート検品に対応。
- **外部プラグイン不要の 16 トラック・ネイティブミックスを標準内蔵**
  - 独自開発の高速ネイティブミックスエンジンを内蔵し、旧版の外部プラグイン導入が不要に；
  - ボーカルと伴奏を入れるだけで EQ、ディエッサー、コンプレッサー、リバーブ、リアルタイムスペクトラム、ラウドネス一致 A/B 試聴がすぐ使えます。
- **透明感ある Liquid Glass UI と快適な操作性**
  - ダーク／ライト両対応の洗練された UI、日本語・英語・中国語の即時切替、**ACE Studio ピッチ転送**、`Ctrl+K` コマンドパレット＆ウィンドウ全体へのドラッグ＆ドロップ対応。
- **より軽く・速く、旧版からワンクリックで非破壊アップグレード**
  - 不要ランタイムを 150 MB 以上削減し、Full 版も v3.0.0 より軽量化；
  - 統合ツール `VWA-Setup-4.0.2-x64.exe` で **Core 軽量版**（約 512 MB）と **Full 完全版**（約 4.67 GB）を自由に選択でき、旧版フォルダーを指定するだけで設定・プロジェクト・モデルを保持したまま上書き更新できます（v4.0.x からはアプリ内ホットフィックスで約 3.5 MB 更新可能）。

---

## ダウンロードとアップグレード

[**VWA v4.0.2 リリースページ**](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest)から入手してください：

- **⭐ おすすめ：`VWA-Setup-4.0.2-x64.exe`** — 起動して **Core** または **Full** と保存先を選ぶだけで、最速ミラーからの分割ダウンロード・SHA-256 検証・展開まで全自動で行います。
- **ポータブル ZIP** — **Core** は `VWA-Windows-x64-Core.zip` を展開して `VWA.exe` を起動。**Full** は `.001`～`.003`、`portable-metadata-full.json`、`Merge-PortableParts.ps1` を同じフォルダーに置き `powershell -NoProfile -ExecutionPolicy Bypass -File .\Merge-PortableParts.ps1` で結合して展開します。
- **v4.0.0 / v4.0.1 からの更新** — アプリ内の **設定 → 更新と情報 → 更新を確認** から約 3.5 MB の差分ホットフィックスを適用できます。
- **v3.0.0 / v4.0.0 ベータ版からのアップグレード** — 旧版 VWA を終了し、`VWA-Setup-4.0.2-x64.exe` で既存フォルダーを指定して上書き更新してください（タスク・設定・カスタム出力先・プリセット・追加モデルはすべて保持され、古い不要ファイルは自動整理されます）。

> 対応 OS：Windows 10 / 11 x64。歌声合成には対応エディターと歌声ライブラリが必要です。GitHub 自動生成の Source code はインストーラーではありません。

---

## ドキュメント・コミュニティ・謝辞

- **ドキュメント**：[利用ガイド (EN)](docs/UserGuide.en.md) · [利用ガイド (中文)](docs/UserGuide.zh-CN.md) · [調声ガイド (EN)](docs/TuningWorkflow.en.md) · [ポータブル版 (EN)](docs/Portable.en.md) · [変更履歴](CHANGELOG.md)
- **お問い合わせ**：QQ グループ **`490619616`** ｜ [GitHub Issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose)
- **謝辞**：[Vocal2Midi](https://github.com/Xiantaidu/Vocal2Midi)、[LibreSVIP](https://github.com/SoulMelody/LibreSVIP)、[Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch)、[SwiftF0](https://github.com/lars76/swift-f0)、[UVR](https://github.com/Anjok07/ultimatevocalremovergui)、[Pymss](https://github.com/pymss-project/pymss)、[PyWORLD / WORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder)、[FFmpeg / Jellyfin](https://github.com/jellyfin/jellyfin-ffmpeg)、[ONNX Runtime](https://github.com/microsoft/onnxruntime)、[Qt Quick / PySide6](https://doc.qt.io/qtforpython-6.10/)、および [@reqiqiu111](https://github.com/reqiqiu111)（ACE Studio ピッチ転送 [#42](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/42)）、[@AU-ki](https://github.com/AU-ki)（ONNX WebGPU）、[CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces) / [Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass) の皆様に深く感謝いたします。

VWA 独自コードは [MIT ライセンス](LICENSE)、第三者コンポーネントおよびモデルは[第三者通知](THIRD_PARTY_NOTICES.md)・[ランタイム通知](docs/ThirdPartyRuntime.md)に従います。
