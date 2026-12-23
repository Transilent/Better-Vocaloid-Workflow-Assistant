# 架构说明（VWA 4.x）

[English](Architecture.en.md) | [简体中文](Architecture.zh-CN.md) | [开发者指南](DeveloperGuide.zh-CN.md) | [路线图](ROADMAP.md) | [ADR 目录](adr/README.md) | [README](../README.zh-CN.md)

## 1. 分层目录与核心边界

VWA 4.x 采用按业务域分包的单一源码树（直接从 `src/` 加载，严禁生成根目录副本），由 `tests/test_architecture_guards.py` 在 CI 中强制锁死以下分层红线：

- **零循环依赖**：`src/vwa/` 全图 Tarjan 强连通分量 `SCC == 0`。
- **界面严格隔离**：除 `src/vwa/ui/` 外，所有领域模块严禁导入 `PySide6` / `PyQt*`。
- **Chorus 同仓解耦与共享下沉**：核心域（`app`、`analysis`、`preparation`、`tuning`、`mixdown`、`delivery`、`formats`、`state`）严禁反向导入 `vwa.chorus`（公共子进程底座 `model_batch` 位于 `src/vwa/app/model_batch.py`，共享参考谱后缀契约 `SCORE_SUFFIXES` 位于 `src/vwa/formats/score_contract.py`；按 [ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md)，通用声学/谱面匹配/乐理内核复用于主线时应下沉至 `src/vwa/analysis/`，由 Chorus 保留薄壳调用）。
- **许可证边界**：生产主线禁止引入 GPL `pedalboard` 与 `CC BY-NC-SA` 权重；生产分离严守隔离 ONNX Runtime Worker（不强制引入 PyTorch / CUDA，见 [ADR-0006](adr/0006-production-hub-anti-nih-and-declarative-backends.md)）。

## 2. 端到端数据流与关键子系统

```text
B站 BV/链接 或 本地音视频 ──▶ 不可变输入快照 ──▶ 声明式 ONNX 分离（pass1/pass2/partition 不可变检查点）
                                                      │
         ┌────────────────────────────────────────────┴────────────────────────────────────────┐
         ▼                                                                                     ▼
   扒谱、歌词与原唱分析 (Vocal2Midi2 + RMVPE)                                         15s 响度匹配对比试听
         │                                                                          & 4 档可切换串音修复策略
         ▼
   16+ 格式工程导出 / 非破坏 3 层调音 / commonnote 剪贴板 / 发送至 TuneLab & ACE Studio
         │
         ▼
   人声修音（可选独立工作区，可在设置隐藏）──▶ 16 轨原生混音 & REAPER .rpp 导出 ──▶ JIZURA / 一图流 PV & 交付包
```

### 各领域模块总览（`src/vwa/`）

| 领域目录 | 核心模块 | 职责 |
| :--- | :--- | :--- |
| `src/vwa/app/` | `common.py`、`vwa_paths.py`、`vwa_io.py`、`vwa_net.py`、`vwa_config.py`、`process_control.py`、`worker_runner.py`、`model_batch.py`、`updater.py`、`updater_errors.py`、`component_operations.py`、`component_health.py`、`component_engine.py`、`multi_file_commit.py`、`crash_dump.py` | 零循环基础层、Win32 Job Object 进程树托管、公共模型隔离执行器、应用内热更新与错误码解耦、统一组件管理（含 `jizura_pv`）与崩溃诊断 |
| `src/vwa/analysis/` | `vocal_analyzer.py` | 原唱参考分析：RMVPE / SwiftF0 音高、响度、气声、张力、实声比例、开口度与自动句间换气（已接入 RMVPE 有声排除与立体声功率聚合） |
| `src/vwa/preparation/` | `pipeline.py`、`separation_registry.py`、`separation_plan.py`、`separation_onnx.py`、`separation_spectrogram.py`、`separation_artifacts.py`、`separation_audition.py`、`separation_ablation.py`、`vocal_partition.py`、`mdx.py`、`midi_bridge.py`、`preparation_queue.py` | 声明式 ONNX 模型注册表（含许可证门禁）、有界滚动 OLA 推理、单块非有限值 CPU 回退、不可变阶段检查点（`job/separation/{pass1,pass2,partition}/<sig>/`）、4 档串音后处理与 MIDI 共享音符抑制解耦、15 秒片段对比试听与消融评测 |
| `src/vwa/tuning/` | `tuning_engine.py`、`tuning_workflow.py`、`style_catalog.py`、`style_authoring.py`、`expression_controls.py`、`lyric_fill.py` | 非破坏 3 层调音引擎、风格学习与参考模仿、批量灌词（最高 4096 音符）与中文无声调拼音转换 |
| `src/vwa/chorus/` | `chorus_project.py`、`chorus_audio.py`、`chorus_pitch_dsp.py`、`chorus_review_service.py`、`chorus_score_match.py` | 真人人声修音工作台（Signalsmith Stretch 8 kHz 连续音高、对谱对齐、备选拼轨、去爆音与音节力度补偿） |
| `src/vwa/mixdown/` | `mixdown_workspace_state.py`、`mixdown_preview_controller.py`、`mixdown_export.py`、`mixdown_native_core.py`、`audio_device_recovery.py`、`reaper_rpp.py` | 16 轨实时混音台（原生 `vwa_mixdown_core.dll`）、±30 s 自动对齐、WASAPI 设备热插拔重连与 REAPER v7 `.rpp` 多轨导出；详见 [混音架构](MixdownArchitecture.zh-CN.md) |
| `src/vwa/delivery/` | `jizura_studio.py`、`still_pv.py`、`video_mux.py`、`publication.py`、`cover_art.py` | 离线 JIZURA 动态文字 PV（本地令牌桥接服务）、曲绘一图流 PV、音视频偏移封装与平台发布资料包 |
| `src/vwa/formats/` | `conversion_registry.py`、`project_io.py`、`score_ir.py`、`score_contract.py`、`commonnote.py`、`tunelab_bridge.py`、`acep_adapter.py` | 16+ 工程格式读写互转（复用 LibreSVIP 与格式保真清洗）、`commonnote` 剪贴板协议与 TuneLab 隔离探针/发送桥 |
| `src/vwa/state/` | `project_state.py`、`workspace_settings.py`、`preset_library.py`、`draft_recovery.py`、`task_contract.py`、`task_index.py` | 便携歌曲工程 `project.vwa.json`、设置持久化、预设库、15 秒防抖崩溃草稿恢复与可重建 SQLite 任务索引 |
| `src/vwa/ui/` & `src/quick_ui/` | `quick_app.py`、`quick_bridge.py`、`quick_work.py`、`quick_*.py`、`Main.qml` 与各页面 QML | Qt 6 Quick 桌面壳、8 域 `WorkerLane` 隔离、4 页 LRU 保活、可选隐藏修音导航（`show_chorus_workspace`）；详见 [前端架构](Frontend.zh-CN.md) |
| `src/vwa/mcp/` | `server.py` | 本地 stdio MCP 服务（Song-Level MCP 2.0 稳定 10 工具，支持 `chorus_ops`、离线 `song_ops` 无损稀疏编辑与回退；另以轻量包 `vwa-mcp` 发布至 PyPI 与官方 MCP Registry，见 [AgentMCP.zh-CN.md](AgentMCP.zh-CN.md) 与 [ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md)） |
| `src/native/` | `vwa_native_output.c`、`vwa_mixdown_core.cpp`、`vwa_chorus_pitch.cpp` | MIT 许可 C/C++ 原生音频 DLL（CMake + CTest 构建验证） |

## 3. 存储、更新与安全边界

- **应用代码与运行数据严格分离**：`config.json`、`jobs/`、`cache/`、`user-presets/`、`publish-packages/`、`dependencies/optional/` 仅存于用户本地，不进入 Git 或干净发行包。
- **清单驱动打包**：`packaging/package-rules.json` 通过 `tools/sync_package_manifests.py` 声明式生成 `packaging/portable-files.json`，并在 CI 中 0 漂移校验。
- **安全原子更新（v4.1）**：应用内热更新由独立的 `tools/update_apply.py` 在主程序退出后执行，支持安装后健康检查（`verify_installed_health`）、异常自动回滚与结构化 `last-result.json` 回执；界面文案通过 `src/vwa/app/updater_errors.py` 与底层机器错误码彻底解耦。详见 [更新协议](UpdateProtocol.zh-CN.md)。
- **任务状态与文件依赖**：`task_contract.py` 汇总各阶段回执并保护仍在使用的上游素材不被缓存清理误删，详见 [任务状态与文件记录](TaskContracts.zh-CN.md)。
