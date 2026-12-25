# VWA 4.x User Guide

[English](UserGuide.en.md) | [简体中文](UserGuide.zh-CN.md) | [Roadmap](ROADMAP.md) | [README](../README.md)

This guide follows the actual pages, buttons, and options in VWA's desktop UI — no command line required. Every export and edit creates a new file by default without overwriting your original audio or projects.

> VWA does not bundle commercial voicebanks or synthesis engines. Final vocal rendering still runs in Synthesizer V, VOCALOID, OpenUtau, TuneLab, ACE Studio, or your preferred editor.

---

## 1. Getting Around the Window

- **Left Sidebar**
  - **Song switcher**: switch between songs or start a new song.
  - **Pre-production & Vocals**: **Prepare**, **Vocal Synth Tuning**, **Vocal Repair** (optional — can be hidden in Settings if you only use virtual singers).
  - **Post-production & Delivery**: **Mixdown**, **Delivery**.
  - **Tools & System**: **Format Converter**, **History**, **Settings**.
  - **Bottom status bar**: current hardware accelerator (`CUDA` / `DirectML` / `WebGPU` / `CPU`), built-in **User Guide (`?`)**, light/dark toggle, and sidebar collapse.
- **Top Pipeline Bar**: jump directly across **Prepare → Tune → Repair → Mix → Deliver**.
- **Top-Right Utilities**: **Command Palette (`Ctrl+K`)**, always-accessible **Local Diagnostics** (export redacted `.zip` bundle or copy AI troubleshooting prompt), **Models & Components**, **Save & Exit**, **Focus Canvas (`F11`)**, and the **Outputs Drawer**.
- **Smart Drag & Drop**: drop audio, video, lyrics, or vocal synth project files anywhere onto the window to route straight to the matching page.

---

## 2. Prepare (Separation, Transcription & Lyrics)

- **Add a Song**: drop local audio/video files (batch queue supported), paste a Bilibili BV ID/URL (with optional cookie import), or import pre-separated WAV stems.
- **Target & Outputs**:
  - Choose **Separate + Transcribe** or **Separate Stems Only**.
  - Pick one or more project formats (`SVP` SV1/SV2, `USTX`, `VPR`, `VPRX`, `VSQX`, `ACEP`, `UFData`, `TLPX`, `MIDI`, `UST`, `SVIP`, `CCS`, `DS`, `DSPX`, `MusicXML`) plus optional `LRC`/`SRT` subtitles.
  - Choose **Notes Only**, **Notes + Reference Pitch**, or **Notes + Pitch & Expression Parameters** (loudness, breathiness, tension, voicing, falsetto — dynamically filtered by your chosen formats).
  - **Lyrics**: enable Mandarin (characters or Pinyin), Cantonese, Japanese, or English; search NetEase or drop a local `.lrc`/`.txt` reference for higher accuracy, or leave blank for automatic recognition.
- **Vocal Split, Repair Policies & 15s Audition**:
  - Choose **Lead + Backing (Dual)** or **Combined Vocals (Single)**.
  - Switch between **4 non-destructive harmony-repair policies** (**Raw Separation / Light Leakage Repair / Strong Leakage Repair / Keep Unison**) with **zero model rerun** thanks to immutable stage checkpoints, and compare lead/backing/raw stems at matched loudness via the **15-second Excerpt Audition**.
  - Toggle **MIDI Shared-Note Suppression** independently of audio leakage repair.
- **Advanced Options**: analysis-only de-reverb (improves transcription without altering exported dry stems), micro-pitch centering, experimental phoneme timing / SV2 mouth openness / auto breath (`br`), and manual BPM.
- **After Export**: click **Open Folder**, **Send to TuneLab**, or **Send to ACE Studio**. The flagged-note review list is optional.

---

## 3. Review & Quick Tune (3-Tab Workbench)

- Open task outputs or local projects (`SVP` SV1/SV2, `USTX`, `VPR`, `VPRX`, `VSQX`, `ACEP`, `UFData`) in the unified 3-tab workbench (**Review & Lyrics | Style & Export | Render QA**), or use Preparation's dual-mode tab (**Inject Reference Vocal into Existing Score**) to inject sparse white-box parameters while keeping 100% of existing notes and lyrics untouched.
- **Tab 1 — Review & Lyrics**:
  - Authoritative phrase directory (YRC/LRC → punctuation → breath valleys) with automatic spaced Pinyin formatting and **Attach Hanzi Reference** (dual Hanzi/Pinyin display without altering note Pinyin), plus batch lyric fill and banded-DP comparison/CSV export.
  - Lossless `ScoreEditEngine` review fixes, **Undo / Redo**, **`commonnote` copy/paste**, and soft-piano fallback audition when no reference vocal is attached.
- **Tab 2 — Style & Export**:
  - Live read-only sparse curve preview (`Pitch / Dynamics / Tension / Breathiness`, optional hand-draw), multi-phrase checkbox selection for batch multi-style arrangement, inline **White-Box Style Distillation Card**, and host capability negotiation preview.
- **Tab 3 — Render QA**:
  - Import rendered vocal WAV from your external editor to compare against the reference vocal with automatic global offset calibration, loudness-matched A/B auditioning, and host-channel-specific phrase/note suggestions.

---

## 4. Vocal Repair (Chorus Workbench)

- Continuous-pitch piano roll (powered by Signalsmith Stretch) for polishing recorded human vocals: pitch, timing, syllable loudness, take comping, and region cleanup (de-clip / de-pop / de-click) with A/B auditioning.
- Only working with virtual singers? Hide this workspace anytime under **Settings → General & Appearance → Show "Vocal Repair" workspace** (your existing projects stay intact).

---

## 5. Mixdown & REAPER Handoff

- Built-in 16-track realtime mixer powered by VWA's MIT native audio core (`vwa_mixdown_core.dll`, no external VST setup required): volume, pan, 4-band EQ with vocal starting points, de-esser (with delta listen), compressor, reverb, live spectrum, and loudness-matched A/B comparison (LUFS / dBTP).
- **Waveform Alignment**: click **Auto Align** (±30 s range) and fine-tune by dragging the waveform or offset slider.
- **Exports**: click **Export Mixdown WAV** or **Export REAPER (.rpp)** (creates a standard REAPER v7 project linking original dry WAV stems via relative paths with volume, pan, and offsets preserved — built-in FX are not baked).

---

## 6. Delivery (Video, PV & Publishing Bundles)

- **Replace Video Audio**: mux your finished mixdown with an existing `MP4`/`MKV`/`MOV`, auto-compute A/V offset, preview a 5-second alignment clip, and export.
- **Kinetic-Text PV (Offline JIZURA)**: installs a ~3 MB MIT offline component (also managed under Models & Components), automatically extracts timed lyrics from supported project formats or `.lrc`/`.srt`/`.vtt`/`.csv`, and preloads audio and cover art.
- **Still-Image PV**: 16:9 or 9:16 layouts with blurred background, audio waveform, slow zoom, and `.ass` subtitles (hardware encoding with automatic software fallback).
- **Publishing Package**: load reference credits from a BV ID, pick Bilibili / Xiaohongshu / General templates, copy formatted text, or assemble a local delivery folder.

---

## 7. Format Converter

- Convert across **16+ formats** (`SVP`, `USTX`, `VPR`, `VPRX`, `VSQX`, `UFData`, `MIDI`, `ACEP`, `UST`, `SVIP`, `CCS`, `DS`, `DSPX`, `TLPX`, `TLP`, `MusicXML`, `LRC`, `SRT`) without touching source files.
- Choose tracks (**Lead Only** / **Select All**), keep pitch curves, adapt lyrics for the target format, split per track, and export companion `LRC`/`SRT` lyrics.

---

## 8. History, Settings, Updates & Models

- **History**: sort by recency/size/title, register existing folders, attach external deliverables, clear intermediate caches without losing outputs, or delete entire song folders with confirmation.
- **Settings**:
  - **General & Appearance**: language (`zh-CN` / `en` / `ja`), light/dark theme, window material, shortcuts, preset library, UI scale, **Show "Vocal Repair" workspace**, and reduce motion.
  - **Hardware & Engine**: audio output device, GPU acceleration (`Auto` covers NVIDIA CUDA/DirectML, AMD/Intel DirectML/WebGPU, and CPU), CPU threads, and Qt graphics backend.
  - **Downloads & Storage**: proxy mode, preferred mirror, parallel downloads, default jobs directory, cache cleanup, and legacy data migration.
  - **Updates & About**: check for updates, silent background downloads for small hotfixes, `stable` / `beta` channel switch. In-app updates run an automatic **post-install health check** and automatically roll back to the previous version if verification fails.
- **Models & Components**: install, verify SHA-256 integrity, switch mirrors, or uninstall capability packs (Separation, Lyrics & Languages, Transcription/Alignment, and Delivery & PV including JIZURA).

---

## 9. Troubleshooting & Support

- **GPU error mid-job**: click **Retry with CPU** on the error banner — already-completed separation stems are reused automatically.
- **Download or verification failure**: open **Models & Components**, select the item, and click **Switch Mirror & Retry** or **Verify Integrity**.
- **Reporting issues**: click the always-available **Local Diagnostics** button (top-right waveform icon) to export a redacted diagnostic `.zip` bundle or copy a read-only AI troubleshooting prompt, then attach it on [GitHub Issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose) (or QQ Group `490619616`).
