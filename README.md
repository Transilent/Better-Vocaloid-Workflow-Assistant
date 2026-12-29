<p align="center">
  <img src="assets/app.png" width="84" alt="VWA Icon">
</p>

<h1 align="center">VWA · Vocaloid Workflow Assistant</h1>

<p align="center">
  <strong>Open-source desktop companion workbench for singing-voice synthesis on Windows</strong><br>
  Separation &amp; Reference Injection · Review &amp; Quick Tune · Render QA · Vocal Repair · Multitrack Mixdown · PV Delivery · Format Conversion · MCP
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
    <img src="https://img.shields.io/badge/Bilibili-Demo%20Video-FB7299?logo=bilibili&logoColor=white" alt="Bilibili Demo Video">
  </a>
</p>

<p align="center">
  <strong>English</strong> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.ja.md">日本語</a>
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest"><strong>Download Latest</strong></a> ·
  <a href="https://www.bilibili.com/video/BV1nmS3zCE4t/"><strong>Demo Video</strong></a> ·
  <a href="docs/QuickStart.zh-CN.md">Quick Start (ZH)</a> ·
  <a href="docs/UserGuide.en.md">User Guide</a> ·
  <a href="llms.txt">For AI Agents (MCP)</a> ·
  <a href="docs/ROADMAP.md">Roadmap</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="https://vwa.transilent.dev/feedback">Feedback</a>
</p>

---

## Overview

VWA (Vocaloid Workflow Assistant) is a song-centric Windows desktop tool that groups common pre- and post-production steps for singing-voice covers and vocal projects into one workspace. Exports and edits write new files by default without overwriting your source audio or projects.

<p align="center">
  <img src="docs/images/manual/preparation.png" width="880" alt="VWA Preparation workspace">
</p>

<p align="center">
  🎬 <strong>Walkthrough Demo</strong>: <a href="https://www.bilibili.com/video/BV1nmS3zCE4t/">VWA Real-Machine Demo — Auto-Transcription with Expression Curves, Vocal Repair &amp; PV Workbench (Bilibili · BV1nmS3zCE4t)</a>
</p>

> VWA does not bundle commercial voicebanks or synthesis engines. Final vocal rendering still runs in your chosen editor (Synthesizer V, VOCALOID, OpenUtau, TuneLab, ACE Studio, etc.).

---

## Features

- **Preparation (Separation, Transcription & Reference Injection)**
  - Dual top-level modes: **Auto-Transcribe from Audio** (local audio/video or Bilibili URLs, batch queue, arbitrary N-stem dry vocal import) and **Inject Reference Vocal into Existing Score** (keeps existing notes & lyrics 100% untouched while aligning and injecting sparse white-box vocal curves with a capability negotiation receipt).
  - Lead / backing vocal / instrumental separation (single- or dual-vocal modes) with immutable stage checkpoints, **4 selectable harmony-repair policies** (raw / light / strong / keep-unison — zero model rerun when switching), a **15-second loudness-matched A/B excerpt audition**, plus optional analysis-only dereverb that leaves exported stems untouched.
  - Automatic tempo estimation, note transcription, reference pitch extraction, independent MIDI shared-note suppression, format-aware expression toggles, punctuation-preserving lyrics input, and **Mandarin / Cantonese / Japanese / English** lyric recognition or reference alignment.
  - Open the output folder directly or send exported projects straight to **TuneLab** or **ACE Studio**.
- **Review & Quick Tune (3-Tab Workbench: Review & Lyrics · Style & Export · Render QA)**
  - **Review & Lyrics**: 3-tier authoritative phrase segmentation (NetEase YRC/LRC → punctuated text → breath/rest fallback), automatic Pinyin spacing & **Attach Hanzi Reference** (dual-line display without mutating score Pinyin notes), banded-DP Hanzi↔Pinyin lyric comparison & in-place fill (up to 4,096 notes), soft-piano fallback audition (never pitch-shifted vocals), lossless `ScoreEditEngine` review fixes, and **`commonnote` open clipboard JSON** copy/paste.
  - **Style & Export**: **Sparse human-editable native control points** by default (median 3–6 pts/note), read-only auto-zoom white-box curve preview (manual drawing collapsed by default), multi-phrase checkboxes for **batch multi-style arrangement** and inline **batch style card distillation**.
  - **Render QA**: compare an external editor's rendered vocal WAV against the original reference vocal with automatic offset/loudness alignment, octave/transpose detection, loudness-matched A/B audition, and natural host-aware suggestions naming exact target channels (`pitchDelta` / `pitd` / `PIT` / `pitchBend`).
- **Vocal Repair (Chorus Workbench)**
  - Continuous-pitch piano roll for adjusting pitch, timing, and gain of recorded vocal stems, plus region cleanup, take comping, and A/B auditioning.
  - Optional **Show Vocal Repair workspace** toggle under Settings so virtual-singer-only users can hide the Chorus entry anytime.
- **Multitrack Mixdown**
  - Built-in 16-track realtime mixer (native audio core, no external VST setup required) with volume, pan, 4-band EQ, de-esser, compressor, reverb, loudness-matched A/B comparison, and live spectrum.
  - Automatic vocal/instrumental alignment (±30 s) with waveform drag and fine offset control.
  - **REAPER `.rpp` multitrack export** preserving original WAV relative paths, volume, pan, and time offsets for seamless DAW handoff.
- **PV & Video Delivery**
  - **Kinetic-text PV (offline JIZURA)**: managed via Models & Components (~3 MB offline bundle); extracts timed lyrics from supported project formats and `.lrc`/`.srt`/`.vtt`/`.csv` and preloads audio and cover art.
  - **Still-image PV**: 16:9 or 9:16 layouts with blurred background, audio waveform, and `.ass` subtitles, using hardware video encoding when available with software fallback.
  - **Standard audio/video muxing**: replace video audio tracks with offset adjustment and export MP4/MKV/MOV.
- **Project Format Conversion**
  - Read and convert across **16+ formats**: `SVP` (SV1/SV2), `USTX`, `VPR`, `VPRX`, `VSQX`, `ACEP` (including pitch bridge), `UFData`, `TLPX` / `TLP` (TuneLab), `UST`, `SVIP`, `CCS`, `DS`, `DSPX`, `MusicXML`, `MIDI`, plus `LRC` / `SRT` lyrics.
  - Includes compatibility cleanup for VOCALOID4 `.vsqx` and `.vpr`/`.vprx` exports.
- **UI, Hardware & Component Management**
  - Dark-first **Prism Frost Liquid Glass** Qt 6 desktop UI with unified page scaffolds, a morphing glass activity/action dock, centralized modal orchestration, Chinese/English/Japanese localization, `Ctrl+K` command palette, `F1` / `Ctrl+/` shortcut sheet, and a sidebar user guide button.
  - Automatic hardware detection (NVIDIA CUDA / DirectML, AMD/Intel DirectML / WebGPU, or CPU), with one-click CPU retry that preserves completed separation stems.
  - Built-in component and model manager grouped by capability and language (including offline JIZURA), with mirror selection, resumable downloads, integrity checks, and RSA-SHA256 signed WAL transactional updates with automatic rollback.

---

## Download & Upgrade

Visit the [**VWA Release Page**](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest):

- **Recommended: `VWA-Setup-<version>-x64.exe`**
  - Installs **Split Layout v2** (cleanly separating `app/`, `data/`, and `components-data/`) using a WAL transactional engine: installs the lightweight **Pure Core** base (~689 MB unpacked — full workbench, 16+ format conversion, tuning, vocal repair, mixdown & PV ready out of the box), then lets you select optional model packs (**AI Base Pack**, **Japanese Lyrics**, **Chinese Lyrics**) in Step 3.
  - Supports automatic mirror acceleration, chunked resume, RSA-SHA256 manifest signature verification, and atomic rollback; future updates reuse your downloaded models untouched.
- **Standalone Core Archive (`VWA-Core-<version>-x64.zip`)**
  - Clean Pure Core archive for manual or offline staging; extract, launch `VWA.exe`, and install AI model packs on demand under **Models & Components**.
- **Upgrading from `v4.3.0+`**: open **Settings → Updates & About → Check for updates** for RSA-SHA256 signed file-level delta updates (`VWA-Delta` / `VWA-Program-Update`) applied atomically by the detached updater engine. Small features and bug fixes ship directly to `stable`; larger features or architectural changes use the `beta` channel first.
- **Upgrading from `v4.0–v4.2.4` or `v3.x`**: close VWA, launch **`VWA-Setup-<version>-x64.exe`**, and point it to the **existing VWA root folder** (containing `VWA.exe` / `BVWA.exe` or `version.json` at top level). Projects (`jobs/`), settings, presets, feedback tickets, sign-in sessions, and downloaded models are migrated non-destructively into Split Layout v2 while any unrecognized files are safely preserved under `data/migrated-unclassified/`.

> Windows 10 / 11 x64 only. Do not manually unpack `VWA-Program-Update.zip`, `VWA-Delta-*.zip`, or GitHub's auto-generated Source code archives as full installs.

---

## For AI Agents & MCP Integration

VWA ships both a cross-platform pure-Python package **`vwa-mcp`** on [PyPI](https://pypi.org/project/vwa-mcp/) and the Official MCP Registry (`io.github.Transilent/vwa-mcp`, latest `4.3.3` — run directly via `uvx vwa-mcp` for phrase inspection, Hanzi attachment, Mandarin/Cantonese tone-melody QA, auto-harmony, multi-style sparse compilation, score auditing, host readiness packaging, and 16+ format conversion) and a full Windows desktop runtime (`src/vwa/mcp/server.py`, 10 stable tools, 25+ `song_ops` actions covering reference injection, batch style distillation, render-diff QA, host finalization, separation/transcription, `chorus_ops`, mixdown export, checkpoints, and undo).

- **Machine-readable index**: [llms.txt](llms.txt)
- **Installable Agent Skill**: [skills/vwa-tuning/SKILL.md](skills/vwa-tuning/SKILL.md)
- **Local MCP guide & schema**: [docs/AgentMCP.zh-CN.md](docs/AgentMCP.zh-CN.md) · [packaging/agent-mcp.example.json](packaging/agent-mcp.example.json)

Quickly verify and generate client config from your VWA install folder (PowerShell):

```powershell
# Verify bundled Python & MCP handshake (read-only)
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Setup-AgentMCP.ps1 -AutoDetect -Check

# Print config or CLI registration command (generic | claude-code | codex | claude-desktop | cursor | antigravity)
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Setup-AgentMCP.ps1 -AutoDetect -Client codex -ExchangeRoot .\exchange
```

---

## Docs & Contributing

- **Documentation**: [Documentation Hub](docs/README.md) · [User Guide](docs/UserGuide.en.md) · [Roadmap](docs/ROADMAP.md) · [Portable Guide](docs/Portable.en.md) · [Architecture](docs/Architecture.en.md) · [Changelog](CHANGELOG.md)
- **Contributing**: See [CONTRIBUTING.md](CONTRIBUTING.md) and [Developer Guide (ZH)](docs/DeveloperGuide.zh-CN.md) for local setup, CI guardrails, and high-impact next tracks (**v4.2 real-host round-trip & Render QA feedback**, **16+ format fidelity**, **AMD/Intel WebGPU & ONNX model qualification**, **Mandarin/Cantonese phoneme gold benchmarks**, and **v4.3 white-box vocal research**).

## License & Credits

Special thanks to community contributors including [@reqiqiu111](https://github.com/reqiqiu111) (ACE Studio pitch bridge & ACEP2 anchors [#42](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/42)), [@AU-ki](https://github.com/AU-ki) (BS-RoFormer ONNX export & cross-vendor WebGPU verification), [@YaoGuangTX](https://github.com/YaoGuangTX) (**@耀光听雪**, updater state consistency fix, Windows taskbar attention policy [#44](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/44), and async navigation & UI stabilization [#43](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/43)), and **@茉茶旷世奇才** (GAME decoding threshold & RMVPE refinement insights, N-stem vocal role classification, and banded-DP lyric comparison / in-place replacement design).

VWA's own source code is released under the [MIT License](LICENSE). Third-party components, runtimes, and model weights remain under their respective licenses — see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [docs/ThirdPartyRuntime.md](docs/ThirdPartyRuntime.md).
