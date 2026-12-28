# VWA 前端 UI 重塑计划（暗色液态玻璃 × 苹果风极简骨架体系）

> 制定日期：2026-12-27 ｜ 完工日期：2026-12-28（状态：**✅ Wave U0 – U4 全量落地**）  
> 视觉与光学参考：**[CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces)**（[glass.cndy.dev](https://glass.cndy.dev)，Apache-2.0，移植自 `Kyant0/Shapes` + `Kyant0/AndroidLiquidGlass`）  
> 主题基线：**暗色优先**（`ui.default_dark_theme_for_releases`），兼容亮色、`solid`、`reduceMotion` 与软件渲染降级。

### 落地收官量化对比（Wave U0 → U4）

| 指标 | 重塑前基线 | Wave U4 收官实测 | 架构守卫 |
| :--- | :---: | :---: | :--- |
| 阻塞模态弹窗（`UiDialog`） | 46 个（含 3 条 P0 叠弹窗） | **18 个**（-61%，0 叠弹窗） | `test_modal_ownership` + `ui.liquid_glass_redesign_guards` |
| 非阻塞液态浮层（`UiPopover` + `UiInspectorDrawer`） | 0 个 | **23 个**（13 Popover + 10 Drawer） | `test_modal_ownership` |
| 卡片套卡片（嵌套 `UiCard` / `UiGroupedSection`） | 18 处 | **0 处**（-100%） | `test_modal_ownership` |
| 巨型页面行数（`Main` / `Preparation` / `Tuning` / `Chorus` / `Mixdown`） | 3,351 / 2,456 / 1,839 / 1,473 / 1,090 | **1,204 / 413 / 557 / 479 / 359** | `test_page_scaffolds` |
| 全局右侧挤压栏（`ArtifactDrawer`） | 挤压 260–480px | **彻底移除**（并入 `SongHubPopover` + `StagePeekPopover`） | `test_modal_ownership` |
| 统一表面与 3 套页面骨架 | 3 份重复 bevel shader、0 套页面骨架 | **唯一 `UiSurface`（G2 Squircle + 3 份 `.qsb`）+ 3 套核心骨架覆盖 9/9 页面** | `test_shared_controls` + `test_page_scaffolds` |

---

## 1. 现状审计基线（`src/quick_ui` 实测数据）

审计范围：`src/quick_ui` 89 个 `.qml` 文件 / 31,406 行代码 + 2 套 GLSL 440 → `.qsb` 着色器。

1. **弹窗与遮罩过载（46 个业务模态弹窗）**
   - 全部 46 个业务模态弹窗均隐式启用全屏压暗（`dim`）；全仓并存 4 套不同浓度的黑幕（59% `modalScrim` / 82% 硬编码死黑 / 50% `chooserScrim` / Qt 默认）与 4 种 Footer 按钮栏写法。
   - 存在 **3 条明确同屏“弹窗叠弹窗 + 双重黑幕”链路**：`SettingsPresetLibrary.qml`（752×660 大弹窗内叠开 3 个子确认框）、`TuningStyleReferences.qml`（父弹窗叠开 `clipRange` 子弹窗）、`Main.qml` `userManualDialog` 未关闭自身直接叠开 0.82 浓黑幕的 `FeedbackDialog`。
   - 6 个业务模态框绕过 `UiDialog` 手写纯色背景；全局与页面快捷键缺少统一模态锁，任意弹窗开启时仍可叠开命令面板或切页遗留孤儿弹窗；`UiToastStack`（`z: 10000`）永远盖在模态框之上且窗内报错把 Toast 飘到窗外。
2. **界面视觉噪音过重**
   - 9 大页面存在 **155+ 处 ≥22 字常驻“说明书”文案**（`PreparationPage` 55 处、`ComponentsPage` 47 处硬编码百科、`DeliveryPage` 23 处），且大量与 `tooltips` 同义双写。
   - 全仓存在 **18 处卡片套卡片**（双/三层嵌套边框与双重 bevel shader 叠加，集中在 `PreparationPage`、`DeliveryPage`、`ProjectConvertPage`）。
   - 徽章堆砌（`ResultsPage` 左侧 90px 单卡最高塞入 5~6 个状态锚点；详情头连续两行重复黄色警示）；同一后台任务进度在顶栏/侧栏/活动岛/页内进度卡/页底 4~5 处重复播报。
3. **巨无霸 QML 与原子组件碎片化**
   - 前 9 个大文件合计 15,433 行，占全仓近 50%（`Main.qml` 3,351L、`PreparationPage.qml` 2,456L、`TuningPage.qml` 1,839L…）。
   - `VwaControls/`、根 `Ui*.qml`、`core/Ui*.qml` 三套目录边界混乱；`UiGlassSurface`/`UiCard`/`UiGroupedSection` 将同一份 Fresnel bevel shader **拷贝粘贴 3 份**；9/9 页面复制 46px 页头；因 `core/Ui*.qml` 强制 `required property QtObject theme` 且缺排版原子，全仓衍生出 **75+ 个局部 `component` 别名**与 **238 处硬编码字号**、**94 处硬编码圆角**。
4. **全局右侧产物栏（`ArtifactDrawer`）低使用率与交互割裂**
   - 左上角歌曲卡已写明 `产物 N 项` 却只能切歌，看文件需去右上角盲猜 `panel_right` 图标；产物在顶栏阶段快览、`ResultsPage`、底栏目录重复展示 4 遍；打开后横向挤压 260–480px，在 DAW 页直接形成“右检查器 + 右产物栏”双右侧栏挤压。
5. **液态玻璃落地零散且层级用反**
   - 仓库已移植 `liquid-glass-surfaces` 的 `liquid_glass_bevel.frag`、`liquid_glass_pill.frag` 与 `liquidGlassSpring.js`，但 `UiGlassSurface` 仅 6 个文件复用（6.8%），真正接入 `blurSource` 实时模糊的仅 4 处（弹窗/菜单/混音底栏均未接入）；反倒是底层静态内容卡挂了一堆 Fresnel 亮边；且几何仍为普通圆角矩形 `sdRR`，缺少 Apple 标志性的 **G2 连续曲率角（Squircle）**。

---

## 2. 围绕 `CNDY1390/liquid-glass-surfaces` 的 Qt 6 光学与架构规范

### 2.1 核心光学与运动机制 1:1 映射

| `liquid-glass-surfaces` 源码机制 | 原仓核心算法 / 参数 | VWA Qt 6 Quick 落地规范 |
| :--- | :--- | :--- |
| **G2 连续曲率角（Squircle）**<br>`src/geometry.ts` + `src/glass/shape.js` | `Kyant0/Shapes` 连续曲率圆角矩形（`extendedFraction = 2/3, arcFraction = 0.5`） | GLSL 440 中以解析 G2 连续角 SDF（`sdG2Box` / `gradG2Box`）替代普通 `sdRR`，任意缩放与 DPI 保持矢量锐利、零纹理重建开销 |
| **双背景采样 + 鲜活度折射**<br>`src/glass/renderer.js` (`uEnv` / `uEnvBlur`) | 模糊背景 `uEnvBlur` + 边缘透镜位移 `lensOffset(sd, grad, H, -A)` + **`vibrancy(..., 1.35~1.5)`** + 暗色微透底色 `rgba(18,18,18, 0.4 * frost)` | `Main.qml` 维护单一顶层共享 `shellBackdropProxy`（静止冻结 FBO，展开/滚动/拖拽按需 `live`），解决暗色玻璃发灰发脏 |
| **锐利高光芯 + 柔光晕边缘**<br>`src/glass/renderer.js` (`highlightBand`) | `max(core, halo)`：`0.5px` 锐利亮芯叠加指数柔晕 + 45° 定向 Fresnel + 按压 `interactiveGlow` | 升级 `liquid_glass_bevel.frag` 与新增 `liquid_glass_surface.frag`，取代笨重宽边框 |
| **7-tap 边缘光谱色散 + Lift-on-Press**<br>`src/glass/renderer.js` (`capturedSceneAt`) | 边缘折射带 7 波长色散（红橙黄绿青蓝紫）+ 按压微放大 `capturedContentScale`，文字中心保持 100% 锐利 | 升级 `liquid_glass_pill.frag`：仅 `depth < uLensH` 边缘带色散，按压 `uPress > 0` 平滑增强，静止克制、交互活起来 |
| **解析阻尼弹簧 + 速度拉伸**<br>`src/glass/springs.js` + `motion.js` | `position(1000,1.0)`、`scaleX(250,0.6)`、`scaleY(250,0.7)`、速度驱动 squash/stretch | 扩展 `core/liquidGlassSpring.js`，统一驱动分段器、侧栏导航胶囊、Switch、流水线药丸与悬浮底栏，静止自动停帧 |

### 2.2 四层视觉光学分层（严守内容沉静、浮层液态原则）

- **Layer 0 创作画布**：钢琴卷帘、音高曲线、波形、EQ 频谱 → 纯净曜石暗底 `#0E1015`（0 着色器开销）。
- **Layer 1 静态内容分组**：`UiGroupedSection`、`UiCard`、列表行、静态检查器 → `UiSurface(tier: "card" | "recessed")` 沉静哑光暗面 + 1px 极弱边界（**关闭 Fresnel bevel 与实时模糊，严禁卡片套卡片**）。
- **Layer 2 液态玻璃浮层**：`SongHubPopover`、`StagePeekPopover`、`SpotlightPalette`、`UiFloatingDock`、`ShellActivityIsland`、`UiPopover`、`UiMenu`、`UiInspectorDrawer`、`UiDialog` → `UiSurface(tier: "glass")`（G2 连续角 + `shellBackdropProxy` 折射模糊 + `core/halo` 高光 + 软阴影）。
- **Layer 3 触感液态微控件**：`UiSegmentedControl`、侧栏导航胶囊、`UiCheckBox` Switch、`UiSlider` 放大透镜、主胶囊按钮 → `liquid_glass_pill.frag.qsb`。

---

## 3. 全局右侧产物栏替代方案

- **彻底移除** `core/ArtifactDrawer.qml`、`Main.qml` 的 `drawerResizeSash` 与顶栏 `shellDrawerButton`。
- **能力无损并入 2 个零挤压液态玻璃浮层**：
  1. **`SongHubPopover`（升级左上歌曲卡浮层）**：顶部内嵌液态玻璃分段器切换 **`切换歌曲` \| `本曲文件 (N)`**（点击“产物 N 项”直接落入文件页签），保留拖出文件到外部 DAW、右键发送到下一阶段、底部 `+ 关联外部文件…` 与 `打开目录`。
  2. **`StagePeekPopover`（增强顶栏阶段快览）**：移除“在右侧产物栏展开全部”，改为可滚动浏览该阶段全部文件 + 支持拖出文件 + 悬浮一键发送/定位。
- **DAW 页内右侧检查器（`TuningPage` / `ChorusPage`）**：保留但改为**可一键折叠 / 上下文按需让位**；长文本与辅助工具（使用指南、处理日志、和声生成等）采用无挤压侧滑玻璃 Sheet `UiInspectorDrawer`。

---

## 4. 分期施工蓝图（Wave U0 – U4）

### Wave U0：Shader 编译链补齐 & Liquid Glass 光学引擎底座
- 在本机 `qt6-tools/PySide6/` 补齐 Qt 6 `qsb.exe` + `Qt6ShaderTools.dll`，新增着色器编译脚本（规划 `compile_shaders.py`）自动化 `.frag -> .frag.qsb` 构建。
- 升级 `tools/shaders/liquid_glass_bevel.frag`（G2 连续角 + `core/halo`）、新增 L2 浮层着色器（规划 `liquid_glass_surface.frag`，双背景折射 + `vibrancy`）、升级 `tools/shaders/liquid_glass_pill.frag`（G2 胶囊 + 7-tap 边缘色散 + 按压放大）。
- 重构唯一表面原语 `UiSurface`（4 档 `tier`），`UiCard`/`UiGroupedSection` 薄组合复用，删除 2 份重复 bevel 拷贝并退出重亮边。

### Wave U1：原子组件收敛 + 弹窗止血与全局唯一 `ModalHost`
- `core/Ui*.qml` 统一默认 `property QtObject theme: VwaTheme`，新增 `UiText`（6 档字阶）、合并 `UiNumberField`/`UiSpinBox`、清理 7 处裸 Qt 控件漏用。
- 新增 L2 通用分子组件：`UiPageHeader`、`UiBanner`、`UiDropZone`、`UiPopover`、`UiFloatingDock`、`UiInspectorDrawer`。
- 收口 6 个绕过 `UiDialog` 的手写弹窗（`DiagnosticsDialog`、`FeedbackDialog`、`TuningHarmonyDialog`、`activeTaskExitDialog`、`globalDropChooser` 等），废除 0.82 硬编码死黑幕；`UiDialog` 标准化 `footer` 与 `inlineError` 槽。
- 建立全局 `hasActiveModal` 唯一模态锁：门控全部全局/页面快捷键、切页自动清理页面弹窗、消灭全部 3 条 P0 叠弹窗，并补齐自动化模态与原子护栏单测（纳入 `tests/test_architecture_guards.py` 或独立 UI 护栏测试模块）。

### Wave U2：砍掉全局右侧产物栏 + `Main.qml` 拆解 + 共享 `shellBackdropProxy`
- 移除 `ArtifactDrawer` 与顶栏右侧栏按钮，落地 `SongHubPopover` 与增强版 `StagePeekPopover`。
- 将 `Main.qml`（3,351L → ~500L）拆分为壳层子目录（规划 `quick_ui/shell/`）下的 8 个子部件（`ShellAmbientBackdrop`、`ShellTopBar`、`ShellSidebar`、`SongHubPopover`、`StagePeekPopover`、`SpotlightPalette`、`ShellActivityIsland`、`ShellExitDialogs`），并挂载全局共享 `shellBackdropProxy`。
- 同步更新 `packaging/portable-files.json`、`tests/test_qml_loader_and_dialog_matrix.py`、`tests/test_source_layout.py`。

### Wave U3：3 套统一页面骨架落地 & 巨无霸 QML 拆解
- 新增统一页面骨架目录（规划 `quick_ui/scaffolds/`）3 套骨架覆盖全部 9 页：
  - `WorkflowFormScaffold` → `PreparationPage`（2,456L → ~450L + 子节）、`SettingsPage`（`SettingsPresetLibrary` 正式升格为设置独立 Tab）、`ProjectConvertPage`；
  - `DawWorkspaceScaffold` → `TuningPage`、`ChorusPage`、`MixdownPage`（抽离右侧检查器并支持折叠让位，底栏统一为悬浮玻璃 `UiFloatingDock`）；
  - `MasterDetailScaffold` → `ResultsPage`、`ComponentsPage`（48 段硬编码说明下沉数据层）、`DeliveryPage`。

### Wave U4：弹窗全面降维 + 视觉减负扫尾 + 四维验收
- 模态弹窗从 46 个压至 **≤18 个**：8 个轻量参数/命名弹窗降级为 `UiPopover` / 行内编辑，6 个对照/阅读弹窗降级为非阻塞 `UiInspectorDrawer`。
- 落地视觉减负四铁律：正文 `detail` ≤14 字（详述收进 hover/`?`）、拆除全仓 18 处卡片套卡片、单卡徽章 ≤2、后台任务进度由顶栏管道 + 活动岛单一承载。
- 完成 `unit_isolated`、`qmllint`、`quick_offscreen`（1280×720 / 1440×900 / 150% DPI）与真机暗色 GPU 空闲开销实测，将核心前端纪律沉淀至 `docs/invariants.json`。
