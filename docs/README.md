# VWA Documentation Index

Welcome to the canonical documentation hub for **Vocaloid Workflow Assistant (VWA 4.0)**. All existing document paths remain stable to preserve external links.

---

## 1. Quick Start & Contributors
- [Agent & Contributor Constitution (`AGENTS.md`)](../AGENTS.md) · [Claude Code Entry (`CLAUDE.md`)](../CLAUDE.md) · [Scout-Before-Build Skill](../.agents/skills/vwa-tech-scout/SKILL.md)
- [Roadmap (`ROADMAP.md`)](ROADMAP.md) · [Quick Start (ZH)](QuickStart.zh-CN.md)
- [Developer Guide (ZH)](DeveloperGuide.zh-CN.md) · [Contributing (EN)](../CONTRIBUTING.md) · [贡献规范 (ZH)](../CONTRIBUTING.zh-CN.md)
- [User Guide (EN)](UserGuide.en.md) · [用户指南 (ZH)](UserGuide.zh-CN.md)
- [Portable Packages (EN)](Portable.en.md) · [便携版说明 (ZH)](Portable.zh-CN.md)
- [Verification & 4D Provenance (EN)](Verification.en.md) · [验证与限制 (ZH)](Verification.zh-CN.md)

## 2. Architecture, Invariants & ADRs (Start Here for Code Changes)
- [Canonical Domain Invariants (`invariants.json`)](invariants.json) — machine-verified in CI via `tools/verify_invariants.py`
- [Architecture Decision Records (`adr/`)](adr/README.md) — concise 1-page "why we built it this way" records (incl. [ADR-0006](adr/0006-production-hub-anti-nih-and-declarative-backends.md))
- [Architecture Overview (EN)](Architecture.en.md) · [架构说明 (ZH)](Architecture.zh-CN.md)
- [Frontend Architecture (EN)](Frontend.en.md) · [前端架构 (ZH)](Frontend.zh-CN.md)
- [Task Contracts (EN)](TaskContracts.en.md) · [任务契约 (ZH)](TaskContracts.zh-CN.md)
- [Startup Experience (ZH)](StartupExperience.zh-CN.md) · [Agent MCP (ZH)](AgentMCP.zh-CN.md)
- [Project Memory System (ZH)](ProjectMemory.zh-CN.md)

## 3. Core Studio Workspaces & DSP Specs
- **Preparation & Transcription**: [Transcription Quality (EN)](TranscriptionQuality.en.md) · [(ZH)](TranscriptionQuality.zh-CN.md) · [English Singing Word Retention (ZH)](English-Singing-Word-Retention.zh-CN.md) · [Optional Workflows (EN)](OptionalWorkflows.en.md) · [(ZH)](OptionalWorkflows.zh-CN.md)
- **Virtual Singer Tuning & Styles**: [Tuning Workflow (EN)](TuningWorkflow.en.md) · [(ZH)](TuningWorkflow.zh-CN.md) · [Style Presets (EN)](StylePresets.en.md) · [(ZH)](StylePresets.zh-CN.md) · [Tuning Presets (ZH)](TuningPresets.zh-CN.md) · [Reference Dynamics (EN)](ReferenceDynamics.en.md) · [(ZH)](ReferenceDynamics.zh-CN.md) · [Preset Library (EN)](PresetLibrary.en.md) · [(ZH)](PresetLibrary.zh-CN.md)
- **Vocal Repair (Chorus)**: [Chorus Workspace (ZH)](ChorusWorkspace.zh-CN.md)
- **Mixdown & Audition**: [Mixdown Architecture (ZH)](MixdownArchitecture.zh-CN.md) · [Simple Mixing Component (EN)](SimpleMixingComponent.en.md) · [(ZH)](SimpleMixingComponent.zh-CN.md) · [Realtime Audition (ZH)](RealtimeAudition.zh-CN.md)
- **Format Fidelity**: [Post-Beta2 Format Rounds (ZH)](Post-Beta2-Format-Rounds.zh-CN.md)

## 4. Platform, GPU, Packaging & Distribution
- [AMD GPU Adaptation (ZH)](AmdGpuAdaptation.zh-CN.md)
- [Update Delivery V4 (ZH)](Update-Delivery-V4.zh-CN.md) · [Update Protocol (EN)](UpdateProtocol.en.md) · [(ZH)](UpdateProtocol.zh-CN.md)
- [Download Sources (EN)](DownloadSources.en.md) · [(ZH)](DownloadSources.zh-CN.md) · [ModelScope Mirror Evaluation (ZH)](ModelScope-Mirror-Evaluation.zh-CN.md)
- [Release Signing](RELEASE_SIGNING.md) · [Third-Party Runtime](ThirdPartyRuntime.md)
- [Interface Languages (EN)](InterfaceLanguages.en.md) · [(ZH)](InterfaceLanguages.zh-CN.md) · [Art Assets (EN)](ArtAssets.en.md) · [(ZH)](ArtAssets.zh-CN.md)
- **Historical Context Modules**: [Context Adapter (EN)](ContextAdapter.en.md) · [(ZH)](ContextAdapter.zh-CN.md) · [Context Expression (EN)](ContextExpression.en.md) · [(ZH)](ContextExpression.zh-CN.md)
