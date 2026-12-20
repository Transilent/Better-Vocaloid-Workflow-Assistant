# VWA 4.0 开发者快速上手指南

[文档总索引](README.md) · [路线图](ROADMAP.md) · [架构说明](Architecture.zh-CN.md) · [领域不变量](invariants.json) · [架构决策记录 (ADR)](adr/README.md) · [贡献规范](../CONTRIBUTING.zh-CN.md) · [Agent 协作宪法](../AGENTS.md)

本指南面向参与 VWA（Vocaloid Workflow Assistant）功能开发、格式保真、硬件适配（如 AMD 显卡）或缺陷修复的协作者与 AI 代理，帮助你 5 分钟理解 VWA 4.0 仓库布局、本地运行环境、测试分层与 CI 强制护栏。

---

## 1. 仓库目录结构（VWA 4.0 分包架构）

```text
.
├── AGENTS.md                   # AI 代理与协作者统一入口宪法（含 4 份子域 AGENTS.md）
├── CLAUDE.md                   # Claude Code 薄壳入口（指向 AGENTS.md）
├── src/                        # 【唯一手写源码目录】直接从 src/ 加载，不再生成根目录副本
│   ├── launch.py               # 应用启动入口
│   ├── vwa/                    # 按领域分包的 Python 后端（除 ui/ 外严格禁止导入 PySide6）
│   │   ├── app/                # 配置、日志、i18n、静默更新 (<150MB Range 续传)、崩溃转储
│   │   ├── preparation/        # 分离、扒谱、歌词对齐、多歌准备队列、硬件推荐
│   │   ├── tuning/             # 非破坏性 3 层调音引擎、风格学习 (RMVPE/YIN 干声分析)
│   │   ├── chorus/             # 人声修音 (Signalsmith 8kHz 连续音高、对谱修音、节奏/力度)
│   │   ├── mixdown/            # 常驻实时试听 + 原生音频核心 (vwa_mixdown_core.dll) 每轨 EQ/动态/混响 + WAV 导出
│   │   ├── delivery/           # 音视频偏移封装 (MP4/MKV/MOV) 与本地发布包
│   │   ├── formats/            # 多格式工程互转与保真适配 (SVP/USTX/VSQX/VPR/MusicXML/CCS/SVIP3 等)
│   │   ├── state/              # 便携歌曲工程 project.vwa.json (v4)、draft_recovery、预设库
│   │   ├── ui/                 # Qt 6 Quick 控制器 (quick_*.py)、8 域 WorkerLane 隔离、产物总线
│   │   └── mcp/                # 薄本地 MCP 服务
│   ├── quick_ui/               # Qt 6 QML 界面（Main.qml、11 个页面与 core/ 公共控件）
│   └── native/                 # C/C++ 原生音频 DLL 源码（CMakeLists.txt + CTest）
├── packaging/                  # 构建清单与打包元数据（package-rules.json、portable-files.json、安装器）
├── components/                 # 可选组件与权重清单（runtime-features.json、roformer.json 等）
├── dependencies/vocal2midi2/   # 集成的 headless 扒谱/对齐后端源码
├── vendor/                     # 固定的上游工程转换库源码（LibreSVIP 等）
├── assets/i18n/                # 三语分域词库（zh-CN 在源码中；en/ja 位于 assets/i18n/{en,ja}/*.json）
├── tests/                      # 自动化回归测试（run_tests.py + L0/L1 套件）
├── tools/                      # 准备、布局/卫生/不变量/QML绑定/i18n 审计与构建脚本
├── docs/                       # 分类文档、invariants.json 与 docs/adr/ 架构决策记录
├── .github/workflows/ci.yml    # GitHub Actions 自动化 CI（L0 护栏 + 原生 CMake/CTest）
├── pyproject.toml              # 依赖组 ([l0]/[dev])、Ruff 与 Pytest 配置
└── CMakePresets.json           # MinGW / MSVC 原生编译预设
```

> **为什么不再有根目录 `*.py` / `quick_ui/` 副本？**  
> VWA 4.0 已完成 `src/vwa/<domain>/` 领域分包重构，Python 与 QML 均直接从 `src/` 加载。运行 `tools/Prepare-Source.ps1` 会清理遗留的旧生成副本并核验规范布局；**严禁手建或提交根目录应用副本**。

---

## 2. 5 分钟搭建本地开发环境

GitHub 源码仓库不包含 GB 级的便携 Python 运行库、Qt 6.10.3、FFmpeg 与推理模型权重：

1. **克隆仓库并从 `main` 创建特性分支**：
   ```powershell
   git clone https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant.git
   cd Better-Vocaloid-Workflow-Assistant
   git checkout -b feat/your-feature-name
   ```
2. **仅做纯 Python / 逻辑 / L0 护栏开发（最快）**：
   ```powershell
   python -m pip install -e ".[dev]"
   ```
   无需模型权重或 Qt 6，即可运行全部 CI L0 测试、格式保真、不变量与 QML 静态绑定审计。
3. **做桌面界面 / 真机 DSP / Qt 6 开发**：
   - 下载任意一份 VWA 4.0 官方便携版（Core 或 Full），复用其中的 `dependencies/` 与 `runtime/qt6/`（或保持独立预览目录同步 `src/`，均已忽略不会进入 Git）。
   - 启动检查与桌面运行：
     ```powershell
     & '<portable-python>' -B .\src\launch.py --check
     & '<portable-python>' -B .\src\launch.py
     ```

---

## 3. 原生音频 DLL 编译（CMake + CTest）

修改 `src/native/`（`vwa_native_output.c`、`vwa_limiter.c`、`vwa_chorus_pitch.cpp`）时：

```powershell
cmake -S src/native -B build/native -G "MinGW Makefiles" -DCMAKE_BUILD_TYPE=Release
cmake --build build/native --parallel
ctest --test-dir build/native --output-on-failure
```

- 离线构建可通过 `-DVWA_MINIAUDIO_DIR=...`、`-DVWA_SIGNALSMITH_STRETCH_DIR=...`、`-DVWA_SIGNALSMITH_LINEAR_DIR=...` 指定本地头文件目录；未指定时 CMake `FetchContent` 按固定 commit 与 SHA-256 自动拉取。
- 编译产物复制到本地 `components/native-audio/` 即可被开发态加载（`.dll` 已在 `.gitignore` 中忽略）。

---

## 4. 四维验收标准与提 PR 前自检

VWA 将验证严格区分为 **四维证据**，PR 说明中需分列报告，不得互相冒充：

| 维度 | 覆盖范围 | 典型命令 |
| :--- | :--- | :--- |
| **`unit_isolated`** | 隔离单测、架构护栏、不变量与 QML 绑定审计、i18n | `tests/test_architecture_guards.py`、`tests/test_governance_guards.py`、`tests/run_tests.py` |
| **`real_material_dsp`** | 真实音频/工程因果验证（EQ/混响/修音/多格式/MP4 偏移） | 真实素材 DSP 脚本与客观指标回执 |
| **`quick_offscreen`** | Qt 6 离屏界面交互（0 QML 警告、滑块/跨页交接/布局） | `BVWA_TEST_SELECTION="test_workflow_handoff_wiring.py,test_v400_beta1_ux_regressions.py" python -B tests/run_tests.py` |
| **`human_listening`** | 真人整曲试听与桌面实操手感验收 | 人工启动桌面版完整试听与操作 |

### 提 PR 前必跑自检命令（与 `.github/workflows/ci.yml` 完全对齐）

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Prepare-Source.ps1
python -B tools/verify_source_layout.py
python -B tools/ci_hygiene_check.py
python -B tools/verify_invariants.py
python -B tools/verify_qml_bindings.py
ruff check src tools tests
python -B tools/extract_i18n.py --check --max-missing-en 0 --max-missing-ja 0

$env:VWA_TESTING = "1"; $env:BVWA_TESTING = "1"
$env:PYTHONPATH = "$((Resolve-Path src).Path);$((Resolve-Path .).Path)"
python -B tests/test_source_layout.py
python -B tests/test_architecture_guards.py
python -B tests/test_governance_guards.py
python -B tests/test_i18n.py
```

---

## 5. 八大自动化 CI 与协作护栏（红线速查）

1. **防造轮子门禁（Scout-Before-Build）**：新增功能、替换模型/算法、扩展工程格式或新增软件桥接前，须先按 [`.agents/skills/vwa-tech-scout/SKILL.md`](../.agents/skills/vwa-tech-scout/SKILL.md) 完成 15 分钟上游摸底并明确 **Adopt / Wrap / Port Algorithm / Build** 结论（见 [ADR-0006](adr/0006-production-hub-anti-nih-and-declarative-backends.md)）。
2. **声明式打包清单对齐**：凡在 `src/vwa/` 或 `src/quick_ui/` 新增/删改文件，必须运行 `python -B tools/sync_package_manifests.py --write` 同步 `packaging/portable-files.json`（勿手改）。
3. **零循环依赖与领域隔离（Tarjan `SCC == 0`）**：`src/vwa/` 全图禁止任何循环导入；除 `src/vwa/ui/` 外严禁导入 `PySide6`；禁止引入 GPL `pedalboard`。
4. **文件行数棘轮**：新增 `src/` 与 `src/quick_ui/` 文件须遵循 `tests/test_architecture_guards.py` 行数上限；已有大文件不得突破 `LEGACY_FILE_LINE_CEILINGS`。
5. **领域不变量 0 断链**：`docs/invariants.json` 登记所有硬不变量与代码锚点，由 `tools/verify_invariants.py` 强制校验。
6. **QML ↔ Python 零断线**：`tools/verify_qml_bindings.py` 强制校验所有 `UiIcon` 图标名（`IconPaths.js`）、快捷键绑定与页面控制器槽/属性引用。
7. **三语词库 0 缺失**：任何新增中文界面文案必须在 `assets/i18n/{en,ja}/*.json` 中同步补齐 `en` 和 `ja` 译文（保持 LF 换行）。
8. **异常与临时目录安全**：禁止裸 `except:` 或 `except Exception: pass`；所有 `tempfile.TemporaryDirectory()` 必须传 `ignore_cleanup_errors=True`。
