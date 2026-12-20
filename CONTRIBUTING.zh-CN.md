# VWA 贡献规范与推荐贡献方向

[English](CONTRIBUTING.md) · [开发者快速上手指南](docs/DeveloperGuide.zh-CN.md) · [路线图](docs/ROADMAP.md) · [文档总索引](docs/README.md) · [AMD/Intel GPU 适配指南](docs/AmdGpuAdaptation.zh-CN.md) · [反馈与日志说明](.github/SUPPORT.md)

欢迎使用中文、English 或日本語提交 Issue 和 PR。用户交流群：**490619616**。

---

## 最值得参与的贡献方向（v4.2+ 推荐赛道）

VWA 4.1 已收口「分离可靠性、声明式 ONNX 架构、15s 对比试听、P0 跨软件互通（`commonnote`/REAPER `.rpp`）、Chorus 同仓解耦与更新器自动健康回滚」。如果你打算为 VWA 写代码或贡献测试素材，以下方向收益最高、最容易落地为干净 PR（完整边界见 [路线图](docs/ROADMAP.md) 与 [ADR-0006](docs/adr/0006-production-hub-anti-nih-and-declarative-backends.md)）：

1. **M6 · 白盒模仿原声深化（核心差异化尖刀 · 最高优先级）**
   - 建立小型多语种真唱标注金标集，实测对照现有 `TiFA 1.0 + GAME 1.0.3` 与 `SOFA` 音素/时长对齐精度；
   - 消融验证响度补偿、咬字微时序与假声候选在真实歌曲上的听感收益；
   - 设计引擎无关的中间表达建议层，按目标宿主真实能力（SynthV 2.1.1+ `vocalModeParams`、OpenUtau voice color、ACEP、VPR/VSQX）做能力协商与显式降级回执。
2. **M7 · Song-Level MCP 2.0 与桌面单写入者桥**
   - 抽离 **Qt-free 共享歌曲命令层**（`song_commands` + `song_revision` + `command_journal`），让 AI 代理安全读写整首歌的准备/调教/混音/PV 管线（8–10 个稳定工具入口、按时间窗分页读取、混音客观 Diff、JIZURA Contact Sheet 校验）；
   - 实现默认关闭的本地邮箱 GUI Command Bridge（打开中工程由 GUI 独占写入权、`command_id` 幂等、单次 Undo 与草稿冲突双份保留）。
3. **M8 · 宿主活体桥接与半自动 VocaListener 闭环**
   - 借鉴 `synthv-agent-bridge` 模式（Wrap）落地 **Synthesizer V Studio 2 Pro Lua 活体桥**（先只读版本/选区/声库能力，后受限局部写入 + 单次 Undo）；
   - 构建「宿主渲染 → VWA 自动校验 WAV → 分句声学 Diff → 最多 2 轮小步修正」半自动闭环（注：TuneLab 无声库干净沙箱无头渲染已在 M5 实测判定 No-Go，详见 [TuneLabCapabilityMatrix.zh-CN.md](docs/TuneLabCapabilityMatrix.zh-CN.md)）。
4. **格式保真与跨软件生态互通**
   - 16+ 工程格式边界案例修复与真实宿主回开验证（`SVP`、`USTX`、`VPR`/`VPRX`、`VSQX`、`ACEP`、`TLPX` 等）；
   - 扩展 `commonnote` 配套宿主脚本指南与 REAPER `.rpp` 导出选项。
5. **跨厂商 GPU（AMD / Intel）与新 ONNX 分离模型评测**
   - 在已有 `separation_onnx.py` 声明式架构下提供真实 RDNA2/3/4 或 Intel Arc 的 WebGPU / DirectML 实机基准、Qwen3-ASR `llama.cpp` Vulkan 验证，或经许可证审查（拒 `CC BY-NC-SA`/GPL）与无 NaN 检验的高质 ONNX 候选模型（见 [AMD/Intel GPU 指南](docs/AmdGpuAdaptation.zh-CN.md) 与 [M4 实测报告](docs/SeparationM4QualificationReport.zh-CN.md)）。
6. **三语翻译、教程与真实评测素材**
   - 完善 `en` / `ja` 界面文案与文档、制作 3–4 分钟闭环演示视频、补充脱敏多语种测试案例。

> **立项前必读（防反复造轮子门禁）**：新增功能、算法/模型、格式解析器或编辑器桥接前，请先按 [`.agents/skills/vwa-tech-scout/SKILL.md`](.agents/skills/vwa-tech-scout/SKILL.md) 完成 15 分钟上游调研，并在 Issue / PR 中写明 **Adopt / Wrap / Port Algorithm / Build** 决策。明确不做的边界（不做黑盒真人声纹克隆、不把 PyTorch/CUDA 引入生产分离主线、不自研合成引擎/DAW/通用剪辑器）见 [ROADMAP.md](docs/ROADMAP.md#明确不做wont)。

---

## 提交 Issue

先搜索[已有问题](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues)，再从[新建反馈](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose)选择类型：

| 类型 | 应说明的信息 | 自动标签 |
| --- | --- | --- |
| 问题反馈 | 版本/提交、安装来源、Windows 版本、预期与实际表现、复现步骤和频率；仅补充相关设备、模型与选项 | `bug` |
| 功能建议 | 想完成的任务、现有流程的困难、期望行为；替代方案或参考项目可选 | `enhancement` |
| 使用求助 | 目标、所在页面与选项、看到的提示、已尝试的方法；不知道原因或版本也可以求助 | `question` |

一个 Issue 只描述一个问题，标题写清位置和症状（例如 `[Bug]: 混音拖动进度条后暂停`、`[Feature]: 支持导入预设仓库`）。

**正文与附件公开可见。** 请优先使用软件右上角 **本机诊断 → 导出诊断包（`.zip`）**（已自动脱敏）或按[日志说明](.github/SUPPORT.md#logs-and-attachments--日志与附件)裁剪相关片段，切勿上传账号、Cookie、令牌、完整配置、个人工程、歌曲/分轨、模型或声库。

---

## 提交 PR

1. 从当前 `main` 创建分支或 Fork（如 `fix/mixdown-seek`、`feat/m6-expression-negotiation`），目标分支为 `main`。
2. 一个 PR 围绕一个目标，避免无关格式化。大型架构、依赖、公开接口或数据格式改动请先开 Issue 讨论；小修复和文档改动可直接提 PR。
3. 填写 PR 模板：问题和结果、主要设计取舍、关联 Issue（`Refs #123` / `Closes #123`）、四维验证、影响与迁移。
4. **四维验收如实分列报告**：`unit_isolated`（隔离单测）、`real_material_dsp`（真实素材/硬件实测）、`quick_offscreen`（离屏界面）、`human_listening`（真人试听），不得互相冒充。
5. 提交标题建议 `类型(范围): 简洁说明结果`（如 `feat(tuning): 支持 commonnote 剪贴板粘贴`、`fix(updater): 补齐安装后健康校验回滚`）。

---

## 开发与提 PR 前自检

完整环境搭建、VWA 4.x 分包结构与原生 C++ DLL 编译详见 [开发者快速上手指南](docs/DeveloperGuide.zh-CN.md) 与 [Agent 协作宪法](AGENTS.md)。

- 应用源码仅改 `src/`（直接从 `src/` 加载，严禁生成根目录副本）；原生音频库在 `src/native/`；打包元数据在 `packaging/`。
- 在 `src/vwa/` 或 `src/quick_ui/` 新增/删除文件后，务必运行 `python -B tools/sync_package_manifests.py --write` 自动同步 `packaging/portable-files.json`（勿手改）。
- 新增中文界面文案必须在对应域目录 `assets/i18n/{en,ja}/*.json` 同步补齐英/日译文（保持 LF 换行）。
- 纯 Python 开发直接运行 `pip install -e ".[dev]"` 即可跑通完整 CI L0 护栏。

提 PR 前请确保通过以下与 `.github/workflows/ci.yml` 对齐的检查：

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

核心强制护栏（`tests/test_architecture_guards.py` & `tests/test_governance_guards.py`）：
- **零循环依赖与领域边界**：Tarjan 全图 `SCC == 0`；除 `src/vwa/ui/` 外禁止导入 `PySide6`；核心域禁止反向导入 `vwa.chorus`；禁止导入 GPL `pedalboard`。
- **不变量与 QML 绑定 0 断链**：`docs/invariants.json` 所有锚点必须存在；QML 图标、快捷键与控制器绑定零错误。
- **三语词库 0 缺失 / 0 冗余**：`extract_i18n.py --check --max-missing-en 0 --max-missing-ja 0` 与 `test_i18n.py` 通过。
- **异常与临时目录安全**：禁止裸 `except:` / `except Exception: pass`；`TemporaryDirectory()` 必传 `ignore_cleanup_errors=True`。

---

## 发行边界

PR 不等于发行授权。正式发版前须完成自动化与真机验收，获得明确确认后再通过 `tools/release_orchestrator.py`（带 `--user-test-confirmed`）执行两阶段魔搭镜像与发布流程。小的功能与修复直发 `stable`，大型架构/运行库变动先过 `beta`。
