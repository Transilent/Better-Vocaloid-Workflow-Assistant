# VWA 路线图（Roadmap）

> 最后更新：2026-12-23（已完成阶段一 v4.1 收口及阶段二 v4.2 Stage 1–4B：全 6 宿主无损稀疏 Codec、Song-Level MCP 2.0 细粒度编辑、`vwa-mcp` 4.2.1 PyPI 与官方 MCP Registry 上架；并按 [ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md) 确立**白盒人声声学引擎转向**：取消原 Stage 5 桌面 GUI 邮箱桥，确立 Phase A / B / C 演进主线）。本页记录 VWA 的产品定位、演进主线与取舍边界，不承诺固定发布日期。
>
> **产品定位**：VWA 定位为以 **「白盒人声声学处理与跨引擎稀疏编译」** 为不可替代护城河的术力口与翻唱 **「全歌曲制片中枢（Song Production Hub）」**——聚焦外部专业编辑器与纯文本大模型都做不到的三层白盒能力：**音频物理层**（拆轨、音高/气口/响度/气声/张力/真假声/音素提取与修音）→ **表演语义与风格基因层**（权威分句骨架、稀疏控制点、可蒸馏复用的白盒风格卡片 JSON，让无音频多模态的大模型也能理解与编排唱腔）→ **宿主编译与听觉质检层**（按目标软件能力透明协商生成可手修工程，并对编辑器渲染出的干声做逐字声学 Diff 质检）；并贯通混音/REAPER 导出与轻量 PV 交付。
>
> **工程原则**：拒绝重复造轮子（见 [ADR-0006](adr/0006-production-hub-anti-nih-and-declarative-backends.md)、[ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md) 与 `vwa-tech-scout` 门禁）；生产分离严守**隔离 ONNX Runtime Worker**，所有新模型推荐必须经精准权重契约、真实设备验证与响度匹配盲听过关后才扶正。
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

## 阶段二（v4.2 · 白盒表达内核、稀疏编译与白盒人声中枢转型）

### 已完成基线（M6 + Stage 1–4B + Wave H）

- **M6：白盒模仿原声数据流修复与能力协商（M6A / M6B / M6C 基线已完成）**
  - **M6A（已完成）**：建立引擎无关的表达提案层（`src/vwa/tuning/expression_proposal.py`）与宿主/声库能力协商层（`src/vwa/formats/host_capabilities.py`），动态探查 SVP `vocalModeParams` / USTX `expressions` & voice color / VPR 标准与 AI 轨；输出统一三态（`direct` / `approximated` / `unsupported`）协商回执，并为响度补偿补齐声库标定互斥开关；
  - **M6B（已完成）**：建立多语种白盒表达四轴消融工具链，完成 12 轨日/英/中/粤真实干声与分离主唱实测（见 [VocalMimicryM6BReport.zh-CN.md](VocalMimicryM6BReport.zh-CN.md)），落地气口 RMVPE 边缘容错与宽窗口峰突度、音素时长曲内中位锚定去饱和、假声 120ms 最小持续门控三项证据驱动改进；
  - **M6C（基线已完成）**：完成日英六段 [GTSinger 金标评测](AlignmentM6CReport.zh-CN.md)，实测 TiFA 1.0、GAME 1.0.3 与 HubertFA ONNX，保留默认链路。待补中粤人工音素和 SOFA 外部对照，ROSVOT 暂缓。
- **M7（Stage 1–4B + Wave A/H 已完成）：无损稀疏编辑内核、全 6 宿主稀疏 Codec 与 `vwa-mcp` 轻量分发**
  - **Wave 1 + Stage 1–3A**：建立 Qt-free `EditIR` / `NativeBinding` / `ScoreEditEngine` 与目标宿主插值回评引擎；默认导出由 5 ms 密点切换为可手修稀疏控制点（`expression_density='editable'`，中位数 2–6 点/音符）；修复 SV2 `pitchControls` `type:"curve"` 拍平缺陷；以 `EditPolicy` + 12 条硬边界取代旧版一刀切保护锁；保持离线 MCP 2.0 稳定 10 工具、版本检查、幂等日志与检查点撤销。
  - **Stage 3B + Wave A + Wave H**：上线 M6A 能力协商回执卡片、设置页「本地 AI 助手（MCP）」一键配置面板、根目录 `llms.txt` / `skills/vwa-tuning/SKILL.md` / `Setup-AgentMCP.ps1`；收敛全仓 16 种工程格式至 `conversion_registry` 单一真相源，隔离 `midi/*` 中间底稿与 `exports/` 成品，补齐本地 CI-L0 架构守卫。
  - **Stage 4（已完成）**：补齐 `acep`、`ustx`、`vocaloid`（VPR/VPRX/VSQX）全 6 宿主原生稀疏无损 Codec；在 `song_ops` 上线 `edit_notes` / `edit_curves` / `batch` / `preview_edits`（仍守住 `TOOLS == 10` 与 `src/vwa/mcp/*.py <= 500` 行）。
  - **Stage 4B（已完成并正式上架）**：打包跨平台纯 Python 瘦包 `vwa-mcp`（576 KiB，支持 `uvx vwa-mcp`），打通 GitHub Actions OIDC 免密钥自动发布流水线，**已上架 PyPI（`vwa-mcp 4.2.1`）与官方 MCP Registry（`io.github.Transilent/vwa-mcp`）**。
- **架构止损（[ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md)）**：
  - **正式取消原 Stage 5（Desktop Single-Writer GUI Command Bridge 本地文件邮箱遥控旧钢琴卷帘）**：不再为无发声闭环的旧内置卷帘堆砌遥控基建，也不做“Agent → VWA → 编辑器”的二道贩子 CRUD 中间层。

---

### 下一步主线：白盒人声中枢与乐句化重构（Phase A → B → C）

- **Phase A（当前最高优先级 · 共享 Chorus 声学底座、权威分句、核对根治与已有工程注入）**
  - **共享声学与谱面匹配底座下沉**：从 `src/vwa/chorus/chorus_score_match.py` 与 `chorus_analysis.py` 抽提零耦合纯 NumPy 内核下沉至 `src/vwa/analysis/`（`score_matching.py`、`vocal_structure.py`），Chorus 保留薄壳兼容并严守核心域零反向导入与 `SCC == 0`；
  - **权威源优先的分句器 & 保留标点**：在 `lyrics_sources.py` 中完整保留网易云 **`YRC` 逐行/逐字时间戳**与 **`LRC` 时间戳**，并改造准备页填词框**完整保留标点与换行**（底层双视图映射）；分句坚持 **权威源优先（网易云 YRC/LRC → 带标点/换行文本 → 换气/休止/能量谷兜底）**，算法仅负责全局时间偏移校准、裁间奏静音尾、>12s 超长连唱软拆，且支持人工拆/合句持久化；
  - **扒谱/核对准确率升级与静默 Bug 根治**：`transcription_quality.py` 接入稳态音符主体定音（避开起尾滑音）、16s 局部调式音阶（抗转调）、和声乐句保护与谱面异常体检，按乐句归组输出核对项；`quick_tuning_review.py` 全部修正动作统一切入无损 `ScoreEditEngine`（解除 SV2 只读变砖），彻底消除静默吞点击与无提示失败；
  - **「已有工程注入原唱」后端核心**：复用 `score_matching.py` 的全局偏移/移调差检测与逐乐句弹性对齐，**100% 保留用户已有干净工程的音符、节奏与歌词不动**，仅对齐注入原唱稀疏白盒参数并输出对齐与能力协商回执。

- **Phase B（人机交互重构 · 准备页双模式、乐句聚焦校对台与风格工坊多风格编排）**
  - **准备页顶部双模式 Tab**：**`从音频自动扒谱`（默认）** / **`已有工程注入原唱`**（原地复用音频源、拆轨策略与多格式白盒参数动态勾选），填词框完整保留标点；
  - **调音页瘦身转型为「乐句聚焦校对台」**：左侧乐句与问题对照列表（支持右键拆/合句与**二次灌词 / 换网易云源重对齐乐句**），右侧当前乐句 4–8 秒（含左右各 1.5s 上下文、支持滚轮漫游）聚焦微卷帘；试听固定为 **`仅原唱` / `原唱 + 轻钢琴基准音对照` / `仅音符钢琴`**（**不做变调试听**）；聚焦 5 个铁稳原子按钮（删碎音/合并/切开/升降八度/吸附调内音高）+ 双击改词连跳 + 拖边改长/双击补音，并强化**一键交棒外部专业编辑器**；
  - **「白盒风格工坊 + 乐句级多风格编排」**：保留“将原声沉淀为可微调、可复用、纯文本 LLM 可读的白盒风格基因”初心，彻底告别钢琴卷帘画笔涂色块——改用 **轨道默认底色 + 乐句胶囊挂风格标签**（支持批量选句、复制副歌配置、句间自动平滑过渡），表达来源清晰三选一（`紧贴当前原唱` / `套用风格卡片` / `原唱 + 风格染色`），支持选中几句原唱一键蒸馏 6 类音符角色风格卡片。

- **Phase C（听觉闭环与白盒声学 MCP 升级）**
  - **「原唱干声 vs 编辑器渲染干声」逐字声学 Diff 质检**：复用 `chorus_precision.py` 双轨逐音素对齐能力，精确诊断外部编辑器渲染结果与原唱在音准、抢拖拍、响度、气声、真假声上的逐句/逐字偏差，并支持桌面端 A/B 响度匹配对比试听；
  - **白盒声学 MCP 升级**：在严守 `TOOLS == 10` 与 `src/vwa/mcp/*.py <= 500` 行前提下，通过 `song_ops` 暴露权威乐句查询、已有工程注入原唱、风格卡蒸馏与乐句级多风格编排、以及渲染干声声学 Diff 质检，成为外部编辑器与无音频多模态 Agent 不可替代的“耳朵与白盒编译器”；
  - **轻量外部编辑器接力（按需）**：保留 `commonnote`、REAPER `.rpp`、TuneLab 只读探针与可选外部宿主启动/文件回流监听（SynthV 2 Pro 活体脚本仅作轻量可选补充，不反向绑死 VWA 核心架构）。

---

## 实验与后续阶段（v4.3 / v5.0 · 经证据门槛后晋级）

- **官方伴奏亚采样反相提取（实验）**：仅在严格相关性自检通过后执行亚采样延迟与线性漂移拟合（$\tau(t)=a+bt$）及非人声增益匹配，确认持续收益后再评估后置清洗模型。
- **声库响应先验与跨发音导唱对齐（研究）**：以标准化多音区探针统计构建可信先验；在已知歌词 + `TiFA` 锚点单调约束对齐基础上，视许可核查结果评估受限跨发音特征对照。
- **蓝海能力探索**：调教工程连续曲线直驱 PV 与口型、跨引擎白盒自动和声与差异化减参、个人手调风味轻量模型与华语/粤语「倒字协音」质检。
- **社区与分发基建**：3–4 分钟闭环演示视频、GitHub Actions `v*` tag 自动构建与溯源证明。

---

## 明确不做（Won't）

- **不做黑盒真人声纹克隆（Voice Cloning）**：专注提取并转译可编辑的白盒演唱表现力曲线，发声体始终由用户自选的合法虚拟歌手声库承担。
- **不自研无发声闭环的重型内置钢琴卷帘 / 歌声合成宿主 / 完整 DAW**：精调与合成发声交给 Synthesizer V、VOCALOID、OpenUtau、TuneLab、ACE Studio，重度混音出口交给 REAPER 等 DAW。
- **不做“Agent → VWA → 编辑器”的二道贩子 CRUD 代理，也不再推进桌面 GUI 邮箱遥控桥（原 Stage 5）**：VWA MCP 聚焦专业编辑器与纯文本模型做不到的白盒声学分析、稀疏编译、风格资产与听觉质检。
- **核对不做诡异的变调试听**：音准/节奏核对采用原唱干声/混音与柔和轻钢琴基准音叠加对照。
- **不把 PyTorch / CUDA 作为生产分离运行库的强制依赖**：生产环境严守跨厂商隔离 ONNX Runtime Worker，`pymss` / PyTorch 仅作可选外部研究对照。
- **不自研通用非线性视频剪辑器**：PV 交付保持轻量（离线 `JIZURA`、曲绘一图流与工程驱动联动）。
- **不打包分发第三方商业软件、声库、版权音频，或将带非商业/传染限制的权重与运行库（如 GPL `pedalboard`、`CC BY-NC-SA` 权重）未经审慎边界审查塞入默认分发包**。

---

有具体需求、上游好项目推荐或问题反馈，欢迎在 [GitHub Issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose) 提交。
