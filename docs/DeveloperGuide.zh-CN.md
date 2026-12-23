# VWA 4.x 开发者快速上手指南

[文档总索引](README.md) · [路线图](ROADMAP.md) · [架构说明](Architecture.zh-CN.md) · [领域不变量](invariants.json) · [架构决策记录 (ADR)](adr/README.md) · [贡献规范与推荐方向](../CONTRIBUTING.zh-CN.md) · [Agent 协作宪法](../AGENTS.md)

本指南面向参与 VWA（Vocaloid Workflow Assistant）功能开发、格式保真、硬件适配或缺陷修复的协作者与 AI 代理，帮助你 5 分钟理解 VWA 4.x（当前 v4.1 基线）的仓库布局、本地开发与测试分层、CI 强制护栏，以及接下来最值得投入的演进方向。

---

## 1. 仓库目录结构（VWA 4.x 分包架构）

```text
.
├── AGENTS.md                   # AI 代理与协作者统一入口宪法（含 4 份子域 AGENTS.md）
├── CLAUDE.md                   # Claude Code 薄壳入口（指向 AGENTS.md）
├── .agents/skills/             # 可复用工作流技能（vwa-tech-scout / vwa-add-format / vwa-ui-change / vwa-release 等）
├── src/                        # 【唯一手写源码目录】直接从 src/ 加载，严禁手建根目录副本
│   ├── launch.py               # 应用启动入口
│   ├── vwa/                    # 按领域分包的 Python 后端（除 ui/ 外严禁导入 PySide6；核心域严禁导入 chorus/）
│   │   ├── app/                # 配置、日志、i18n、静默更新、updater_errors 错误码解耦、公共 model_batch 隔离运行器
│   │   ├── analysis/           # 参考人声分析（RMVPE/YIN 音高、响度、气声、张力、开口度、句间换气）
│   │   ├── preparation/        # 声明式 ONNX 分离（separation_{registry,plan,onnx,spectrogram,artifacts,audition,ablation}）、扒谱、对齐、多歌队列
│   │   ├── tuning/             # 非破坏性 3 层调音引擎、风格学习、批量灌词/转拼音、唱腔参数转译
│   │   ├── chorus/             # 人声修音（Signalsmith 8 kHz 连续音高、对谱修音、拼轨/去爆音；已与核心域解耦）
│   │   ├── mixdown/            # 常驻实时试听、原生音频核心 (vwa_mixdown_core.dll)、自动对齐、WAV 导出与 REAPER .rpp 导出
│   │   ├── delivery/           # 离线 JIZURA 动态文字 PV、曲绘一图流 PV、音视频偏移封装与发布包
│   │   ├── formats/            # 16+ 格式互转保真、commonnote 剪贴板、TuneLab 桥接/探针、score_contract 共享契约
│   │   ├── state/              # 便携歌曲工程 project.vwa.json、draft_recovery、预设库与 workspace_settings
│   │   ├── ui/                 # Qt 6 Quick 控制器 (quick_*.py)、8 域 WorkerLane 隔离与状态总线
│   │   └── mcp/                # 本地 stdio MCP 服务（Song-Level MCP 2.0 稳定 10 工具，另已发布轻量 PyPI 包 vwa-mcp）
│   ├── quick_ui/               # Qt 6 QML 界面（Main.qml、各工作区页面与 core/ 公共控件）
│   └── native/                 # C/C++ 原生音频 DLL 源码（CMakeLists.txt + CTest）
├── packaging/                  # 构建清单与打包元数据（package-rules.json、portable-files.json、version.json、VWA-Setup）
├── components/                 # 可选组件与权重清单（catalog.json、runtime-features.json、roformer-onnx.json 等）
├── dependencies/vocal2midi2/   # 集成的 headless 扒谱/对齐后端源码
├── vendor/                     # 固定的上游工程转换库源码（LibreSVIP 等）
├── assets/i18n/                # 三语分域词库（zh-CN 在源码中；en/ja 位于 assets/i18n/{en,ja}/*.json）
├── tests/                      # 自动化回归测试（run_tests.py + L0/L1 套件）
├── tools/                      # 布局/卫生/不变量/QML绑定/i18n/清单同步/发版编排与 update_apply.py
├── docs/                       # 分类文档、invariants.json、实测报告与 docs/adr/ 架构决策记录
├── .github/workflows/ci.yml    # GitHub Actions 自动化 CI（L0 护栏 + 原生 CMake/CTest）
├── pyproject.toml              # 依赖组 ([l0]/[dev])、Ruff 与 Pytest 配置
└── CMakePresets.json           # MinGW / MSVC 原生编译预设
```

---

## 2. 5 分钟搭建本地开发环境

GitHub 源码仓库不包含 GB 级的便携 Python 运行库、Qt 6.10.3、FFmpeg 与推理模型权重：

1. **克隆仓库并从 `main` 创建特性分支**：
   ```powershell
   git clone https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant.git
   cd Better-Vocaloid-Workflow-Assistant
   git checkout -b feat/your-feature-name
   ```
2. **纯 Python / 逻辑 / L0 护栏开发（最快）**：
   ```powershell
   python -m pip install -e ".[dev]"
   ```
   无需模型权重或 Qt 6，即可运行全部 CI L0 测试、格式保真、不变量与 QML 静态绑定审计。
3. **桌面界面 / 真机 DSP / Qt 6 开发**：
   - 下载任意一份 VWA 4.x 官方便携版（Core 或 Full），复用其中的 `dependencies/` 与 `runtime/qt6/`（或保持独立预览目录同步 `src/`，运行目录均已加入 `.gitignore`）。
   - 启动检查与桌面运行：
     ```powershell
     & '<portable-python>' -B .\src\launch.py --check
     & '<portable-python>' -B .\src\launch.py
     ```

---

## 3. 原生音频 DLL 编译（CMake + CTest）

修改 `src/native/`（`vwa_native_output.c`、`vwa_mixdown_core.cpp`、`vwa_chorus_pitch.cpp`）时：

```powershell
cmake -S src/native -B build/native -G "MinGW Makefiles" -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --parallel
ctest --test-dir build/native --output-on-failure
```

- 离线构建可通过 `-DVWA_MINIAUDIO_DIR=...`、`-DVWA_SIGNALSMITH_STRETCH_DIR=...`、`-DVWA_SIGNALSMITH_LINEAR_DIR=...` 指定本地头文件目录；未指定时 CMake `FetchContent` 按固定 commit 与 SHA-256 自动拉取。
- 编译产物复制到本地 `components/native-audio/` 即可被开发态加载（`.dll` 不入 Git）。

---

## 4. 接下来最值得做的方向（v4.2+ 白盒人声中枢贡献路线速查）

VWA 4.2 已完成 M6 白盒能力协商基线、全 6 宿主稀疏无损 Codec 与 `vwa-mcp` 轻量包上架（PyPI / 官方 MCP Registry），并按 [ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md) 取消原 Stage 5 桌面 GUI 邮箱桥。想直接切入高价值新特性，建议优先从以下 Phase A–C 赛道认领子任务（完整计划见 [ROADMAP.md](ROADMAP.md) 与 [CONTRIBUTING.zh-CN.md](../CONTRIBUTING.zh-CN.md)）：

| 阶段 | 核心目标 | 关键代码触点 | 适合贡献的任务 |
| :--- | :--- | :--- | :--- |
| **Phase A** 共享声学底座与核对根治 | 下沉复用 Chorus 核心算法、权威分句、核对稳健与已有工程注入 | `src/vwa/analysis/`、`src/vwa/preparation/`、`src/vwa/chorus/`、`src/vwa/ui/quick_tuning_review.py` | 下沉 `chorus_score_match`/`chorus_analysis` 纯内核至 `src/vwa/analysis/`；保留网易云 YRC 逐字时间与填词标点；三档权威分句器；核对切入 `ScoreEditEngine` 消除静默失败；已有干净工程注入原唱参数 |
| **Phase B** 交互瘦身与乐句多风格 | 放弃伪 DAW 卷帘，打造顺手校对台与白盒风格卡片编排 | `src/quick_ui/`、`src/vwa/ui/`、`src/vwa/tuning/` | 准备页双 Tab（自动扒谱 / 已有工程注入原唱）；调音页重构为乐句聚焦校对台（原唱+轻钢琴对照，不做变调试听，保留二次灌词）；风格工坊重构为乐句胶囊多风格编排与白盒风格卡蒸馏 |
| **Phase C** 听觉闭环与白盒 MCP | 补齐渲染干声声学 Diff 与无音频多模态 Agent 能力 | `src/vwa/analysis/`、`src/vwa/state/`、`src/vwa/mcp/` | 复用 `chorus_precision` 实现原唱 vs 编辑器渲染干声逐字声学 Diff；在 `song_ops` 暴露乐句分析、风格蒸馏/多风格编排、已有工程注入与渲染 Diff（严守 `TOOLS==10` 与 `src/vwa/mcp/*.py <= 500`） |
| **横向专项** 质量与硬件 | 持续稳固跨平台与格式体验 | `src/vwa/formats/`、`src/vwa/preparation/separation_onnx.py` | 16+ 格式真宿主回开测试、AMD/Intel WebGPU/DirectML 实测基准、中粤人工音素金标与三语翻译完善 |

---

## 5. 四维验收标准与提 PR 前自检

VWA 将验证严格区分为 **四维证据**，PR 说明中需分列报告，不得互相冒充：

| 维度 | 覆盖范围 | 典型命令 |
| :--- | :--- | :--- |
| **`unit_isolated`** | 隔离单测、架构护栏、不变量与 QML 绑定审计、i18n | `python -B tests/run_tests.py --ci-l0 --jobs 4`、`tools/release_gate.py --mode preflight --strict-mirrors` |
| **`real_material_dsp`** | 真实音频/工程因果验证（分离消融、EQ/混响/修音、多格式、真实 GPU） | `tools/benchmark_separation_ablation.py` 等真实素材脚本与实测回执 |
| **`quick_offscreen`** | Qt 6 离屏界面交互（0 QML 警告、跨页交接、开关与布局） | `tests/test_wave3_qml_zero_warning_gate.py`、`tests/test_m5_interop_and_chorus_decoupling.py` |
| **`human_listening`** | 真人整曲试听、盲听对比与真实宿主回开验证 | 人工启动桌面版完整试听、盲听包核验与目标编辑器实测 |

### 提 PR 前必跑自检命令（与 `.github/workflows/ci.yml` 对齐）

```powershell
python -B tools/release_gate.py --mode preflight --strict-mirrors
python -B tools/ci_hygiene_check.py
python -B tools/verify_invariants.py
python -B tools/verify_packaging_safety.py
ruff check src tools tests

$env:VWA_TESTING = "1"; $env:BVWA_TESTING = "1"
$env:PYTHONPATH = "$((Resolve-Path src).Path);$((Resolve-Path .).Path)"
python -B tests/run_tests.py --ci-l0 --jobs 4
```

---

## 6. 九大自动化 CI 与协作护栏（红线速查）

1. **防造轮子门禁（Scout-Before-Build）**：新增功能、替换模型/算法、扩展工程格式或新增软件桥接前，须先按 [`.agents/skills/vwa-tech-scout/SKILL.md`](../.agents/skills/vwa-tech-scout/SKILL.md) 完成 15 分钟上游摸底并明确 **Adopt / Wrap / Port Algorithm / Build** 结论（见 [ADR-0006](adr/0006-production-hub-anti-nih-and-declarative-backends.md)）。
2. **声明式打包清单对齐**：凡在 `src/vwa/` 或 `src/quick_ui/` 新增/删改文件，必须运行 `python -B tools/sync_package_manifests.py --write` 同步 `packaging/portable-files.json`（勿手改）。
3. **零循环依赖与严格分层**：`src/vwa/` 全图 Tarjan `SCC == 0`；除 `src/vwa/ui/` 外严禁导入 `PySide6`；核心域（`app/analysis/preparation/tuning/mixdown/delivery/formats/state`）严禁反向导入 `vwa.chorus`；禁止引入 GPL `pedalboard`。
4. **生产分离严守隔离 ONNX Worker**：禁止把 PyTorch / CUDA 引入生产分离默认线，新模型须通过许可证门禁（拒 `CC BY-NC-SA`/GPL）与真实设备无 NaN 检验。
5. **文件行数棘轮**：新增 `src/` 与 `src/quick_ui/` 文件须遵循 `tests/test_architecture_guards.py` 行数上限；已有大文件不得突破 `LEGACY_FILE_LINE_CEILINGS`。
6. **领域不变量 0 断链**：`docs/invariants.json` 登记所有硬不变量与代码锚点，由 `tools/verify_invariants.py` 强制校验。
7. **QML ↔ Python 零断线**：`tools/verify_qml_bindings.py` 强制校验所有 `UiIcon` 图标名（`IconPaths.js`）、快捷键绑定与页面控制器槽/属性引用。
8. **三语词库 0 缺失 / 0 冗余**：任何新增中文界面文案必须在 `assets/i18n/{en,ja}/*.json` 中同步补齐 `en` 和 `ja` 译文（保持 LF 换行），废弃词条及时用 `extract_i18n.py --prune-unused` 清理。
9. **异常与临时目录安全**：禁止裸 `except:` 或 `except Exception: pass`；所有 `tempfile.TemporaryDirectory()` 必须传 `ignore_cleanup_errors=True`。
