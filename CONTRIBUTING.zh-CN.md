# VWA 贡献规范与推荐贡献方向

[English](CONTRIBUTING.md) · [开发者快速上手指南](docs/DeveloperGuide.zh-CN.md) · [路线图](docs/ROADMAP.md) · [文档总索引](docs/README.md) · [AMD/Intel GPU 适配指南](docs/AmdGpuAdaptation.zh-CN.md) · [反馈与日志说明](.github/SUPPORT.md)

欢迎使用中文、English 或日本語提交 Issue 和 PR。用户交流群：**490619616**。

---

## 最值得参与的贡献方向（v4.2+ 白盒人声中枢赛道）

VWA 4.1–4.2 已收口分离可靠性、声明式 ONNX 架构、15s 对比试听、全 6 宿主无损稀疏 Codec、Song-Level MCP 2.0 离线工具以及 `vwa-mcp` 轻量包（PyPI / 官方 MCP Registry）。按 [ADR-0007](docs/adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md)，我们已**取消原 Stage 5 桌面 GUI 邮箱桥**，聚焦外部专业编辑器与纯文本大模型做不到的白盒人声核心。如果你打算为 VWA 写代码或贡献测试素材，以下赛道收益最高（完整边界见 [路线图](docs/ROADMAP.md) 与 [ADR-0006](docs/adr/0006-production-hub-anti-nih-and-declarative-backends.md)）：

1. **Phase A · 共享声学底座、权威分句、核对根治与已有工程注入（最高优先级）**
   - 将 `chorus_score_match.py` 与 `chorus_analysis.py` 的纯声学/乐理/谱面匹配算法下沉至 `src/vwa/analysis/`（严守核心域零反向导入 `vwa.chorus`），用局部调式、稳态主体定音与和声乐句保护升级扒谱和核对准确率；
   - 保留网易云 `YRC` 逐行/逐字时间戳、本地 `LRC` 时间戳与准备页填词标点符号，落地“权威源优先、算法作辅助”的分句器；
   - 将核对修正统一切入无损 `ScoreEditEngine` 根治静默吞点击，并落地**「已有干净工程 + 原唱音频 → 对齐注入白盒参数（原音符与歌词 100% 不动）」**引擎。
2. **Phase B · 准备页双模式、乐句聚焦校对台与白盒多风格编排**
   - 准备页新增顶部双模式 Tab（`从音频自动扒谱` / `已有工程注入原唱`）并保留填词标点；
   - 将臃肿的旧调音页瘦身为**乐句聚焦校对台**（左侧乐句与问题对照 + 右侧 4–8s 聚焦微卷帘 + 原唱/轻钢琴对照不做变调试听 + 二次灌词重对齐 + 一键交棒外部编辑器）；
   - 将风格工坊升级为**白盒风格卡片蒸馏 + 按乐句贴风格胶囊**（支持一首歌多风格编排与纯文本 LLM 语义读写）。
3. **Phase C · 渲染干声声学 Diff 质检与白盒声学 MCP 升级**
   - 复用 `chorus_precision.py` 逐音素双轨对齐，打造「原唱干声 vs 编辑器渲染干声」逐字声学 Diff 质检台；
   - 升级 `vwa-mcp` 聚焦白盒声学分析、已有工程注入、风格蒸馏/乐句编排与听觉质检（远离通用 CRUD 二道贩子）。
4. **格式保真与跨软件生态互通**
   - 16+ 工程格式边界案例修复与真实宿主回开验证（`SVP`、`USTX`、`VPR`/`VPRX`、`VSQX`、`ACEP`、`TLPX` 等）；
   - 扩展 `commonnote` 配套宿主脚本指南与 REAPER `.rpp` 导出选项。
5. **跨厂商 GPU（AMD / Intel）与新 ONNX 分离模型评测**
   - 在已有 `separation_onnx.py` 声明式架构下提供真实 RDNA2/3/4 或 Intel Arc 的 WebGPU / DirectML 实机基准、Qwen3-ASR `llama.cpp` Vulkan 验证，或经许可证审查（拒 `CC BY-NC-SA`/GPL）与无 NaN 检验的高质 ONNX 候选模型（见 [AMD/Intel GPU 指南](docs/AmdGpuAdaptation.zh-CN.md) 与 [M4 实测报告](docs/SeparationM4QualificationReport.zh-CN.md)）。
6. **三语翻译、教程与真实评测素材**
   - 完善 `en` / `ja` 界面文案与文档、补充中粤人工音素金标、制作 3–4 分钟闭环演示视频与脱敏多语种测试案例。

> **立项前必读（防反复造轮子门禁）**：新增功能、算法/模型、格式解析器或编辑器桥接前，请先按 [`.agents/skills/vwa-tech-scout/SKILL.md`](.agents/skills/vwa-tech-scout/SKILL.md) 完成 15 分钟上游调研，并在 Issue / PR 中写明 **Adopt / Wrap / Port Algorithm / Build** 决策。明确不做的边界（不做黑盒真人声纹克隆、不自研无发声闭环的重型内置钢琴卷帘/DAW、不做二道贩子 CRUD 代理、不把 PyTorch/CUDA 引入生产分离主线）见 [ROADMAP.md](docs/ROADMAP.md#明确不做wont)。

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
