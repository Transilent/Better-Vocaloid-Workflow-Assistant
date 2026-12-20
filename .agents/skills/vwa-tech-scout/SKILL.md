---
name: vwa-tech-scout
description: Mandatory 15-minute upstream scouting & build-vs-buy gate before adding a new feature, algorithm, separation/transcription model, format parser, or editor bridge in VWA. Prevents reinventing mature community wheels.
---

# VWA Scout-Before-Build（防反复造轮子门禁）

在 VWA 中**新增功能、替换核心算法/模型、新增工程格式、接入新调音软件或重构底层管线**之前，必须先完成本清单，再写第一行实现代码。

## 1. 15 分钟上游摸底（至少覆盖以下渠道）

- **GitHub / HuggingFace**：检索近 24 个月内活跃的相关开源项目、模型权重与推理库（如 `pymss`、`LibreSVIP`、`OpenVPI`、`TuneLab`、`SynthV` / `OpenUtau` / `REAPER` MCP 与脚本生态、`JIZURA` 等）。
- **社区实测与榜单**：音频分离参考 MVSEP Leaderboard 与社区主流工作流；歌声合成/扒谱参考 OpenVPI / OpenUtau / SynthV 论坛与中文术力口社区反馈。
- **许可与运行边界核查**：
  - 允许：MIT / Apache-2.0 / BSD / ISC / 可独立进程隔离的宽松许可；
  - 禁止：会传染主仓 MIT 代码的 GPL/AGPL Python 进程内库（例如已退役的 `pedalboard`）；禁止打包分发商业软件、商业声库或版权音频。

## 2. 四选一决策表（动工前必须在设计说明或 PR 描述中写明）

| 策略 | 适用条件 | 硬约束 |
| :--- | :--- | :--- |
| **A. 直接集成（Adopt）** | 开源协议兼容、维护活跃、API/CLI 稳定 | 优先作为外部 CLI / 独立 Worker / 声明式依赖引入，并在 `THIRD_PARTY_NOTICES.*.md` 登记署名。 |
| **B. 薄适配接入（Wrap）** | 上游优秀但环境或协议需隔离 | 适配层严控薄胶水（原则上 ≤ 300 行），只做路径/沙箱/契约翻译，绝不把上游核心逻辑抄进来长期魔改。 |
| **C. 仅借鉴算法（Port Algorithm）** | 上游强绑定其他宿主（如 REAPER Lua、SynthV Lua）或语言，但算法极精妙 | 仅移植最小核心数学/协议思路，代码头注明出处与原许可。 |
| **D. 确属空白才自研（Build）** | 明确证明社区无成熟方案，或属于 VWA 核心护城河（全歌曲资产中枢、双向活体桥接、Song-Level MCP、创作者体验层） | 必须写明为什么排除 A/B/C，并定义后续可替换边界。 |

## 3. VWA 重点防造轮子红线

1. **音频分离**：禁止再为单个新权重手写一套独立 Python 推理器与安装状态机；统一向「声明式模型清单 + 统一 ONNX / `pymss` 执行层」收敛。
2. **工程格式互转**：新格式或兼容性修复优先复用 `LibreSVIP` / 上游标准（或向上游提 PR），不在 `src/vwa/formats/` 无节制叠加千行级自研解析器。
3. **调音软件与 DAW 桥接**：优先复用开放或官方控制面（`commonnote` 剪贴板、`TuneLab.Cli` / `tunelab mcp`、`acestudio-cli`、`synthv-agent-bridge` 模式、标准 `.rpp`），避免脆弱的屏幕点按与私有二进制硬写。
4. **不要为省 100 MB 体积自造低质替代品**：核心安装包保持轻量，高质量模型与专业运行库走按需分层组件与共享运行库，用真实试听对照让用户选择，不靠缩水蒸馏模型替代 SOTA 主线。
5. **每次大特性预留「删旧轮子」预算**：上线新统一底座时，同步列出退役的旧脚本/冗余分支，防止代码库只增不减。
