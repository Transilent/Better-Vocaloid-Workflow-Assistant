# Changelog

## 4.3.1 — 2026-12-31

### 2027 跨年特别版：自动换气 `br` 重构、设置记忆修复、扒谱保真增强与「2026 创作小记」（v4.3.0 用户可在应用内一键 Protocol v2 签名差量热更，秒级升级；v4.0–v4.2.4 用户请下载 `VWA-Setup-4.3.1-x64.exe` 指向原安装目录一键无损迁移）

#### 1. 跨年特别彩蛋：本地「2026 创作小记」与 2027 轻问候
- **「2026 创作小记」年度回望卡片**：100% 基于本机任务索引与导出元数据异步聚合（零联网、零隐私上传、分享文案严格脱敏不含本机路径），展示 2026 年创作歌曲数、累计扒谱音符数、最常合作宿主、偏爱创作时段画像、年度收官之作与最活跃月份，支持一键「复制文字纪念签」；在 `2026-12-31` 至 `2027-01-10` 期间于侧栏左下角提供克制轻入口，任意时间亦可通过 `Ctrl+K` 搜索 `2026` / `新年` / `小记` 唤出；对尚无 2026 本地工程的新用户提供温柔留白初遇卡。
- **跨年一次性轻问候**：在 `2026-12-31` 至 `2027-01-03` 首次启动时温和弹出一次跨年祝福并直达「2026 创作小记」（记录于 `ui-state.json` 永不重复打扰）——“2026辛苦啦，愿新的一年我们都能唱出自己的心声，都能被别人看见～”。

#### 2. 真实工单根治（`PM-062`、`PM-063`）
- **彻底重构自动换气 `br` 检测与导出链路（`VWA-20261230-750ABA`）**：
  - 将 `detect_breaths()` 从易被邻接音符预起音/清辅音抢占的单一全局 `argmax` 升级为 `scipy.signal.find_peaks` 局部谷值寻峰，叠加 RMVPE 有声帧 + 对齐音素掩码、中频共振特征（900–3100 Hz，精准区分吸气与 `s/sh/x` 清齿音）、句相对动态能量区间、功率域立体声聚合、首句前自然吸气支持与和声串音重复副本抑制；
  - 打通“仅勾选 `br` / 咬字 / 开口度等细节项（取消响度与气声曲线）”的准备、导出、缓存签名与免多余 WORLD 依赖逻辑，升级 `ALGORITHM_VERSION` 至 `8` 自动失效旧缓存。
- **修复 Split Layout v2 准备工作流自动记忆消失并全仓收口 7 处（`VWA-20261230-EE393B`）**：
  - 统一 `quick_bridge`、`preparation_commands`、`workflow`、`quick_song_workspace`、`quick_app` 与 `tools/set_device.py` 中全部 7 处 `ui-state.json` 读写至 `effective_data_root(...)`，恢复准备工作流设置、窗口位置大小、上次页面与上次歌曲记忆；新增 Split Layout 往返单测与 AST 架构哨兵防止复发。
- **修复全局顶栏流程胶囊按钮遮罩乱跳与回弹（`VWA-20261230-9CC9B6`）**：
  - 明确 `ShellTopBar` 遮罩 `active > pressedStage > activeWorkPage` 唯一优先级，改用布局坐标替代受按压缩放干扰的 `mapToItem`，移除过冲 `OutBack` 改为平滑 `OutCubic`，并修复从 `StagePeekPopover` 点击「进入工作区」时的回弹中间态。

#### 3. 扒谱与导出保真增强
- **VSQX 音符 Tick 级微重叠防吞音保护**：导出 VSQX 独立副本时安全修剪 `<= 2 tick` 的微小重叠（保护原起音与歌词，不静默破坏同刻和弦或大跨度重叠），全链同步回读与歌词/弯音校验。
- **保守局部 6 秒动态能量门**：在主唱/单轨人声扒谱中引入仅放宽不收紧（上限 `10 dB`）的局部动态门限，抢救大动态/弱声段被全局门限误删的高置信音符。
- **实验功能「根据主唱歌词填充和声歌词」**：在准备页双轨歌词区新增可选开关（默认关闭，对旧任务缓存零影响），基于主唱/和声分组与防节拍歧义稀疏对齐为未填和声词的音符无损填充主唱歌词并保留叹词与独唱段。

## 4.3.0 — 2026-12-29

### 全新安装与签名更新体系（Split Layout v2 + `VWA-Setup` v2 + Protocol v2）与 Prism Frost 液态玻璃全量重构（v4.0–v4.2.4 用户请下载 `VWA-Setup-4.3.0-x64.exe` 指向原安装目录一键无损迁移，自动保留全部工程、设置与已下载模型）

#### 1. 安装、打包与更新体系全面重构（Wave 0–3 · `PM-057`–`PM-060`）
- **Split Layout v2 三区物理分离（`layout.json`）与反遮蔽路径**：
  - 将程序二进制（`app/`）、用户数据（`data/`：配置、任务、预设、缓存、工单）与可复用模型组件（`components-data/`）彻底分离，更新程序不再重复下载或破坏已装大模型；
  - 统一 `CapabilityRegistry` 消除前后端/准备/修音/调音/MCP 组件预检漂移，修复 `duality` 套件误检 `uvr_inst`、单组件修复遮蔽同级文件以及共享 `ort-webgpu` 归属问题。
- **Pure Core 纯净底座（解压约 689 MB）+ 安装向导按需模型包**：
  - 由声明式 `packaging/pack-policy.json` 严格划定 Pure Core 与可勾选模型包（`pack_ai_base` / `pack_ja_lyrics` / `pack_zh_lyrics`）边界，彻底告别 4.67 GB 多卷全量包与手动合并脚本。
- **全新 `VWA-Setup` v2 安装与维护引擎**：
  - 内置 SHA-256 锁定的官方 Microsoft WebView2（`1.0.4443.33`）Prism Frost 3 步安装向导（无 WebView2 环境自动优雅回退 WPF）；
  - 全链路 WAL 事务日志与崩溃可恢复回滚，支持 `v4.0–v4.2.4` 旧版扁平目录原地无损迁移（完整保留 `jobs/`、`config.json`、预设、反馈工单、账号会话与模型，未归类旧文件安全归档至 `data/migrated-unclassified/`）；修复 `.NET 4.8` 超过 240 字符深路径 `\\?\` 前缀不对齐导致的移动失败。
- **Protocol v2 跨语言 RSA-SHA256 签名差量热更与 Velopack 退役**：
  - 实现纯 Python 与 `.NET 4.8` 零外部依赖双端离线 RSA-SHA256 验签（`release-assets.json` + `release-assets.json.sig`，公钥固定于 `packaging/release-signing-keys.json`，验签失败严格以 `signature_invalid` 拒止）；
  - 后续 `4.3.x+` 应用内更新支持基于 `app-manifest.json`（`schema: 2`）的文件级差量包 `VWA-Delta-*.zip`，由独立 `VWA-Setup.exe --apply-update` WAL 引擎原子提交；修复图形界面检查更新绕过魔搭直链、Chorus 未保存编辑被更新退出吞掉及损坏 `.segments` 断点文件无法自愈的问题；正式退役 Velopack。

#### 2. 暗色优先 Prism Frost 液态玻璃 UI 重塑与稳定性根治（Wave U0–U4 · `PM-049`–`PM-056`）
- **视觉与光学体系**：围绕 `liquid-glass-surfaces` 在 Qt 6 RHI 落地 G2 连续曲率角（Squircle）、Prism Frost 调色板、清透磨砂卡片、天际线空状态底图、Scheme C 启动卡以及指针镜面高光/弹簧微交互。
- **统一骨架、单行变形操作岛与弹窗降维**：
  - 收敛 `UiSurface` / `UiText` 原子组件，拆解 `Main.qml` 壳层并将全 9 页统一至 `WorkflowFormScaffold` / `DawWorkspaceScaffold` / `MasterDetailScaffold` 三套骨架；
  - 将顶部灵动岛与底部操作条合一为统一的底部变形液态玻璃操作岛；移除低频右侧栏 `ArtifactDrawer` 并融合至左上 `SongHubPopover` 与顶栏 `StagePeekPopover`；将阻塞模态弹窗由 41 个降维至 18 个并接入全局集中模态/快捷键与 `DropArea` 隔离。
- **根治快切页/快滚 `0xc0000005` 崩溃（`PM-056`）**：
  - 移除 `PageLoader` / `SettingsPage` 异步孵化器（`asynchronous: false`）消除 Qt 6.10.3 `QV4::Heap::Object::prototype` 空指针崩退；消除 `core/TextEditContextMenu.qml` 循环导入、滚动时动态重建 D3D11 FBO 与陈旧 `.qmlc` 缓存污染。

#### 3. 格式保真、音频输出、反馈与工单根治（`PM-046`–`PM-055`、`PM-061`）
- **工程格式与导出保真**：
  - 修复二进制 `.svip` 导出把中文延音符 `-` 覆写为 `啦` 的缺陷（`PM-054`）；
  - 修复 CeVIO `.ccs` 日语罗马字读音与伴奏 24-bit 杂音（强制核验 44.1 kHz 16-bit PCM 伴奏），新增分轨 WAV 位深切换（32-bit float / 24-bit / 16-bit PCM）并优先在结果页/歌曲工作区透出已核验成品；
  - 修复非调音双轨工程丢失和声轨、重复导入 LRC 覆盖编辑态及 3+ 人声轨核对映射（`PM-048`、`PM-055`）。
- **音频引擎与钢琴卷帘**：修复 WASAPI 独占模式 `GetCurrentPadding` 崩溃与设备变更后会话未释放，新增钢琴卷帘纵向缩放与 WASAPI 缓冲/独占设置（`PM-046`、`PM-047`）。
- **反馈与诊断可靠性**：统一应用内反馈网络重试/代理策略并修复工单快捷跳转；修复诊断包在重定向 `Documents\VWA Jobs` 或自定义/单任务输出目录下漏采集失败任务日志的盲区（`has_failed_job_trace: false`），并在 `child_exit` 日志事件中安全记录白名单异常类与退出码（`PM-061`）。

## 4.2.4 — 2026-12-27

### 体验升级、白盒和声与倒字协音、工单热修（v4.0.0–v4.2.3 用户可在应用内一键增量热更，约 4 MB，同步更新新版启动器）
- **原生 DAW 液态玻璃启动卡片与默认暗色体验**：
  - 启动器 `VWA.exe` 新增原生无边框圆角液态玻璃启动卡片，通过命名管道实时汇报核心模块加载进度并在主窗口首帧就绪后无缝交接（消除冷启动白屏与无响应感，附 25s 安全超时保护），并在主界面就绪后自动执行低优先级空闲页预加载；
  - 新安装与默认配置统一启用 **深色主题（`dark`）**（含 `vwa_config.py` 与 `config.example.json` 模板），保留设置页手动切换浅色或跟随系统。
- **华语/粤语「倒字协音」质检与全 6 宿主稀疏曲线抢救**：
  - 上线普通话与粤语白话声调-旋律冲突检测（内置日语防误报保护、多音字与语境判定），并在成品质检（Render QA）中联动定位倒字乐句；
  - 支持对检测到的倒字音符一键生成无损稀疏音高抢救曲线，覆盖 SVP / USTX / VPR / VSQX / ACEP / MIDI 全 6 宿主并同步开放至 `vwa-mcp 4.3.3`。
- **跨引擎白盒自动和声轨生成**：
  - 调音页新增可视化和声轨生成弹窗，支持基于调式自动生成三度/六度/八度等自然和声并自动减参柔化；准备页「从音频扒谱」与「已有工程注入原唱」均支持一键勾选自动生成和声轨，并同步开放至 `vwa-mcp 4.3.3`。
- **Core 精简版「3 步场景引导」组件卡**：
  - 准备页为 Core 精简版用户提供按使用场景（翻调 / 人声修音 / 仅分轨）一键补齐推荐组件包的引导卡片，大幅降低首次上手门槛。
- **真实用户反馈工单根治（`PM-044`、`PM-045`）与生态完善**：
  - **输出目录权限与组件切换锁根治（`PM-044`）**：便携版误解压至 `Program Files`、`%TEMP%` 等受限目录时自动将默认工程目录安全重定向至 `%USERPROFILE%\Documents\VWA\jobs`，准备页新增一键修复输出目录操作，并为 Windows 组件更新时的瞬时文件占用锁（`WinError 5/32/33`）补齐有界重试；
  - **混音实时试听与音频设备回退加固（`PM-045`）**：修复混音试听冷启动超时后永久锁死会话的问题，引入 WASAPI 3 级输出设备自动回退（配置设备 → 系统默认 → `2048` 帧安全缓冲），并在混音页顶部新增全局错误提示条（支持重试 / 音频设置 / 本机诊断直达）；
  - **发版与生态基建**：同步发布 **`vwa-mcp 4.3.3`** 至 PyPI 与官方 MCP Registry；README 嵌入 B 站实机演示视频，升级 Winget 多文件规范清单，并补齐发版编排器自动重建最新 `VWA.exe` 守卫。

## 4.2.3 — 2026-12-27

### 热修与在线反馈 V2 升级（v4.0.0–v4.2.2 用户可在应用内一键增量热更，约 4 MB）
- **根治 Core 精简版点击「开始准备」直接失败的组件预检漏检（`PM-043`）**：
  - 准备前组件预检补齐 `GAME`（人声自动扒谱）、`UVR-MDX-NET-Inst_HQ_3`（内置分离伴奏）与 `RMVPE`（注入模式音高提取），并在 Karaoke 2 已就绪但仅缺 `UVR-Inst` 时自动抑制冗余项；
  - 缺失组件弹窗升级为多组件动态清单 + **「一键安装缺失组件」** 顺序队列，失败底栏在缺组件场景主推「前往模型与组件修复」按钮；
  - 修复单项缺依赖时的报错文案与恢复分类（准确归类为 `dependency` 而非 `unexpected`，`NativeOutputError` 归类为 `device`），补齐全部核心组件日志白名单，并对诊断包 `dependency-quick-check.json` 强制执行本机路径脱敏。
- **升级在线反馈体系至 V2（应用内原生直传 + 我的反馈进度追踪）**：
  - 侧栏、错误提示条、本机诊断与设置页统一切换为**应用内原生反馈弹窗（`FeedbackDialog`）**：自动打包 `schema=2` 脱敏诊断包并提供展开式「预览发送内容」、支持附加截图（≤ 5 MB），通过轻量无感 PoW 安全校验直传至 `transilent.dev`（遇限流或服务维护时自动提供浏览器 Turnstile 一键兜底），同时保持冷启动时 `QuickSupport` 严格懒加载；
  - 设置页新增 **「我的反馈进度」** 面板（侧栏在有新回复/修复动态时自动高亮提醒），支持基于高熵 `status_token` 免登录安全查看处理时间线与开发者公开回复；当工单标注更高修复版本时直接亮出「升级到 vX.Y.Z」直连内置更新器，并支持一键直达组件/存储/硬件/诊断页；
  - 升级迁移（`data_migration` 与 `migration-rules.json`）纳入 `feedback-tickets.json`，跨目录/新版升级不丢失反馈记录。
- **质量与发版基础设施加固**：
  - 清理 `quick_tuning.py` 与 `quick_bridge.py` 中 18 处零引用死 `@Slot`/`@Property`；统一 `download_workers` 非法值兜底回默认 `2`；补齐本地与 CI 全链路 `ruff`、`qmllint`、`--ci-qt6`、Winget 元数据同步与原生 C/C++ 回执哈希守卫。

## 4.2.2 — 2026-12-26

### 热修与体验升级（v4.0.0–v4.2.1 用户可在应用内一键增量热更，约 4 MB）
- **修复「真人人声修音」页在 Qt 6.10 下无法加载（`ChorusPitchLane.qml` 语法错误）**：
  - 移除 `ChorusPitchLane.qml` 行内 `DoubleValidator` 后的非法尾分号 `;`，恢复修音工作区正常打开，并在 `verify_qml_bindings.py` 新增全仓 QML 静态语法哨兵防止复发。
- **上线三端统一的在线反馈与脱敏诊断体系（`vwa.transilent.dev`）**：
  - 接入免 GitHub 账号的在线反馈通道（`https://vwa.transilent.dev/feedback`，`schema=1` 自动预填版本号、安装形态、系统版本、计算后端、宿主格式、功能模块与脱敏报错摘要，保留 GitHub Issues 与 QQ 群备用通道）；
  - 显著提升应用内反馈引导：左侧栏常驻「在线反馈与建议」入口（报错时自动高亮提示「反馈当前异常」）、本机诊断弹窗升级为「① 导出 `.zip` → ② 去在线反馈页提交」两步接力流并提供导出后一键「定位压缩包」、设置页新增「在线提交反馈」主按钮与官网入口、准备页失败底栏新增「诊断与反馈」并注册 `Ctrl+K` 快捷命令；
  - 脱敏诊断包升级至 `schema=2`，内嵌机器可读 `manifest.json` 索引便于维护者免下载定位失败堆栈；同步全面升级仓库 GitHub Issue 模板与 `SUPPORT.md`。

## 4.2.1 — 2026-12-26

### 热修更新（v4.0.0–v4.2.0 用户可在应用内一键增量热更，约 4 MB）
- **修复「带参数」导出 SVP 工程在部分歌曲下报错退出（`phase=exports` 失败）**：
  - 修复 4.2.0 默认「可手修（`editable`）」曲线拟合将弱幅度有效通道（如清晰干声的发声强度 `voicing`）压成水平直线、进而触发导出完整性校验失败的问题；
  - 新增幅度自适应容差、非平坦显著极值保护与休止肩点预算保护，避免稀疏和声轨等高休止场景挤占拟合配额；同步将 SV2 `mouthOpening` 纳入 `editable` 稀疏拟合（曲线点数压降约 25 倍）并统一输出整型 blick 坐标。
- **修复一键诊断包漏收 4.2.0 新任务失败日志**：
  - 修正诊断采集器错读 `vwa-project.json` 的拼写问题，改为优先读取 `project.vwa.json`（兼容旧版 `status.json`），确保失败状态与 `exports.log` 等报错堆栈完整进入诊断压缩包。
- **修复「准备方案」弹窗点击「应用此方案」报错且弹窗不关闭**：
  - 修复 `PreparationPage.qml` 在 `Repeater` 卡片触发数据刷新后引用已销毁委托上下文导致的 `ReferenceError: recommendationDialog is not defined`。
- **发布镜像同步加固**：
  - 同步并校验 ModelScope 镜像仓库根目录与 `channels/` 双路径 `channels.json`，防止旧缓存节点读取过期清单。

## 4.2.0 — 2026-12-26

### 正式版亮点与核心改进（v4.0.0–v4.1.0 及 v4.2.0-beta.1 用户可在应用内一键增量热更，约 4 MB）

#### 1. 白盒人声中枢转型（对应 ADR-0007）
- **共享声学底座、权威三档分句与「已有工程注入原唱」**：
  - 将 `chorus_score_match`、`chorus_analysis` 与 `chorus_precision` 的通用声学/谱面匹配原语下沉至零耦合 `src/vwa/analysis/`（`score_matching.py`、`vocal_structure.py`、`phrase_segmenter.py`、`vocal_render_diff.py`），严守核心域零反向导入 `vwa.chorus`；
  - 准备页升级顶部双模式 Tab（**`从音频扒谱`** / **`已有工程注入原唱`**），填词框完整保留标点与换行；`已有工程注入原唱` 在 100% 保留原有音符与歌词不动的前提下，自动对齐原唱干声并注入稀疏可手修白盒参数（全 6 宿主中位密度 3–6 点/音符，内置错配/超短音频置信度门控与能力协商回执）；
  - 权威三档分句器优先消费网易云 `YRC` 逐字时间戳 / `LRC` 时间戳 → 带标点歌词 → 声学换气谷兜底，经 776 音符真实中文长曲调优将多/少字边界漂移收敛至 `0` 音符，并支持 `nü/hái/ài` 声调拼音空格排版与 `br/rest` 过滤。
- **「校对与快速调教」三 Tab 重构、内嵌风格蒸馏与「成品质检」**：
  - 彻底移除旧全屏 `StyleWorkshop.qml`（-1,281 行），统一收拢为 **「核对与灌词 | 风格与导出 | 成品质检」** 三一级 Tab 与全新空状态启动引导页；清扫全仓旧别名、错页跳转与残留前朝命名；
  - **核对与灌词**：拼音工程自动按空格排版，灌词抽屉默认提供 **「挂汉字对照」**（双行展示汉字与空格拼音而不改动工程音符拼音）；无原唱干声时自动切为柔和轻钢琴兜底试听（绝不做变调试听）；核对修正统一切入无损 `ScoreEditEngine` 字段级显式锁，根治点击「改为建议音高」与「导出工程」静默无反应，VOCALOID 弯音超限自动抬高 PBS，ACEP 跨目录导出支持弹窗「一键改存到原工程目录」；
  - **风格与导出**：上方为自动纵向放大的只读白盒曲线预览台（应用卡片 0ms 即时刷新，`手绘微调` 默认收起按需开启），左侧支持多选乐句复选框 + `全选 / 反选 / 仅当前` 批量套用多风格与原地内嵌批量蒸馏风格卡（`TuningInlineDistillCard.qml`，并修复 VSQX 尾部敏感度重置锁死蒸馏读取问题）；
  - **成品质检（Tab 3）**：导入外部编辑器渲染干声对比原唱干声，自动校准全局时间偏移、匹配响度、识别 ±12 半音移调与逐句/逐字偏差，提供响度匹配 A/B 对比试听与结合目标宿主原生通道（`pitchDelta` / `pitd` / `PIT` / `pitchBend`）的拟人实操建议；经 367s 全曲调优峰值内存由 2.76 GB 压降至 548 MB（-80%）。

#### 2. 白盒声学 MCP 闭环与 `vwa-mcp 4.3.2`
- 严守稳定 10 工具表面，在 `song_ops` 扩展至 **25 项歌曲动作**：上线 `inspect_phrases`、`arrange_phrase_styles`、`distill_style_card`、`inject_reference_to_score`、`diff_rendered_vocal`、`audit_score`（一键估调式、识别稀疏副轨/幽灵碎音/音高跳变/歌词异常与曲线密度并给出 `ready_operations`）与 **`finalize_host_project`**（校验声库绑定含默认占位识别、音频引用便携性、静音伴奏轨、曲线密度与高危待核对项核销，支持同格式与跨格式转换便携打包）；
- 支持 `inspect_tuning` `compact` 分页、秒单位音符编辑、`decimate_curve` 真正稀疏化、参考分析缓存、跨树 `VWA_DESKTOP_ROOT` 自动绑定、4× 真峰值限幅器与 `NaN` 防护；移除设置页废弃的 `mcp_live_bridge` 占位开关；
- 通过 GitHub Actions OIDC 免密钥发布跨平台纯 Python 瘦包 **`vwa-mcp 4.3.2`**（支持 `uvx vwa-mcp`）至 PyPI 与官方 MCP Registry（`io.github.Transilent/vwa-mcp`），并补齐跨平台全模块隔离导入校验。

#### 3. 扒谱提速与精度调优、N 轨导入与性能大跃升（特别致谢 `@茉茶旷世奇才`）
- **冷启动、切页与内存架构优化**：混音 EQ 频响改用纯 NumPy 解析式彻底移出主线程 `scipy`（混音冷切提速 **3.3 倍**，`2,103 ms → 639 ms`）；对 `TuningPage`/`MixdownPage`/`PreparationPage`/`Main.qml` 隐藏浮层做按需 `Loader` 拆分并落实首屏零 `numpy` 与 OpenBLAS 限流，全 9 页访问后 Commit 虚拟内存直降 **81.5%**（`1.85 GB → 341 MB`）、RSS 物理内存直降 **34.9%**；
- **GAME 默认 8 步 + 模式自适应解码阈值 + 保守 RMVPE 精修**：经多语种金标与真实中文干声消融验证，默认扒谱步数由 16 优化为 8（提速约 41% 且起音/尾音精度提升）；无歌词模式自适应阈值 + 保守释放尾音裁剪与同音高重起音检测；
- **任意 N 轨干声导入与带状 DP 歌词对照/原位翻填**：准备页「使用已有分轨」支持动态添加多条人声干声 WAV 并按重叠音程自动标注主唱/上下和声/八度/叠唱；调音页灌词支持「原位填词」与「带状 DP 汉字↔拼音逐字对照 / 一键修错字 / 导出 CSV」。

#### 4. 全仓交互、弹窗、文件锁、迁移与交付回流根治
- **单轨与准备/历史页体验根治**：单轨模式自动屏蔽「和声精修」且单轨预设完整保留 `duality` 分轨器；恢复准备页完成后改参的「以当前设置重新准备」主按钮，修复切源误重跑旧歌与批量队列模式阻塞；底栏收敛为严格单行并修复 `Loader` 内层边距 12px 错位；重整历史工程页层级并折叠精简参数写入摘要；
- **弹窗、通知、文件锁与安全退出根治**：`UiToastStack` 抬升至 `Overlay.overlay`（`z: 10000`）彻底解决模态窗遮挡 Toast；清理/重命名/选帧弹窗补齐行内报错与「跳过占用项」；消除 `_start_task_mutation` 遗留绿色常驻提示条、空闲已访问页面锁死删除、`QFileSystemWatcher` 目录句柄泄漏及 `safeSaveAndClose()` 吞掉子面板落盘失败；修通 Chorus `Ctrl+S` 无参快捷键与 `RecoveryBanner` 懒加载崩溃恢复及丢弃确认；
- **升级迁移、JIZURA 回流与 TuneLab 环境隔离**：修复 Velopack 首次升级迁移清空老版本 `jobs/` 历史工程登记、`updater.pending_update()` 错读 `APP_ROOT`、JIZURA 动态歌词 PV 跨线程回流被 Qt 丢弃、以及 `project_io.library()` 进程内污染 `APPDATA`/`LOCALAPPDATA` 影响 TuneLab 启动的问题。

## 4.1.0 — 2026-12-21

### 正式版亮点与核心改进（4.0.0–4.0.5 用户可在应用内一键无痛热更，约 3.8 MB）
- **和声分离可靠性全面升级（不可变检查点 + 4 档策略 + 15 秒对比试听）**：
  - 分离中间结果改用按完整权重哈希绑定的不可变阶段缓存，切换后处理策略或重复导出不再原地覆盖已有分离结果，0 模型重算；
  - 解除强制串音修复绑定，开放 **原始分离 / 轻度串音修复 / 强化串音修复 / 保留齐唱** 四档可选策略，并将「音频串音修复」与「MIDI 共享音符抑制」拆为独立开关；
  - 新增 **15 秒响度匹配片段对比试听**，可直接在同一音量下对比主唱、和声与原始分离效果；
  - 重构为声明式 ONNX 隔离分离架构（有界滚动 OLA 控内存、许可证门禁），并新增强制逐块非有限值检测与 `auto` 模式单块自动 CPU 回退；顺手修复自动换气检测（`detect_breaths`）漏传 RMVPE 与立体声功率聚合问题。
- **跨软件互通与工作区精简**：
  - **调音页支持 `commonnote` 开放剪贴板 JSON**：一键复制/粘贴音符到支持该协议的编辑器，支持一步撤销/重做（同步修复撤销粘贴音符时的选区索引异常）；
  - **混音页支持导出 REAPER `.rpp` 多轨工程**：保留原始 WAV 相对路径、音量、声像与时间偏移，便于交接给专业 DAW 深化混音；
  - **人声修音（Chorus）同仓解耦与按需隐藏**：仅使用虚拟歌手的用户可在 **设置 → 常规与外观** 随时隐藏修音入口；
  - **动态文字 PV（离线 JIZURA）接入统一组件管理器**：支持一键安装、完整性校验与干净卸载；同步修复干声解码定位便携版 FFmpeg 的路径问题。
- **日常易用性与术语大改版**：
  - 准备页按已选软件动态展示并筛选音高/唱腔参数（改用「不带音高线 / 带音高线 / 带音高和参数」直观表述），并整理常用 6 格式与更多格式分组；
  - 精简混音台常用预设与进阶细节层次、收敛灌词切分模式、按软件分组工程互转格式，并全面更新中/英/日三语词库与全仓文档。
- **更新器可靠性与状态一致性修复（特别致谢 `@耀光听雪`）**：
  - 安装应用内热更或运行库补丁后自动执行基础健康校验（必选入口、文件哈希、版本标识与核心脚本语法），异常时自动回滚至更新前版本，并将底层机器错误码与三语界面文案解耦；
  - 修复已装最新版时仍错误展示「下载更新」按钮、重复点击「立即重启并安装」死循环及重启后误报「上次更新未完成」的问题，升级后自动清理旧版残留缓存与误报回执。

## 4.0.5 — 2026-12-20

### 增量热更功能与修复（4.0.0–4.0.4 用户可在应用内一键无痛热更）
- **修复 VSQX 干声破音、音尾截断与密集曲线显示问题**：
  - 合并相邻连音与 `-` 滑音的参考动态区间，消除音符边界回弹 `DYN=64` 造成的锯齿尖刺与高音破音感，并将句尾柔化释放；
  - 修复重复对已调音 VSQX 调音时 `DYN` 被压到 `0`（静音）的问题，并对 `DYN`/`BRE` 控制点做稀疏化与去重，显著缩小导出文件体积；
  - 允许在调音页直接修改 VSQX 连音符（`-`）的音高，并用 GPU 分批渲染密集曲线，避免长工程顶点溢出。
- **修复 B 站下载封面超时与本地歌词识别（ASR）超时恢复**：
  - B 站视频信息与封面请求绕过系统代理并自动重试；封面下载超时时不再作废已提取的完整音频，可继续准备并在交付阶段补拉封面；
  - 放宽本地 Qwen3-ASR 隔离推理超时并提前释放显存，识别超时后给出明确恢复指引并在 GPU 模式下自动切换 CPU 续跑当前声部，不再误判为网络错误。
- **人声修音工作台升级（周期同步引擎、备选录音匹配与录音修复）**：
  - 新增实验性「周期同步」轻量修音引擎（适合 ±2 半音内的精细修音，大跨度自动交给 Signalsmith 保持音色自然）；
  - 工作台新增「智能匹配备选录音」与选区录音修复（削波峰值重建、扑麦低频减弱），并同步开放 CLI / MCP 精细修音操作接口。
- **使用指引与本机诊断整合优化**：
  - 顶部新增常驻「本机诊断」入口，统一为一键导出脱敏诊断包与复制本地 AI 排障提示，内置对应界面按钮的新手引导与完整使用指南。

## 4.0.4 — 2026-12-18

### 增量热更功能与修复（4.0.0 / 4.0.1 / 4.0.2 / 4.0.3 用户可在应用内一键无痛热更）
- **新增 TuneLab 生态初步兼容（Phase 1，零新增运行库）**：
  - 支持 **`.tlpx`**（TuneLab 默认 CBOR v1）与 **`.tlp`**（旧版 JSON）在格式互转、准备页导出（新增 `TLPX` 格式选项）与交付页 PV 歌词轴提取中的完整读写；
  - 准备页新增 **「发送到 TuneLab」** 按钮：优先通过 `TuneLab.Cli.exe` 附加至运行中的 TuneLab 实例（存在未保存工程时安全提示而不强制覆盖），未运行时自动拉起 `TuneLab.exe`；若产物尚非 `.tlpx`/`.tlp` 则自动转换生成 `voices.tlpx`。
- **调音页批量灌词与导出体验优化**：
  - 新增 **「中文拼音（无声调）」** 批量填词模式（基于内置 `pypinyin`，支持 `ü→v` 与词组多音字消歧，便于导入 VOCALOID 编辑器）；
  - 仅修改歌词或发音时跳过参考音高重绑，并对 VOCALOID 默认 `PBS` 部件中超出范围的音高异常点做安全限幅，避免灌词后导出报错；
  - 准备页新增 **「直接打开目录」** 入口，并明确校对列表为可选步骤而非导出前置阻塞。
- **修复 VSQX / VPR 导出兼容性问题**：
  - 修复 VOCALOID4 打开 VWA 插入/拆分音符后的 `.vsqx` 时因空 `<nStyle/>` 触发校验失败的问题，改为写入完整 9 项默认 `<nStyle>`/`<noteStyle>` 属性；
  - 优化 `.vpr` / `.vprx` 导出清洗：去重限幅并过滤孤立尖刺、将 `PBS` 切换移入 `PIT==0` 位置、在静音间隙补齐 4 步柔入/柔出斜坡、对激活音高段禁用 `singingSkill`，并为部件尾部增加 `+1920` ticks 余量以改善音尾仓促截断与破音听感。
- **发布链路加固**：`release_orchestrator.py` 在双阶段魔搭镜像完成后自动将 `channels.json` 的镜像基址锁定至 `rev_meta`，防止重传 tag 时旧客户端拉取到过期 `release-assets.json`。

## 4.0.3 — 2026-12-16

### 增量热更功能与修复（4.0.0 / 4.0.1 / 4.0.2 用户可在应用内一键无痛热更）
- **交付页新增「PV 快速制作」工作流（三模式切换）**：
  - **动态文字 PV（JIZURA v0.14.0 离线工作台）**：内置本地离线桥接与魔搭镜像按需组件（约 3.2 MB，MIT），自动从全 14+ 种 VWA 工程格式（`.svp` / `.ustx` / `.vpr` / `.vprx` / `.vsqx` / `.acep` / `.ufdata` / `.ust` / `.svip` / `.svip3` / `.ccs` / `.ds` / `.dspx` / `.musicxml` / `.mxl` / `.mid`）及 `.lrc` / `.srt` / `.vtt` / `.csv` 提取精准歌词轴与间奏标记，打开工作台自动预载音频、歌词与封面，导出的 MP4 自动回流交付页。
  - **曲绘一图流 PV（GPU 硬件加速）**：支持 16:9 横屏与 9:16 竖屏模糊底图无黑边铺满、叠加 `.ass` 歌词字幕、底部律动波形与缓慢推进运镜，自动调用 `NVENC / AMF / QSV` 硬件编码并安全回退 `libx264`。
- **调音页升级 SV 风格「一键灌词」**：批量上限提升至 4096 音符，支持未选音符自动整轨、单选向后顺填、多选局部填充，新增「重复填充」「按字符隔开」与实时预览，词数多于或少于音符数时不再阻断确认。
- **混音页升级 ±30 秒多源自动对齐**：全新 `mixdown_align` 支持同工程参考干声包络对齐与干声/伴奏 12 维中心化色度 + 频谱通量融合对齐（5 ms 局部起音精修与严格置信度门限），并将手动对齐滑杆扩展至 ±5000 ms。
- **重构 SV2 开口度（`mouthOpening`）原唱参考**：基于纯 F1 开口度比与质心、音区基线、元音偏置及高音柔衰减建模，改用原生三次样条（`cubic`）稀疏控制点输出，彻底消除锯齿抖动与反相抽搐。
- **强化安装器数据安全保护（`VWA-Setup-4.0.3-x64.exe`）**：拒绝将包含非 VWA 文件的父级目录识别为原地升级目标，增加目录实时红色警告、两层嵌套旧安装提示与旧主体清理安全兜底，全面保护用户个人文件。

## 4.0.2 — 2026-12-14

### 增量热更修复（4.0.0 / 4.0.1 用户可在应用内一键无痛热更）
- **修复 `Qwen3-ASR 1.7B` 点击「校验完整性」误报 `'int' object has no attribute 'get'`**：修复 `task_actions_service` 与 `component_operations.verification_summary` 未兼容整数进度字段的问题，避免模型实际已完整通过 SHA-256 校验却在展示结果时报错变红。
- **修复「高质三轨（`duality_karaoke`）」勾选「独立主唱精修」触发 `ValueError` 阻断**：前端隐藏该模型下不适用的选项，并在 `preparation_commands` 与 `pipeline` 中对旧配置残留的 `independent` 自动安全归一为 `cascade`。
- **升级轻量小包发版与 `VWA-Setup-4.0.2-x64.exe` 叠加安装能力**：支持基准包 + 3.5 MB 热更包自动校验叠加安装，大幅缩短小版本更新耗时与流量。

## 4.0.1 — 2026-12-14

### 增量热更修复（4.0.0 用户可在应用内一键无痛热更）
- **修复纯 CPU / 核显双轨扒谱和声崩溃（`KeyError: 'encoder'`）**：移除 `transcription_quality` 对全局缓存 `GAME` 单例误调用 `model.shutdown()` 的隐患，并增加僵尸缓存自愈保护，彻底修复主唱完成后和声阶段复用到已清空会话崩溃的问题。
- **修复 AMD / Intel 显卡算力误显示为 `CPU`**：移除 `shellStatus.accelerator` 仅识别 NVIDIA CUDA 的硬编码，通过轻量级 DXGI 探测准确显示 `AMD / Intel / NVIDIA WebGPU / DirectML` 状态与显卡型号，设置页切换显卡后端或安装 WebGPU 运行库后即时刷新；并将「AMD WebGPU」选项统一为「WebGPU（跨品牌显卡）」。
- **修复「改用 CPU 重试」推倒已完成 GPU 分离的问题**：当分离阶段已完成、仅扒谱或后续阶段失败时，点击「改用 CPU 重试」只切换 `midi_device` 为 CPU，完整保留已完成的分离与去混响缓存。
- **完善诊断包与界面细节**：`诊断包.zip` 自动附带最近失败任务的严格脱敏 Traceback 与阶段日志（绝不包含歌词、歌名或本机路径）；修复 `ComponentsPage` 等 4 处 QML `undefined -> bool` 警告。

## 4.0.0 — 2026-12-13

### 正式版（GA）里程碑亮点
- **纯 MIT C++17 原生 5 槽混音核（彻底告别 GPL 外部依赖）**：
  - 内置自研 `vwa_mixdown_core.dll`（纯 MIT 许可），原生实现去齿音、4 段 EQ、门限、压缩、混响与真峰值限幅（实时处理性能 **25x+**），完全移除 GPL Pedalboard 与 LGPL `vwa_limiter.dll`，并在 DLL 不可用时自动安全回退科学处理路径。
- **新一代人声分离、联合音高与去混响管线**：
  - 引入 **Mel-Band RoFormer Duality+KARA2** 三轨高精度分离（Apache-2.0，跨厂商 ONNX WebGPU / CPU 自动回退，显存不足或 TDR 推理中断时自动切换 CPU 续跑）；
  - 引入 **SwiftF0 + RMVPE** 联合音高分析与反常尖刺抑制，修复多轨音高下陷、强平与跳变；
  - 引入非破坏性的 **FoxJoy Reverb_HQ** 分析专用去混响（仅作用于分析临时轨，绝不改动交付干声）；
  - 准备工作流正式支持**粤语**识别与中／粤／英统一识别包，并整合「准备方案」推荐体系。
- **Studio A + Liquid Glass 原生桌面体验（Qt 6.10.3）**：
  - 适配 `CNDY1390/liquid-glass-surfaces` 与 `Kyant0/AndroidLiquidGlass` 的 Qt Quick 6 液态玻璃材质与弹簧动力学（支持纯软件渲染自动关闭 GPU 特效、休眠页面自动释放 FBO、消除 Toast 60fps 离屏抓帧开销）；
  - 完善原生 `Win32FramelessHost`、全编辑器 `QUndoStack`、8 领域模块化中／英／日三语（修复全部 CJK 泄露与缺失键）。
- **统一安装与维护助手（`VWA-Setup-4.0.0-x64.exe`）与瘦身发行体系**：
  - 提供 **Core 轻量版**（单文件 ZIP）+ **Full 完整版**（分卷 ZIP）+ **`VWA-Setup-4.0.0-x64.exe`**，精简超过 150 MiB 未使用的运行库依赖（`pyopenjtalk`、`pythonwin`、`pip/setuptools/wheel` 及 11 个无引用 `llama` DLL）；
  - 修复 v3.0.0 → v4.0.0 原地升级配置保留（完整保留旧版 `output_directory`、外观与 `qwen3asr_dml/bin` 运行库）、升级事务双轨回滚保护与 `VWA-Setup` 权限拒绝兜底；
  - 所有核心修复包（含全新 `qwen_runtime` 24 MiB 补全包）、FoxJoy 去混响及 UVR MDX 模型均锁定不可变提交哈希镜像至 `Transilent/vwa-release-mirror`。
- **关键稳定性、多格式与 ACE Studio 桥接修复**：
  - 接入 **ACE Studio CLI 音高桥接**（致谢 `@reqiqiu111`）并修复参数注入、`-` 开头轨名、JSON 响应解析与 ACEP2 `pointsVUV` 锚点静默处理；
  - 修复 SV1/SV2 多变速曲时间轴归一化、SV2 `pitchControls` 跨音符伪连线、ACEP2 空轨导出与静态图视频对齐预览；
  - 修复 0 字节损坏 `VWA.lock` 自愈、扩展路径 `\\?\` 展示泄露、图形回退循环、`updates.channel` 保存覆盖、设置页环境诊断一键复制与诊断文本全路径／令牌脱敏。

## 4.0.0-beta.5 — 2026-12-12

### 本轮重点改动（内测版）
- **后端现代化全面收口与 ACE Studio 桥接上线**：完成 Wave 2–4 后端架构重构（`Win32JobObject` 进程树托管、双代 `.bak` 持久化、SQLite WAL 预设索引、安全 `lxml` XML 引擎、纯 MIT `vwa_mixdown_core.dll` 切换与混音台频谱／控件修复），合入 `@reqiqiu111` 的 ACE Studio CLI 音高桥接 PR #42。
- **新一代分离／音高／组件管理与液态玻璃体验落地**：集成 Mel-Band RoFormer Duality+KARA2、SwiftF0 联合音高去尖刺、FoxJoy 分析去混响、按语言／能力分类的一键下齐组件页、整合准备方案弹窗与 Qt Quick 6 液态玻璃界面微调。
- **DSH 全链路真实素材端到端验收修复**：完成覆盖全部核心工作流与按钮组合的端到端验收并合入针对性修复，合并清理开发分支准备正式版收口。

## 4.0.0-beta.4 — 2026-12-08

### 本轮重点改动（内测版）
- 开放准备工作流粤语支持，修复 beta.2 → beta.3「查看更新」弹窗无响应问题，并落地 Wave 2A 基础设施加固（含更新清单与目录结构边界修复）。

## 4.0.0-beta.3 — 2026-12-05

### 本轮重点改动（内测版，需要完整 Core 覆盖升级）
- **自动测速（Auto-BPM）、干声体检与调音页交互式音符核对**：
  - 准备工作流内置纯 NumPy/SciPy 自动 BPM 估计与干声清晰度/混响体检，并在结果页与准备完成栏集中呈现；
  - 准备完成后底部完成栏直接展示待核对数量并提供醒目黄底入口（`待核对 N 处 · 去检查 →`），一键直达调音页并自动展开核对侧栏，调音页顶部 `检查（N）` 按钮同样以黄底高亮提示；
  - 调音页提供类修音工作台风格的原地核对清单（6 类高优先错误 + 3 类次要提示），支持 `SVP` / `USTX` / `ACEP` / `VPR` / `VSQX3/4` 五格式原子级删除、合并、拆分、补音与改词，支持 ±1.5s 原唱干声/原曲片段试听，修改结构后基于缓存 RMVPE/WORLD 特征干净重绑参考曲线（不可变 `exports/base/` 底稿始终保留）。
- **原唱参考模仿引擎（P0 + Stage 2）与 WORLD 内置升格**：
  - 升级声学参考引擎（缓存 RMVPE F0 驱动 WORLD CheapTrick/D4C、±5 半音连续音高门控、去共振峰声门张力、ITU-R BS.1770-5 K 加权响度、音素净化、音准稳定与假声通道），全覆盖 `SVP` / `USTX` / `ACEP` / `VPR` / `VSQX` 多格式参考表达；
  - PyWORLD 0.3.5 升格为内置必需核心分析组件，准备页提供三档参考表达（仅音符 / 仅音高 / 完整原唱参考）与一键收藏原唱风格，与调音页、风格工坊打通统一交互架构。
- **Studio A + Glass B 界面重构与 5 轮运行时性能优化**：
  - 全工作台升级无边框统一顶栏、聚焦模式、迷你传输岛、阶段速览、分组快捷命令与磨砂玻璃层次；
  - 钢琴卷帘与修音/混音音频曲线切换至 C++ `QQuickPaintedItem` 硬件渲染管线与纯 NumPy PCHIP 画笔，交互拖拽达 53–64 FPS，多页面往返内存增长降低 86%。
- **三卡片响应式准备推荐与零拷贝原地覆盖升级**：
  - 准备页重设计三卡片响应式推荐（自动识别已安装的 BS-RoFormer 与语言同步）；
  - `VWA-Setup-4.0.0-beta.3-x64.exe` 新增零拷贝原地覆盖升级与事务级回滚保护，保留 `jobs/`、`config.json`、`user-presets/`、`cache/accounts/` 与已下载模型；
  - 修复 VPR/VPRX 导出伴奏 WAV 位深兼容问题（自动生成 44.1 kHz 16-bit PCM 伴奏）并大幅精简 `exports/receipts.json` 体积。

## 4.0.0-beta.2 — 2026-12-03

### 本轮重点改动（内测版）
- 修复 3.0.0→4.0.0 迁移、组件下载校验、VSQX4 延音导出与设置页更新提示边界，补充多格式保真与交接测试。

## 4.0.0-beta.1 — 2026-12-01

### 本轮重点改动（内测版）
- **4.0 架构与统一工程/工作台**：规范 `src/vwa/` 源码树与 `Core` 轻量发布体系（本次 beta.1 的 `Core` 包已内置 4.0 新增的 `kashi-g2p-onnx` 与 `tifa-1.0-onnx` 模型，3.0.0 老用户迁移旧模型后即可零缺失体验全部功能）。
- **统一安装与维护助手（`VWA-Setup.exe`）**：将在线引导安装器与跨版本数据迁移器合二为一，支持在线安装/应急覆盖更新与离线数据/全 6 组模型权重迁移（安全复制与同盘快速移动、不覆盖新版已有文件）。
- **双渠道分流更新（内测版 / 正式版）**：设置页支持在“正式版”与“内测版”之间按需切换，采用自然毕业向前升级策略（不降级破坏本地工程），后续 `beta.2` 及 `4.0.0` 正式版均可直接在应用内增量热更。
- **准备工作流安全暂停与自定义任务目录**：分离与导出阶段支持中途安全暂停并保留中间步骤断点续跑；设置页支持登记并校验自定义任务存放目录。
- **滑块精确数值编辑与桌面交互打磨**：`UiSlider` 支持点击数值原地输入（兼容 `%`、`dB`、声像格式）与 `Shift`/`Alt` 滚轮微调；修复音符详情复位与桌面基础交互边界。
- **格式互转与多格式调音音高保留**：补齐主流工程格式互转与多格式调音链路测试，优先保留音高曲线与表情参数；加固 DirectML/ONNX 推理与回退路径。

## 3.0.0 — 2026-11-28

### 主要新增功能
- **全新修音与合唱工作台（Chorus Workbench）**：支持多轨人声干声与 MIDI 对照修音、逐句复核与精准手绘音高、音节力度调节、Signalsmith Stretch 原生高保真连续变调（8 kHz tonality / 共振峰保留）、CAS 缓存与分轨干声交付。
- **独立工程格式安全互转页（Project Converter）**：支持 12 种歌声合成工程（SVP/SV2、USTX、VPR、VSQX、ACEP、UFData、MIDI 等）互转、轨拆分、回读体检与时间轴 LRC/SRT 歌词导出，绝不覆盖源文件。
- **简易混音升级至 16 轨原生实时音频引擎**：新增 WASAPI 音频设备枚举与热插拔自动重连、原生压限/输出 DLL、60fps FBO 波形与草稿崩溃恢复。
- **BS-RoFormer 双运行库共存与实验性 AMD WebGPU ONNX 后端**：
  - 原版 PyTorch BS-RoFormer 支持 GPU (CUDA) 与 CPU 独立共存与权重复用；
  - 新增默认不启用的独立实验组件 **BS-RoFormer ONNX（10s FP16 / 20s FP16）**（致谢 `@AU-ki`），隔离运行 `onnxruntime-webgpu 1.27.0`，针对 AMD 显卡按显存智能推荐档位，权重已镜像托管至主仓库。
- **组件页管理状态全面清晰化**：新增左侧“使用中”与详情页“当前已选用”标识、分档就绪标签、安装/校验按钮显式标明目标档位、实时进度条，并修复浅色主题胶囊对比度与窄屏折行问题。
- **全量 UX 与基础设施升级**：4 场景新手引导与 11 步非阻塞导览、全局快捷命令（`Ctrl+K`）与快捷键速查（`Ctrl+/`）、窗口级拖拽路由、任务栏进度、Toast 提示栈、Happy Eyeballs 镜像竞速、批量准备队列、SQLite 任务索引与 Windows MiniDump 捕获。

### 关键修复与兼容性
- 解除 Synthesizer V Studio 2 工程版本硬上限，支持 `version: 203+` 独立音符组读写，同时保留共享组与裁切组的只读保护。
- 为 Vocal2Midi v1/v2 的 RMVPE 推理新增 DirectML 显卡重置（`0x887A0005` 等）与中文系统 GBK 解码异常自动回退 CPU，并接入 `soxr` 快速重采样与 Qwen 显存复用。
- 准备页显卡选择器显示真实 GPU 名称与显存容量；修复 13 个 QML 文件窗口退出时的 `quickTranslation` 空指针隐患。
- **二跳全量更新与自动数据迁移器**：支持 v2.0.0 / v2.1.0、v1.0.0 / v1.1.0 及 v0.4.0 用户在应用内通过一跳桥接进入零依赖本地 Web UI 全量下载迁移器，校验下载 3.0.0 Full/JPN 分卷包后自动迁移 `jobs/`、`config.json`、`user-presets/`、`cache/accounts/` 与已下载的可选模型并启动新版本；同步新增 **零依赖单文件在线引导安装器（`VWA-Online-Installer-3.0.0-x64.exe`，支持中/英/日三语、深浅主题、Full/JPN 版本卡片自选、国内镜像竞速与多线程分片续传，覆盖升级无损保留用户数据）**，同时保留 Full / JPN 绿色便携版。
- **安全与运行库升级**：便携版 `runtime/python` 升级 `certifi 2026.10.18`、`urllib3 2.8.0`、`msgpack 1.2.3`、`pip 26.2`、`setuptools 84.1.0`，MCP 锁文件升级 `opentelemetry-api 1.45.2`，清零全部 10 条 Dependabot 安全告警；新增 CodeQL SAST、AST 安全反序列化守卫与 CI 卫生检查。

## 2.1.0 — 2026-11-20

- 在调音卷帘内改词、移动或缩放音符，并在参数轨用曲线笔、直线、节点和橡皮编辑音高。单轨检查器显示所选音符可写的原生参数。
- 新增 VSQX3／4、ACEP 和 UFData 调音支持。VPR、VSQX、USTX 与可写 ACEP 可逐轨应用参考人声，并另存为原格式。参数按工程能力提供，同格式匹配工程可沿用原曲线。
- 简易混音新增去齿音、歌声与伴奏波形对齐、A/B 响度匹配和独立混响返回。
- 准备工作流接入英文识别与 USTX 输出，网易云歌词入口恢复按歌名搜索。修正准备页格式选择保存问题 ([#3](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/3))。
- 模型与组件按实际下载地址提供加速源，下载、长任务和错误增加进度及本机诊断。新安装默认使用深色主题。
- 在应用内从正式 1.0.0、1.1.0 和 2.0.0 升级。普通版与 JPN 版均保留本地工程、设置和已安装模型。

## 2.0.0 — 2026-11-13

- Move the Windows desktop to a Qt Quick workbench with continuous preparation, tuning and mixing workflows. Add guided onboarding, startup update notices, and Settings and Support with QQ group 490619616.
- Add a piano-roll tuning workspace with track and lyric navigation, a draggable timeline overview, editable colored style regions, project-bound presets, and first-pass SV2, USTX, and VPR project workflows.
- Rebuild continuous mixing audition around a shared real-time audio session, including A/B playback, live meters, spectrum, gain reduction and reverb. Mix and export WAV files independently of a task.
- Share a versioned local preset library across preparation, mixing, tuning and style recipes. Imported presets are appended by default. Xiaohongshu export produces a local package for manual posting.

### Changes carried forward

- Connect portable mixing presets to capture, scoped before/after application and guarded one-step undo. Preserve current width and track templates by default, share the existing processing path, and append imported presets across all four kinds with an explicit independent-copy option.

- Add a versioned preset format and local library for preparation, mixing, tuning and declarative style recipes, with previewed imports, immutable exports, copies, local aliases/favorites, revision conflicts and explicit recovery. Settings exposes the manager and a shared CLI; applying library entries to processing controls remains a later stage.
- Include shared style, mixing, source, transaction and component modules in portable/update payloads, with a regression guard against missing runtime modules.
- Replace Xiaohongshu browser automation with verified local publication files, copy actions and manual posting. Require an explicit AI-content disclosure for new Xiaohongshu packages; Bilibili keeps its existing upload assistance.
- Hold the existing task lock while reusing a download and retain unverified source declarations when reprocessing local audio. Component installation and inference use the same lock while selecting and using the active runtime.
- Reject a review response if its sections were assembled from different artifact identities or the workflow revision changed during the read. Use stable desktop page IDs while retaining legacy numeric navigation, and keep video render controls locked from launch through completion.
- Centralize style discovery and expression-control boundaries across the GUI, MCP, drafts and calibration while preserving existing recipes, legacy IDs and parameter units. Explicit audio channel modes use separate feature-cache identities; legacy standard-mode caches remain reusable.
- Reuse the paired-output transaction for vocal-partition validation and rollback, retaining recovery sidecars until validation and receipt construction succeed.
- Distinguish quick optional-component metadata checks from explicit cancellable full-file verification, with progress and file-integrity results available from the component page and command line.
- Share source validation between desktop preparation and MCP. Unsupported Bilibili subpage selectors now produce an explicit error instead of silently selecting the default page.
- Bind style results to the current project generation, preserve source and default media context when cloning workflows, and retain archived lifecycle state on repeated close. Reject oversized JSON records before replacing readable state.
- Clear generated pitch scaffolding when explicitly rebuilding original F0, while retaining authored expression in ordinary style edits. Restore saved adapter and CPU-thread choices.
- Share effective EQ limits, sample-rate handling and positive vocal-bus gain-reduction semantics across audition, export and controls. Keep preview envelopes separate from export reports.
- Preserve new cancellation requests during startup, roll back paired separation outputs together, and fall back to usable LRC when a filtered YRC contains only credits.
- Align task-file and update interlocks, handle unavailable output drives, require complete MIDI handoff, restore publication snapshots without requiring the original task, and translate dynamic recovery messages through stable templates.
- Reclaim timed-out test process trees and report partial skips explicitly. Device playback, voicebank listening and release-package validation remain separate acceptance steps.

## 1.1.0 — 2026-11-01

### Added

- Add a standalone Simple Mixing workflow for up to three rendered vocal WAVs and one accompaniment. Tracks have level, pan and mute/solo controls; vocal tracks also have timing and reverb sends. Shared vocal-bus EQ, compression, reverb and presets are listening starting points, and source files are not overwritten.
- Add continuous segmented A/B audition with playback across segment boundaries and automatic preview refresh after parameter changes when possible. If an audio output device fails, VWA retries once with the compatible internal player; if playback still cannot start, it offers the current segment in the system player. Levels are sample peaks and gain reduction is estimated.
- Add time-region tuning and style autosave, three experimental singing styles, and an independent experimental Chinese-opera technique. These produce editable project drafts and require synthesis and audition with the target voicebank.
- Add an optional MCP technical preview with 12 typed top-level tools for preparation, evidence review, decisions, execution, recovery and delivery. Setup uses a separate environment; the desktop application can be used without MCP.

### Packaging and upgrades

- The 1.1.0 full portable package is the clean-install route for all users, including new users and users on any older version.
- Provide the verified 1.0.0 update route. Direct updates from 0.4.0 and 0.4.1 are not provided in this release.
- Preserve the JPN variant when updating from 1.0.0: do not force omitted Chinese weights to download, and keep any models the user installed later.
- Manual listening on representative full songs and audio devices remains to be completed.

## 1.0.0 — 2026-10-23

- Separate preparation, tuning, optional video assembly and publication workflows, with a task library shared by workflow inputs.
- Refresh the VWA desktop interface, stage progress and functional guidance.
- Add Chinese, Japanese and English interface preferences, effective on the next launch. Lyric recognition remains Chinese/Japanese.
- Support fine-grained expression strength, optional original Chinese model installation and additional public download routes.

## 0.4.1 — 2026-10-14

### Fixed

- Honor the pitch-curve switch in all three project formats, including native intermediate projects. With pitch disabled, omit explicit curves and flat tuning presets while retaining notes, lyrics and accompaniment. Switching the option invalidates the project cache.
- Respect the maximum audio slice length when merging tiny vocal fragments, including intervening silence. Retain fragments that cannot fit, with their original timestamps. Apply the correction to both extraction backends.
- Surface the underlying subprocess exception and localized DirectML device-reset codes instead of only the exit-code summary. Normal provider-selection logs no longer classify unrelated failures as GPU errors.
- Preserve the selected download source after restarting into the upgrade window. Both upgrade stages support GitProxy, source fallback, resume and SHA-256 verification.
- Write command-line startup diagnostics to `diagnostics.log`, avoiding a log-file conflict with an already running desktop window.

### Updating

- Provide separate compatible upgrade paths for v0.3.1 and v0.4.0. Existing models, settings, tasks, sign-in profiles and optional components are retained.
- Publish update archives only. New installations can use the v0.4.0 portable package, then update through Settings/updates.

## 0.4.0 — 2026-10-13

- Support verified in-place online upgrades from v0.3.0/v0.3.1 using a compatible bootstrap and a small runtime delta; retain models, tasks and sign-in state.

- Rename the main pages to Tuning workflow and Publishing workflow, keeping them together in the sidebar.
- Guide publication through four full-page steps with larger cover previews, visible platform drafts/account controls and a fixed final action.
- Check required inputs before advancing, clear stale cover previews and show platform-specific status.
- Recheck publication prerequisites when navigating by step number; recover from missing source tasks and show clear restoration errors.
- Disable project formats, pitch-curve and accompaniment options when project export is off, preserving selections for re-enabling.
- Enlarge workflow controls and use opaque light/dark color themes with a restrained green accent and standard system window controls.
- Move per-engine devices to the tuning toolbar while preserving preset settings.

- Use Vocal2Midi 2.0 for new GUI tasks without a backend selector.
- Separate reference calibration into NetEase/local sources, with NetEase lyrics applied to the lead vocal.
- Split subtitle matching into NetEase timelines and MIDI lyric tracks; remove untimed text estimation.

- Merge workflow editing and music processing into compact expandable cards; embed subtitles and move cache management into settings.
- Add dark/light themes and reusable processing/export presets.
- Integrate the Vocal2Midi 2.0 application layer with existing Chinese/Japanese models and shared Python/FFmpeg.
- Add NetEase song/artist search, song links/IDs and lyric-file reference import.
- Export USTX, VSQX and SVP projects with pitch curves, plus WAV/FLAC/MP3/OGG stems.
- Add verified resumable parallel downloads with configurable connections and source fallback.
- License original assistant source under MIT and retain upstream notices.
- Deduplicate native ASR binaries; keep new core export libraries separate from the main runtime.
- Validate stage caches against their inputs and output hashes; repair damaged exports without regenerating intact formats.
- Retrieve publication metadata and original covers without downloading the full source video.
- Reduce intermediate audio allocations with block processing and shared decoding for multiple output codecs.
- Write resumable parallel downloads to one temporary file, avoiding duplicate range assembly.
- Reuse native inference sessions sequentially where appropriate while retaining per-voice isolation for Chinese GPU transcription.
- Add a DirectML adapter selector, optional CPU thread limits and feature-scoped dependency checks.
- Add pinned repair/download of the original Chinese ASR model; Japanese and notes-only transcription can run independently.
- Load task history asynchronously and protect custom task folders during cache cleanup.
- Fix cancellation leaving subprocesses running and concurrent JSON writes failing on Windows.
- Remove verified unused runtime files while preserving original model weights and component licenses.
- Preserve sub-10-tick note durations in native USTX exports, preventing artificial overlaps that stopped editor-project conversion.
- Surface Vocal2Midi 2.0 stage logs and live carriage-return progress updates instead of leaving the display at model loading.
- Avoid clipping compressed stem exports when float audio exceeds full scale; use shared peak attenuation, record the gain and preserve original WAV files.
- Preserve modified MIDI, project and encoded audio files in task backups before regenerating them; unchanged generated outputs do not create duplicates.


## 0.3.1 — 2026-10-11

### Fixed

- Use direct connections for Bilibili metadata, original covers and media downloads, independent of system and environment proxies.
- Apply the same direct connection policy to component downloads, program updates and runtime installation while retaining accelerated download sources.
- Use direct connections in the dedicated sign-in/upload browser.
- Clarify Bilibili connection failures and keep the existing task available for retry.

### Changed

- Check, download and apply program updates automatically at startup by default, displaying a ten-second restart countdown. Manual downloads require an explicit restart action.
- Postpone startup installation to the next launch once the user interacts with the assistant or an operation has begun; do not check periodically during use.
- Allow postponing installation or disabling automatic restart in Settings/updates.
- Save workflow preferences before applying an update and include the running version in startup diagnostics.

## 0.3.0 — 2026-10-11

- Add a draggable workflow canvas with validated execution connections, named presets and per-engine device selection.
- Let the processing page select saved workflows directly; synchronize preset choices and parameters across both pages.
- Replace two-click port wiring with proximity previews, snap-to-connect on drop and pull-apart disconnection.
- Expand task search, filtering, sorting, naming and deletion; show interrupted tasks and recorded settings.
- Show stage/subtask progress, elapsed time and download throughput; add actionable errors and CPU retry.
- Add asynchronous disk usage scans and confirmed cleanup of disposable caches and task temporary files.
- Add an offline LRC/TXT/CSV/MIDI lyric editor with SRT and WebVTT export and optional workflow subtitle output.
- Reduce the portable runtime inventory by 447 MB while retaining active model weights; default new full builds to ZIP level 6.

### Added

- A custom save directory for downloaded videos, audio and MIDI, with remembered task locations.
- Chinese MIDI lyric output in characters or pinyin, saved per task.
- Official and accelerated download routes with resume and SHA-256 verification.
- A Windows EXE launcher with an original application icon and no console window.
- Startup update checks, optional automatic downloads, and verified restart-to-install updates.
- Update rollback that preserves configuration, tasks, sign-in profiles and installed models.

### Changed

- Increased the default workspace to 1600 × 1000, with screen-size adaptation.
- Larger typography, translucent cards, gradient controls and animated hover highlights.
- Grouped diagnostic scripts in `tools/` and revised interface/help text.
- Revised English and Chinese documentation and release instructions.
- Set the Chinese application name to 术力口工作流助手.

## 0.2.0 — 2026-10-09

- Complete portable package with the redesigned workspace and optional BS-RoFormer installation.
- Retained Japanese ASR weights and alignment improvements.
- Simplified release attachments and portable runtime contents.

## 0.1.2 — 2026-10-08

- Japanese alignment fixes and MIDI import guidance.

## 0.1.1 — 2026-10-08

- Runtime installation for source checkouts.

## 0.1.0 — 2026-10-08

- Initial portable workflow release.
