# VWA 路线图（Roadmap）

> 最后更新：2026-12-29（已完成阶段一 v4.1、阶段二 v4.2 白盒人声转向 Phase A–D、v4.2.4 倒字协音 + 自动和声 + `vwa-mcp 4.3.3`，以及 **`v4.3.0` 前端 Prism Frost 液态玻璃全量重构（Wave U0–U4 + 统一变形操作岛 + `PM-056` 稳定化）** 与 **安装更新体系大改（Split Layout v2 + `VWA-Setup` v2 WebView2 WAL 引擎 + Protocol v2 RSA-SHA256 签名差量更新 + Pure Core 689 MB 底座）**；下一步推进 v4.3.x 真机打磨、声库响应先验与多语种声学评测）。本页记录 VWA 的产品定位、演进主线与取舍边界，不承诺固定发布日期。
>
> **产品定位**：VWA 定位为以 **「白盒人声声学处理与跨引擎稀疏编译」** 为不可替代护城河的术力口与翻唱 **「全歌曲制片中枢（Song Production Hub）」**——聚焦外部专业编辑器与纯文本大模型都做不到的三层白盒能力：**音频物理层**（拆轨、音高/气口/响度/气声/张力/真假声/音素提取与修音）→ **表演语义与风格基因层**（权威分句骨架、稀疏控制点、可蒸馏复用的白盒风格卡片 JSON，让无音频多模态的大模型也能理解与编排唱腔）→ **宿主编译与成品质检层**（按目标软件能力透明协商生成可手修工程，并对编辑器渲染出的干声做逐字声学 Diff 成品质检）；并贯通混音/REAPER 导出与轻量 PV 交付。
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
  - 已完成 RTX 5070 + AMD 610M WebGPU / CPU 跨厂商实测与 148 格消融报告（见 [SeparationM4QualificationReport.zh-CN.md](archive/SeparationM4QualificationReport.zh-CN.md)）：`ep317.onnx` 速度过慢、`karaoke_fp16`/`polar_webgpu_fp16` 在强制 WebGPU 下产生非有限值均已淘汰，现役 `duality_karaoke` 综合胜出并补齐单块非有限值 CPU 回退。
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
  - **M6B（已完成）**：建立多语种白盒表达四轴消融工具链，完成 12 轨日/英/中/粤真实干声与分离主唱实测（见 [VocalMimicryM6BReport.zh-CN.md](archive/VocalMimicryM6BReport.zh-CN.md)），落地气口 RMVPE 边缘容错与宽窗口峰突度、音素时长曲内中位锚定去饱和、假声 120ms 最小持续门控三项证据驱动改进；
  - **M6C（基线已完成）**：完成日英六段 [GTSinger 金标评测](archive/AlignmentM6CReport.zh-CN.md)，实测 TiFA 1.0、GAME 1.0.3 与 HubertFA ONNX，保留默认链路。待补中粤人工音素和 SOFA 外部对照，ROSVOT 暂缓。
- **M7（Stage 1–4B + Wave A/H 已完成）：无损稀疏编辑内核、全 6 宿主稀疏 Codec 与 `vwa-mcp` 轻量分发**
  - **Wave 1 + Stage 1–3A**：建立 Qt-free `EditIR` / `NativeBinding` / `ScoreEditEngine` 与目标宿主插值回评引擎；默认导出由 5 ms 密点切换为可手修稀疏控制点（`expression_density='editable'`，中位数 2–6 点/音符）；修复 SV2 `pitchControls` `type:"curve"` 拍平缺陷；以 `EditPolicy` + 12 条硬边界取代旧版一刀切保护锁；保持离线 MCP 2.0 稳定 10 工具、版本检查、幂等日志与检查点撤销。
  - **Stage 3B + Wave A + Wave H**：上线 M6A 能力协商回执卡片、设置页「本地 AI 助手（MCP）」一键配置面板、根目录 `llms.txt` / `skills/vwa-tuning/SKILL.md` / `Setup-AgentMCP.ps1`；收敛全仓 16 种工程格式至 `conversion_registry` 单一真相源，隔离 `midi/*` 中间底稿与 `exports/` 成品，补齐本地 CI-L0 架构守卫。
  - **Stage 4（已完成）**：补齐 `acep`、`ustx`、`vocaloid`（VPR/VPRX/VSQX）全 6 宿主原生稀疏无损 Codec；在 `song_ops` 上线 `edit_notes` / `edit_curves` / `batch` / `preview_edits`（仍守住 `TOOLS == 10` 与 `src/vwa/mcp/*.py <= 500` 行）。
  - **Stage 4B（已完成并正式上架）**：打包跨平台纯 Python 瘦包 `vwa-mcp`（约 650 KiB，支持 `uvx vwa-mcp`），打通 GitHub Actions OIDC 免密钥自动发布流水线，**已上架 PyPI 与官方 MCP Registry（`io.github.Transilent/vwa-mcp`，同步至 `4.3.2`）**。
- **架构止损（[ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md)）**：
  - **正式取消原 Stage 5（Desktop Single-Writer GUI Command Bridge 本地文件邮箱遥控旧钢琴卷帘）**：不再为无发声闭环的旧内置卷帘堆砌遥控基建，也不做“Agent → VWA → 编辑器”的二道贩子 CRUD 中间层。

---

### 阶段二白盒人声中枢演进（已完成收口 · `v4.2.0`–`v4.2.3`）

- **Phase A（已完成 · 共享 Chorus 声学底座、权威分句、核对根治与已有工程注入）**
  - **共享声学与谱面匹配底座下沉**：已从 `src/vwa/chorus/chorus_score_match.py` 与 `chorus_analysis.py` 抽提零耦合纯 NumPy 内核下沉至 `src/vwa/analysis/`（`score_matching.py`、`vocal_structure.py`），Chorus 保留薄壳兼容并严守核心域零反向导入与 `SCC == 0`；
  - **权威源优先的分句器 & 保留标点**：`lyrics_sources.py` 已完整保留网易云 **`YRC` 逐行/逐字时间戳**与 **`LRC` 时间戳**，准备页填词框完整保留标点与换行；`phrase_segmenter.py` 落地三档梯队分句（网易云 YRC/LRC → 带标点/换行文本 → 换气/休止/能量谷兜底）与人工拆/合句持久化；
  - **扒谱/核对准确率升级与静默 Bug 根治**：`transcription_quality.py` 接入稳态音符主体定音、16s 局部调式音阶、和声乐句保护与谱面异常体检；`quick_tuning_review.py` 全部修正动作统一切入无损 `ScoreEditEngine`，消除静默吞点击与无提示失败；
  - **「已有工程注入原唱」后端核心**：落地 `src/vwa/preparation/score_vocal_injection.py`，100% 保留原工程音符、节奏与歌词不动，对齐注入原唱稀疏白盒参数并输出对齐与能力协商回执。

- **Phase B（B1 / B2 / B2-R 已落地 · 准备页双模式与「校对与快速调教」重构）**
  - **Phase B1（已完成）**：侧栏更名为 **`校对与快速调教`**（短名 **`校对`**）；准备页顶部上线双模式 Tab（**`从音频扒谱`** / **`已有工程注入原唱`**）并展示注入回执，填词框保留原始标点；
  - **Phase B2 + B2-R（已完成，待实机回归后与 B3 收口）**：
    - **空状态引导页**：未载入工程时隐藏空卷帘网格，提供清晰的工程拖入/当前歌曲续接与「分离与扒谱 / 风格卡片库 / 真人人声修音」快捷分流；
    - **拼音工程与汉字对照一等公民**：左栏自动按空格排版拼音并折叠延音符，三步流灌词抽屉默认提供 **`挂汉字对照`**（不修改工程音符里的拼音，仅挂钩汉字与时间轴重分句并双行展示）；
    - **Tab 1「核对与灌词」**：移除底部无关曲线手绘栏，保留顶部整曲视口条 + 核对/详情 + 最大化音符卷帘 + 自适应底栏；无原唱音频时点击播放自动切为**轻钢琴兜底试听**并明确提示（绝不做变调试听）；
    - **Tab 2「风格与导出」**：上方为**只读白盒曲线预览台**（`音高 / 力度 / 张力 / 气声` + 原地试听，`手绘微调` 默认关闭、按需展开）；下方为左右双栏卡片（动态白盒参数勾选 + `稀疏可手修 / 紧贴精细`、限高滚动风格卡片网格、轨道默认底色与局部多风格清单、常驻目标宿主能力清单）；左侧乐句目录支持**显式复选框 + `全选 / 反选 / 仅当前`** 进行跨句**批量套用风格**与**批量蒸馏风格卡**（人机与 Agent 统一接口）；
    - **UI 交付质检门禁**：后续重大界面重构强制执行真实中文/多风格数据 1440×900 渲染截图自审门禁。
  - **Phase B3（已完成 · 内嵌蒸馏与曲线即时联动收口）**：
    - 蒸馏与卡片管理全部收拢为「风格与导出」下方原地覆盖的内嵌双栏卡片（`TuningInlineDistillCard.qml`，支持复制/微调/导出 JSON/删除，不再跳转旧全屏页），并修复 VSQX 蒸馏触发 VOCALOID 弯音灵敏度超界问题；
    - 修复 GPU 曲线缓存陈旧命中，补齐应用卡片/切通道/切入 Tab 2 后的 0ms 即时曲线预览刷新、±200¢ 只读自动纵向放大与实时刷新状态指示。

- **Phase C（已完成 · 成品质检闭环与白盒声学 MCP 升级）**
  - **C1「原唱干声 vs 编辑器渲染干声」成品质检（已完成）**：将 `chorus_precision.py` 的 `ordered_phone_matches` 共享原语下沉至 `src/vwa/analysis/vocal_render_diff.py`，落地全局时间偏移校准、响度自动匹配、八度/移调检测、逐句与逐音发音准/颤音/抢拖拍/响度/气声诊断及带宿主通道名与具体字眼的拟人实操建议；并在「校对与快速调教」顶部第 3 个一级 Tab **`成品质检`** 上线（支持汉字+拼音双层展示、响度匹配时间对齐 A/B 对比试听与 JSON 报告导出）；
  - **C2 白盒声学 MCP 升级与全链路联调 Wave 1–4（已完成）**：在 `song_ops`（`src/vwa/state/song_whitebox_ops.py`、`host_finalizer.py`）上线 `inspect_phrases`、`arrange_phrase_styles`、`distill_style_card`、`inject_reference_to_score`、`diff_rendered_vocal`、`audit_score`（乐谱一键体检与 `ready_operations`）与 `finalize_host_project`（宿主声库绑定/便携音频打包/就绪门禁），共 **25 项** `song_ops` 动作，支持 `compact` 分页与秒单位编辑；同步推进 **`vwa-mcp 4.3.2`**（全模块隔离导入校验），贯通「白盒编排 → 编辑器渲染 → 成品质检 → 宿主就绪打包」完整 Agent 闭环；
  - **轻量外部编辑器接力（按需）**：保留 `commonnote`、REAPER `.rpp`、TuneLab 只读探针与外部宿主启动/文件回流监听。

- **Phase D（真实素材调优、性能收口与 `v4.2.0-beta.1` → `v4.2.0` 发版）**
  - **D1 真实素材定量评测与调优（已完成）**：在 6 组真实多语种/多宿主/367s 长曲与 G5-A 可控真声扰动集上根治 9 项真实问题（776 音符长曲汉字分句漂移归零、6 宿主稀疏控制点收敛至 3–6 点/音符、错配音频置信度门控拦截、VSQX 尾部敏感度锁死蒸馏只读解耦、长曲成品质检峰值内存直降 80% 与 ±12st 误报收敛）；
  - **D2 旧页彻底退场、全仓错页清扫与七态视觉门禁（已完成）**：彻底移除旧全屏 `StyleWorkshop.qml`（-1281 行），统一收拢至内嵌 `TuningInlineDistillCard.qml`；清扫全仓错页/旧别名/残留旧命名，通过 1440×900 真实中文七态截图自审与 `heavy_8mb.svp` 零警告压测；
  - **D3 `vwa-mcp` 双档位闭环加固（已完成）**：干净虚拟环境实测修复 PyPI `4.3.0` VSQX 缺依赖与重放缺陷，强化路径沙箱与文档契约一致，已发布 **`vwa-mcp 4.3.1`**；
  - **冷启动、切页与内存 P0+P1 优化（已完成）**：混音 EQ 频响改纯 NumPy 解析式彻底移出主线程 `scipy`（混音冷切快 3.3 倍）、三大重页按需 `Loader` 拆分、启动零 `numpy` + OpenBLAS 限流与 `ShellAccelerator` 缓存（全 9 页访问后 Commit 内存直降 81.5%、RSS 降 34.9%）；
  - **D4–D5（已完成 `v4.2.0` 正式版发版）**：完成真实素材人类与多 Agent 联调（Wave 1–4）及全仓弹窗/锁/迁移/回流/恢复体验根治，经两阶段 ModelScope 镜像正式发布 **`v4.2.0` stable** 与 **`vwa-mcp 4.3.2`**；
  - **v4.2.1–v4.2.3 热修与反馈/测试基建收口（已完成）**：落地应用内 **Feedback V2 工单闭环**（脱敏诊断包直传、应用内工单状态轮询与维护者回单联动）、补齐准备区缺组件一键补装队列与错误分类治理、完成 **测试体系现代化 Wave T1–T5**（AST 跨层导入守卫、测试域归并、`golden-check --full` 真实音频回归、死 Qt 槽位审计）与本地 `ruff` / `qmllint` 静态门禁对齐。

---

## 阶段三（v4.3 · 液态玻璃重塑与安装更新体系重构 — 已完成落地）

- **前端 UI 重塑：暗色优先 Prism Frost 液态玻璃与极简骨架体系（已完成 · Wave U0–U4 + `PM-056`）**：
  - **视觉与光学体系**：围绕 [CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces)（`glass.cndy.dev`）在 Qt 6 RHI 落地 G2 连续曲率角（Squircle）、清透磨砂与 Prism Frost 调色板、微交互指针镜面高光与弹簧反馈；严守默认暗色（`ui.default_dark_theme_for_releases`）与四层分工；
  - **原子组件与统一骨架**：收敛唯一表面原语 `UiSurface` 与 `UiText` 原子，拆解 `Main.qml` 壳层子模块，全 9 页统一至 `WorkflowFormScaffold` / `DawWorkspaceScaffold` / `MasterDetailScaffold` 三套骨架，并将灵动岛与底部操作条合一为单行变形液态玻璃操作岛（`ShellActivityIsland` + `UiFloatingDock`）；
  - **弹窗降维、砍除冗余右侧栏与稳定化**：建立全局集中模态管理（41 → 18 个模态窗），移除低频右侧栏 `ArtifactDrawer` 并无损融合至左上 `SongHubPopover` 与顶栏 `StagePeekPopover`；通过 `PM-056` 根治快切页/快滚导致的 Qt 6.10 异步孵化器 `0xc0000005` 崩溃与 FBO 重建风险。
- **安装、打包与更新体系大改（已完成 · Wave 0–3 + `PM-057`–`PM-060`）**：
  - **Split Layout v2 & Pure Core 底座**：程序（`app/`）、用户数据（`data/`）与模型组件（`components-data/`）三区分离 + 反遮蔽叶路径；声明式 `packaging/pack-policy.json` 将 Pure Core 收敛至 ~689 MB（剥离 5.55 GB 大模型为可勾选模型包），统一 `CapabilityRegistry` 消除前后端预检漂移；
  - **`VWA-Setup` v2（WAL 事务 + WebView2 Prism Frost 向导）**：内置 SHA-256 锁定版官方 WebView2 3 步安装向导（无依赖 WPF 自动兜底）、WAL 崩溃可恢复事务与旧版 `v4.0–v4.2.4` 原地无损迁移（未归类文件安全留存 `data/migrated-unclassified/`）；
  - **Protocol v2 RSA-SHA256 签名差量更新**：纯 Python + `.NET 4.8` 跨语言离线验签（拒止未签名回退）、`app-manifest.json`（`schema: 2`）文件级差量包 `VWA-Delta-*.zip` 与独立 `VWA-Setup.exe --apply-update` 引擎，彻底退役 Velopack 与旧版多卷包。
- **核心功能与生态补齐（已完成 · v4.2.4–v4.3.0）**：
  - 原生 DAW 液态玻璃启动卡片、Core 3 步场景引导卡、华语/粤语「倒字协音」质检与全 6 宿主稀疏抢救曲线、跨引擎白盒自动和声轨（同步开放至 **`vwa-mcp 4.3.3`**）、二进制 `.svip` 延音符 `-` 修复（`PM-054`）、CeVIO 日语假名与 16-bit 伴奏/可选分轨 WAV 位深、应用内反馈重试加固与脱敏诊断包全路径失败任务采集（`PM-061`）、实机演示视频（[BV1nmS3zCE4t](https://www.bilibili.com/video/BV1nmS3zCE4t/)）与 Winget 多文件规范清单。

---

## 实验与后续阶段（v4.4 / v5.0 · 经证据门槛后晋级）

- **声库响应先验与跨发音导唱对齐（研究）**：以标准化多音区探针统计构建可信先验；在已知歌词 + `TiFA` 锚点单调约束对齐基础上，视许可核查结果评估受限跨发音特征对照。
- **蓝海能力探索**：调教工程连续曲线直驱 PV 与口型、个人手调风味轻量模型、以及中粤人工音素金标与 SOFA 外部对照评测。
- **社区与分发基建深化**：提交正式 Winget 清单至 `microsoft/winget-pkgs`，探索 GitHub Actions `v*` tag 可复现构建与溯源证明。

---

## 明确不做与已暂缓（Won't / Shelved）

- **已暂缓「官方伴奏亚采样反相提取（Mix − Inst）」**：经物理建模与真实商业素材评估，成品混音母带的压限 / 削波 / 多段压缩非线性失真，叠加流媒体（如 B 站 AAC）有损编码的 MDCT 分帧相位畸变，会导致线性亚采样相减后残留明显伴奏泄漏与金属伪影，综合净度与稳健性均不及现役深度分轨链路（`Mel-Band RoFormer Duality + KARA2 + FoxJoy`），故不再作为主线功能推进。

- **不做黑盒真人声纹克隆（Voice Cloning）**：专注提取并转译可编辑的白盒演唱表现力曲线，发声体始终由用户自选的合法虚拟歌手声库承担。
- **不自研无发声闭环的重型内置钢琴卷帘 / 歌声合成宿主 / 完整 DAW**：精调与合成发声交给 Synthesizer V、VOCALOID、OpenUtau、TuneLab、ACE Studio，重度混音出口交给 REAPER 等 DAW。
- **不做“Agent → VWA → 编辑器”的二道贩子 CRUD 代理，也不再推进桌面 GUI 邮箱遥控桥（原 Stage 5）**：VWA MCP 聚焦专业编辑器与纯文本模型做不到的白盒声学分析、稀疏编译、风格资产与成品质检。
- **核对不做诡异的变调试听**：音准/节奏核对采用原唱干声/混音与柔和轻钢琴基准音叠加对照。
- **不把 PyTorch / CUDA 作为生产分离运行库的强制依赖**：生产环境严守跨厂商隔离 ONNX Runtime Worker，`pymss` / PyTorch 仅作可选外部研究对照。
- **不自研通用非线性视频剪辑器**：PV 交付保持轻量（离线 `JIZURA`、曲绘一图流与工程驱动联动）。
- **不打包分发第三方商业软件、声库、版权音频，或将带非商业/传染限制的权重与运行库（如 GPL `pedalboard`、`CC BY-NC-SA` 权重）未经审慎边界审查塞入默认分发包**。

---

有具体需求、上游好项目推荐或问题反馈，欢迎在 [GitHub Issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose) 提交。
