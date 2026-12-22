# VWA 路线图（Roadmap）

> 最后更新：2026-12-22（已完成阶段一 v4.1 收口及阶段二 v4.2 Checkpoint 2：无损稀疏编辑内核 Stage 1–3A、桌面体验升级 Stage 3B、Agent 发现层 Wave A 与同链路格式/门禁根治 Wave H）。本页记录 VWA 的产品定位、演进主线与取舍边界，不承诺固定发布日期。
>
> **产品定位**：VWA 定位为以 **「跨引擎白盒模仿原声（次世代开源 VocaListener）」** 为核心尖刀的术力口与翻唱 **「全歌曲制片中枢（Song Production Hub）与开放桥接底座」**——无论是扒原曲还是参考导唱，都将原声的音高、咬字时长、气口、强弱与唱腔起伏，按目标编辑器真实能力转译为可手修工程曲线；并贯通音频拆轨、外部调音软件联动、混音/PV 交付，以及让 AI 代理操作**显式、可编辑、可度量、可复现**的结构化参数与渲染管线。
>
> **工程原则**：拒绝重复造轮子（见 [ADR-0006](adr/0006-production-hub-anti-nih-and-declarative-backends.md) 与 `vwa-tech-scout` 门禁）；生产分离严守**隔离 ONNX Runtime Worker**，所有新模型推荐必须经精准权重契约、真实设备验证与响度匹配盲听过关后才扶正。
>
> **发版通道原则**：小的新功能与 Bug 修复直接发 **`stable`**；只有**大型新特性、架构调整、运行库变动或高风险重构**才会先启用 **`beta`** 通道试跑。

---

## M0 / 近期收口（v4.0.x 稳定线）

- **易用性与术语收口**：完成准备页多格式动态参数筛选与勾选、调音灌词切分模式收敛、混音参数折叠与去重、工程互转按软件分组，以及三语词库同步。
- **工程治理与基线对齐**：确立立项前 `Scout-Before-Build` 上游摸底门禁（`AGENTS.md` + `.agents/skills/vwa-tech-scout`）、对齐已弃用 PyTorch 与隔离 WebGPU 不变量、补全设备回退诊断字段，并建立 30+ 片段固定分离质量评测样本集。

---

## 阶段一（v4.1 · 分离可靠性翻身、证据驱动换装与 P0 桥接 — 已完成收口）

> 目标：先让和声分离结果**可复现、可撤销、可对比试听**，在统一声明式 ONNX 架构上用实测数据决定高质推荐模型，并以低风险交付高价值跨软件互通。

- **M1：分离检查点可靠性与后处理解耦（已完成）**
  - 建立不可变阶段缓存目录（`job/separation/{pass1,pass2,partition}/<sig>/`），彻底消除 pass2 / 后处理原地覆盖前序检查点的问题，并将完整权重 SHA-256 与适配器版本纳入缓存签名；
  - 解除 `vocal_partition.repair()` 强制默认绑定，提供 **原始分离 / 轻度串音修复 / 强化串音修复 / 保留齐唱** 策略，且始终保留非有限值与互补性数值校验；
  - 将**音频串音修复**与**MIDI 共享音符抑制**拆分为两个独立控制项，切换后处理 0 模型重算；并同步修通 `detect_breaths` 漏传 RMVPE 与立体声功率聚合问题。
- **M2：15 秒困难片段对比试听与基线消融（已完成）**
  - 上线带上下文扩展与响度匹配的 **15 秒片段对比试听**（支持主唱 / 和声 / 总人声 / 原始输出自由切换），并建立现有分离后端 × 后处理策略的消融评测工具链。
- **M3–M4：声明式模型注册表、隔离 ONNX 执行与高质候选评估（已完成，待真人盲听定档）**
  - 将分离后端拆分为职责单一的 `separation_{registry,plan,onnx,spectrogram,artifacts}` 模块（有界滚动 OLA 控内存、按谱布局显式注册适配器与许可证门禁，不引入 PyTorch/`pymss` 进生产主线）；
  - 已完成 RTX 5070 + AMD 610M WebGPU / CPU 跨厂商实测与 148 格消融报告（见 [SeparationM4QualificationReport.zh-CN.md](SeparationM4QualificationReport.zh-CN.md)）：`ep317.onnx` 速度过慢、`karaoke_fp16`/`polar_webgpu_fp16` 在强制 WebGPU 下产生非有限值均已淘汰，现役 `duality_karaoke` 综合胜出并补齐单块非有限值 CPU 回退。
- **M5：高性价比跨软件互通与 Chorus 同仓隔离（已完成）**
  - 支持 **`commonnote` 开放剪贴板 JSON 协议**（支持一步撤销/重做，并明确提示目标宿主需原生支持或配套脚本）；
  - 混音页支持导出基础 **REAPER `.rpp` 工程**（区分 Item 位置、源偏移与烘焙偏移，优先相对路径）；
  - 完成本机 **`TuneLab.Cli.exe` 2.1.0** 真实能力矩阵探测（见 [TuneLabCapabilityMatrix.zh-CN.md](TuneLabCapabilityMatrix.zh-CN.md)）：无头读工程状态 **Go**，干净沙箱无人值守渲染输出纯静音 WAV 判定 **No-Go**；
  - **人声修音（Chorus）同仓解耦**：迁出通用 `model_batch` 与参考谱后缀契约 `score_contract`（由架构守卫锁死核心域零反向导入），增加设置页 `show_chorus_workspace` 可选隐藏开关，**暂缓独立姐妹发行版**。
- **更新器可靠性收口（已完成）**：安装更新（程序更新与运行库增量补丁）后执行基础健康检查（必选文件、哈希、版本标识与核心脚本语法）并在失败时自动回滚与写入结构化回执；底层机器错误码（`updater_errors.py`）与三语界面文案彻底解耦。

---

## 阶段二（v4.2 · 白盒表达可靠性、Song-Level MCP 2.0 与宿主闭环）

> 目标：先修通已有白盒表现力的数据流断层，通过 Qt-free 共享命令层安全升级 MCP 与实时桌面联动，再以务实半自动闭环打通外部专业编辑器。

- **M6：白盒模仿原声数据流修复与能力协商（M6A / M6B / M6C 基线已落地）**
  - **M6A（已完成）**：建立引擎无关的表达提案层（`src/vwa/tuning/expression_proposal.py`）与宿主/声库能力协商层（`src/vwa/formats/host_capabilities.py`），动态探查 SVP `vocalModeParams` / USTX `expressions` & voice color / VPR 标准与 AI 轨（严禁硬编码全局 SynthV 声库模式名）；在 SVP 与非 SVP 参考表达及 `exports/report.json` 输出统一三态（`direct` / `approximated` / `unsupported`）协商回执，并为响度补偿补齐声库标定互斥开关；
  - **M6B（已完成）**：建立多语种白盒表达四轴消融工具链（`src/vwa/tuning/mimicry_ablation.py` + `tools/benchmark_vocal_mimicry.py`），完成 12 轨日/英/中/粤真实干声与分离主唱实测（见 [VocalMimicryM6BReport.zh-CN.md](VocalMimicryM6BReport.zh-CN.md)），落地气口 RMVPE 边缘容错与宽窗口峰突度、音素时长曲内中位锚定去饱和、假声 120ms 最小持续门控三项证据驱动改进；
  - **M6C（基线已完成）**：完成日英六段 [GTSinger 金标评测](AlignmentM6CReport.zh-CN.md)，实测 TiFA 1.0、GAME 1.0.3 与 HubertFA ONNX，保留默认链路。待补中粤人工音素和 SOFA 外部对照，ROSVOT 暂缓。
- **M7：无损稀疏编辑内核、桌面体验升级与 Song-Level MCP 2.0（Checkpoint 2 已落地）**
  - **Wave 1 已完成**：[离线 MCP 2.0](AgentMCP.zh-CN.md) 保持十个工具入口，共享 Qt-free 歌曲命令、版本检查、幂等日志、检查点与撤销；支持按轨道和时间窗分页、调音回执、混音渲染对比与视频抽帧拼图。
  - **Stage 1–3A 无损稀疏编辑内核已完成**：建立 Qt-free `EditIR` / `NativeBinding` 与目标宿主插值回评引擎；默认导出由 5 ms 密点切换为可手修稀疏控制点（`expression_density='editable'`，中位数 2–6 点/音符）；修复 SV2 `pitchControls` `type:"curve"` 拍平缺陷；补齐 `command_id` 摘要校验与版本化资产 Undo；以 `EditPolicy` + 12 条硬边界取代旧版一刀切保护锁，开放 ±1200c、跨音符画线、短音符、延音/换气与共享组 `detach`，建立完整 `NoteFieldSpec` 属性注册表。
  - **Stage 3B（原 Wave 2 + 钢琴卷帘/Inspector 升级）已完成**：上线 M6A 参数协商回执卡片（直接写入 / 近似映射 / 不支持）、歌曲工作区 `next_steps` 引导与顶部可撤销轻提示、设置页「本地 AI 助手（MCP）」一键配置面板与 10 工具自检，以及接入 `ScoreEditEngine` 的稀疏钢琴卷帘与三态能力 Inspector。
  - **Agent 发现层 Wave A 与同链路治理 Wave H 已完成**：新增根目录 `llms.txt`、`skills/vwa-tuning/SKILL.md` 与 `Setup-AgentMCP.ps1`；收敛全仓 16 种工程格式至 `conversion_registry` 单一真相源，隔离 `midi/*` 中间底稿与 `exports/` 成品，并补齐本地 CI-L0 架构守卫。
  - **下一步：Stage 4 + Stage 4B（全宿主稀疏 Codec + MCP 2.0 细粒度编辑 + `vwa-mcp` 轻量分发）**：落地 `acep`/`ustx`/`vocaloid` 原生稀疏无损 Codec；在 `song_ops` 上线 `edit_notes`/`edit_curves`/`batch`/`preview_edits`；同步打包 <2 MB 跨平台 PyPI 瘦包 `vwa-mcp`（支持 `uvx vwa-mcp` 3 秒即用）并上架官方 MCP Registry。
  - **Stage 5（原 Wave 3 · 桌面单写入者 GUI Command Bridge）**：激活设置页默认关闭的本地文件邮箱实时联动，由 GUI 独占打开中工程的写入权，实现实时刷新界面、单步 `QtUndoHistory` 与未保存手稿双份保留。
- **M8（Stage 6）：宿主活体桥接与有限步半自动渲染闭环**
  - 鉴于 M5 实测证实 TuneLab 无声库干净沙箱无头渲染输出纯静音 WAV（No-Go），暂缓 TuneLab 无人值守渲染回流，仅保留只读工程状态探测；
  - 借鉴 `synthv-agent-bridge` 模式（Wrap）落地 **Synthesizer V Studio 2 Pro 活体桥**：先只读（版本/选区/NoteGroup vs NoteGroupReference/声库能力），后有限局部写入 + 单次 Undo；
  - 推出 **有限步半自动 VocaListener 闭环**：自动分析 → 宿主渲染（无自动 Bounce 接口时由用户触发）→ VWA 自动校验 WAV → 分句声学 Diff → 最多 2 轮受限小步修正 + 短片段盲听对照台。

---

## 实验与后续阶段（v4.3 / v5.0 · 经证据门槛后晋级）

- **官方伴奏亚采样反相提取（实验）**：仅在严格相关性自检通过后执行亚采样延迟与线性漂移拟合（$\tau(t)=a+bt$）及非人声增益匹配，确认持续收益后再评估后置清洗模型。
- **声库响应先验与跨发音导唱对齐（研究）**：以标准化多音区探针统计构建可信先验（不直接拿单曲 7 轨局部拟合充当全局画像）；在已知歌词 + `TiFA` 锚点单调约束对齐基础上，视许可核查结果评估受限跨发音特征对照。
- **蓝海能力探索**：调教工程连续曲线直驱 PV 与口型、跨引擎白盒自动和声与差异化减参、个人手调风味轻量模型与华语/粤语「倒字协音」质检。
- **社区与分发基建**：3–4 分钟闭环演示视频、GitHub Actions `v*` tag 自动构建与溯源证明。

---

## 明确不做（Won't）

- **不做黑盒真人声纹克隆（Voice Cloning）**：专注提取并转译可编辑的白盒演唱表现力曲线，发声体始终由用户自选的合法虚拟歌手声库承担。
- **不把 PyTorch / CUDA 作为生产分离运行库的强制依赖**：生产环境严守跨厂商隔离 ONNX Runtime Worker，`pymss` / PyTorch 仅作可选外部研究对照。
- **不自研多引擎歌声合成宿主或完整 DAW**：合成与精调交给 Synthesizer V、VOCALOID、OpenUtau、TuneLab、ACE Studio，重度混音出口交给 REAPER 等 DAW。
- **不自研通用非线性视频剪辑器**：PV 交付保持轻量（离线 `JIZURA`、曲绘一图流与工程驱动联动）。
- **不打包分发第三方商业软件、声库、版权音频，或将带非商业/传染限制的权重与运行库（如 GPL `pedalboard`、`CC BY-NC-SA` 权重）未经审慎边界审查塞入默认分发包**。

---

有具体需求、上游好项目推荐或问题反馈，欢迎在 [GitHub Issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose) 提交。
