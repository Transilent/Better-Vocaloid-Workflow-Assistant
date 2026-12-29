# VWA Documentation Index

Welcome to the canonical documentation hub for **Vocaloid Workflow Assistant (VWA 4.x · v4.3 Split Layout & Liquid Glass baseline)**.

---

## 1. Users & Getting Started
- [Feedback V2 and privacy](feedback-system-spec.md) · [Bug postmortems and regression coverage](bug-postmortems.md)
- [README (EN)](../README.md) · [简体中文说明](../README.zh-CN.md) · [日本語](../README.ja.md) · [Changelog](../CHANGELOG.md)
- [Quick Start (ZH)](QuickStart.zh-CN.md) · [User Guide (EN)](UserGuide.en.md) · [完整使用指南 (ZH)](UserGuide.zh-CN.md)
- [Portable Packages & Setup (EN)](Portable.en.md) · [便携版与安装说明 (ZH)](Portable.zh-CN.md)
- [Download Sources & Mirrors (EN)](DownloadSources.en.md) · [下载来源 (ZH)](DownloadSources.zh-CN.md)
- [Interface Languages (EN)](InterfaceLanguages.en.md) · [界面语言 (ZH)](InterfaceLanguages.zh-CN.md) · [Startup Experience (ZH)](StartupExperience.zh-CN.md)

## 2. Contributors & What to Build Next
- [Roadmap (`ROADMAP.md`)](ROADMAP.md) — Stage 1 (v4.1), Stage 2 (v4.2 White-Box Vocal Pivot), Stage 3 (v4.3 Prism Frost Liquid Glass UI, Split Layout v2, `VWA-Setup` v2 WAL & Protocol v2 signed delta updates), and **`vwa-mcp 4.3.3`** (PyPI / Official MCP Registry) shipped; next: v4.4 acoustic priors & benchmarks
- [Contributing & Next Tracks (EN)](../CONTRIBUTING.md) · [贡献规范与推荐方向 (ZH)](../CONTRIBUTING.zh-CN.md)
- [Developer Quickstart Guide (ZH)](DeveloperGuide.zh-CN.md)
- [Agent & Contributor Constitution (`AGENTS.md`)](../AGENTS.md) · [Claude Code Entry (`CLAUDE.md`)](../CLAUDE.md) · [Scout-Before-Build Skill](../.agents/skills/vwa-tech-scout/SKILL.md)
- [Verification & 4D Provenance (EN)](Verification.en.md) · [验证与限制 (ZH)](Verification.zh-CN.md)

## 3. Architecture, Invariants & ADRs (Start Here for Code Changes)
- [Canonical Domain Invariants (`invariants.json`)](invariants.json) — machine-verified in CI via `tools/verify_invariants.py`
- [Architecture Decision Records (`adr/`)](adr/README.md) — concise 1-page "why we built it this way" records (incl. [ADR-0006](adr/0006-production-hub-anti-nih-and-declarative-backends.md) & [ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md))
- [Architecture Overview (EN)](Architecture.en.md) · [架构说明 (ZH)](Architecture.zh-CN.md)
- [Frontend Architecture (EN)](Frontend.en.md) · [前端架构 (ZH)](Frontend.zh-CN.md)
- [Task Contracts (EN)](TaskContracts.en.md) · [任务契约 (ZH)](TaskContracts.zh-CN.md)
- [Local Agent / MCP Guide (ZH)](AgentMCP.zh-CN.md) · [LLM Orientation Map (`llms.txt`)](../llms.txt) · [User Agent Skill (`skills/vwa-tuning/SKILL.md`)](../skills/vwa-tuning/SKILL.md)

## 4. Studio Workspaces & Research Notes
- **Preparation, Separation & Transcription**: [Transcription Quality (EN)](TranscriptionQuality.en.md) · [(ZH)](TranscriptionQuality.zh-CN.md) · [Optional Workflows (EN)](OptionalWorkflows.en.md) · [(ZH)](OptionalWorkflows.zh-CN.md)
- **Virtual Singer Tuning & Styles**: [Tuning Workflow (EN)](TuningWorkflow.en.md) · [(ZH)](TuningWorkflow.zh-CN.md) · [Tuning Presets (ZH)](TuningPresets.zh-CN.md) · [Style Presets (EN)](StylePresets.en.md) · [(ZH)](StylePresets.zh-CN.md) · [Reference Dynamics (EN)](ReferenceDynamics.en.md) · [(ZH)](ReferenceDynamics.zh-CN.md) · [Preset Library (EN)](PresetLibrary.en.md) · [(ZH)](PresetLibrary.zh-CN.md)
- **Vocal Repair (Chorus)**: [Chorus Workspace (ZH)](ChorusWorkspace.zh-CN.md)
- **Mixdown & Audition**: [Mixdown Architecture (ZH)](MixdownArchitecture.zh-CN.md) · [Simple Mixing Component (EN)](SimpleMixingComponent.en.md) · [(ZH)](SimpleMixingComponent.zh-CN.md) · [Realtime Audition (ZH)](RealtimeAudition.zh-CN.md)
- **Research & Evaluation**: [Note Evaluation (EN)](research/NoteEvaluation.en.md) · [(ZH)](research/NoteEvaluation.zh-CN.md) · [Reference Learning (EN)](research/ReferenceLearning.en.md) · [(ZH)](research/ReferenceLearning.zh-CN.md) · [SV Expression Research (EN)](research/SVExpression.en.md) · [(ZH)](research/SVExpression.zh-CN.md)

## 5. Benchmarks, GPU Adaptation, Updates & Supply Chain
- **Capability Matrix & Cross-Vendor GPU**: [M5 TuneLab CLI Capability Matrix (ZH)](TuneLabCapabilityMatrix.zh-CN.md) · [AMD / Intel GPU Adaptation Guide (ZH)](AmdGpuAdaptation.zh-CN.md)
- **Updates, Signing & Notices**: [Update Protocol (EN)](UpdateProtocol.en.md) · [(ZH)](UpdateProtocol.zh-CN.md) · [Release Signing](RELEASE_SIGNING.md) · [Third-Party Runtime](ThirdPartyRuntime.md) · [Art Assets (EN)](ArtAssets.en.md) · [(ZH)](ArtAssets.zh-CN.md)
- **Historical Archive (`archive/`)**: [Bug Postmortems v4.0–v4.2 (`PM-001`–`PM-054`)](archive/postmortems-v4.0-v4.2.md) · [M4 Separation Qualification Report](archive/SeparationM4QualificationReport.zh-CN.md) · [M4A Candidate Scouting](archive/SeparationCandidateScouting.zh-CN.md) · [M6B Vocal Mimicry Report](archive/VocalMimicryM6BReport.zh-CN.md) · [M6C Alignment Gold Benchmark](archive/AlignmentM6CReport.zh-CN.md) · [v4.3 Liquid Glass Redesign Plan](archive/UiRedesignLiquidGlassPlan.zh-CN.md)
