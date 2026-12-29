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
| `src/vwa/app/` | `common.py`、`vwa_paths.py`、`vwa_io.py`、`vwa_net.py`、`vwa_config.py`、`process_control.py`、`worker_runner.py`、`model_batch.py`、`updater.py`、`updater_errors.py`、`release_signing.py`、`capability_registry.py`、`pack_installer.py`、`component_operations.py`、`component_health.py`、`component_engine.py`、`multi_file_commit.py`、`crash_dump.py` | 零循环基础层、Split Layout v2 三区反遮蔽路径、Win32 Job Object 进程树托管、公共模型隔离执行器、Protocol v2 RSA-SHA256 签名更新器、统一 `CapabilityRegistry` 与安装器模型包分发、崩溃与脱敏诊断 |
| `src/vwa/analysis/` | `vocal_analyzer.py`、`score_matching.py`、`vocal_structure.py`、`phrase_segmenter.py`、`transcription_quality.py`、`vocal_render_diff.py` | 零耦合白盒声学内核：RMVPE / SwiftF0 音高与唱腔分析、共享谱面匹配与乐理结构（Chorus 薄壳复用）、三档权威分句与拼音空格排版、扒谱质量体检与「原唱 vs 渲染干声」成品质检引擎 |
| `src/vwa/preparation/` | `pipeline.py`、`score_vocal_injection.py`、`lyrics_sources.py`、`separation_registry.py`、`separation_plan.py`、`separation_onnx.py`、`separation_spectrogram.py`、`separation_artifacts.py`、`separation_audition.py`、`separation_ablation.py`、`vocal_partition.py`、`mdx.py`、`midi_bridge.py`、`preparation_queue.py` | 声明式 ONNX 模型注册表（含许可证门禁）、有界滚动 OLA 推理、单块非有限值 CPU 回退、不可变阶段检查点、4 档串音后处理、15 秒片段对比试听、网易云 YRC/LRC 权威词源与「已有工程注入原唱」（100% 保留原音符歌词） |
| `src/vwa/tuning/` | `tuning_engine.py`、`tuning_workflow.py`、`style_catalog.py`、`style_authoring.py`、`style_presets.py`、`expression_proposal.py`、`expression_controls.py`、`lyric_fill.py` | 引擎无关白盒表达提案、无损稀疏 `ScoreEditEngine`（默认 3–6 点/音符）、多风格乐句编排与批量风格蒸馏、批量灌词与带状 DP 汉字↔拼音对照 |
| `src/vwa/chorus/` | `chorus_project.py`、`chorus_audio.py`、`chorus_pitch_dsp.py`、`chorus_review_service.py`、`chorus_score_match.py` | 真人人声修音工作台（Signalsmith Stretch 8 kHz 连续音高、薄壳复用 `vwa.analysis`、备选拼轨、去爆音与音节力度补偿） |
| `src/vwa/mixdown/` | `mixdown_workspace_state.py`、`mixdown_preview_controller.py`、`mixdown_nodes.py`、`mixdown_export.py`、`mixdown_native_core.py`、`audio_device_recovery.py`、`reaper_rpp.py` | 16 轨实时混音台（原生 `vwa_mixdown_core.dll`）、纯 NumPy 解析式 EQ 频响（主线程零 `scipy`）、±30 s 自动对齐、WASAPI 热插拔重连与 REAPER v7 `.rpp` 多轨导出；详见 [混音架构](MixdownArchitecture.zh-CN.md) |
| `src/vwa/delivery/` | `jizura_studio.py`、`still_pv.py`、`video_mux.py`、`publication.py`、`cover_art.py` | 离线 JIZURA 动态文字 PV（本地令牌桥接服务）、曲绘一图流 PV、音视频偏移封装与平台发布资料包 |
| `src/vwa/formats/` | `conversion_registry.py`、`host_capabilities.py`、`project_io.py`、`score_ir.py`、`score_contract.py`、`commonnote.py`、`tunelab_bridge.py`、`acep_adapter.py` | 16+ 工程格式单一真相源与 6 宿主原生稀疏无损 Codec、宿主能力三态协商、`commonnote` 剪贴板协议与 TuneLab 隔离探针/发送桥 |
| `src/vwa/state/` | `project_state.py`、`song_whitebox_ops.py`、`host_finalizer.py`、`mcp_runtime_tier.py`、`workspace_settings.py`、`workspace_routes.py`、`preset_library.py`、`draft_recovery.py`、`task_contract.py`、`task_index.py` | 便携歌曲工程 `project.vwa.json`、25 项 `song_ops`（含 7 项白盒语义与宿主就绪动作）、`lightweight_score` / `desktop_full` 运行档位、`ShellAccelerator` 缓存与安全路由、预设库、崩溃草稿恢复与可重建 SQLite 任务索引 |
| `src/vwa/ui/` & `src/quick_ui/` | `quick_app.py`、`quick_runtime.py`、`quick_bridge.py`、`quick_work.py`、`quick_render_diff.py`、`Main.qml`、`PreparationPage.qml`、`TuningPage.qml`、`TuningInlineDistillCard.qml`、`TuningRenderDiffCard.qml` 等 | Qt 6 Quick 桌面壳（按需 `Loader` 懒加载、首屏零 `numpy` 与 OpenBLAS 线程限流）、8 域 `WorkerLane` 隔离、已彻底退场旧全屏 `StyleWorkshop.qml` 并统一收拢至「校对与快速调教」三 Tab；详见 [前端架构](Frontend.zh-CN.md) |
| `src/vwa/mcp/` | `server.py` | 本地 stdio MCP 服务（稳定 10 工具、`server.py <= 500` 行，覆盖 25+ 项 `song_ops` 白盒人声闭环、倒字协音、自动和声、`audit_score`、`finalize_host_project` 与 `chorus_ops`；跨平台瘦包 **`vwa-mcp 4.3.3`** 通过 OIDC 发布至 PyPI 与官方 MCP Registry，见 [AgentMCP.zh-CN.md](AgentMCP.zh-CN.md) 与 [ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md)） |
| `src/native/` | `vwa_native_output.c`、`vwa_mixdown_core.cpp`、`vwa_chorus_pitch.cpp` | MIT 许可 C/C++ 原生音频 DLL（CMake + CTest 构建验证） |

## 3. 存储、更新与安全边界

- **Split Layout v2 三区严格分离**：程序二进制（`app/`）、用户可变数据（`data/`：`config.json`、`jobs/`、`cache/`、`user-presets/`、`publish-packages/`）与模型组件（`components-data/`）物理分离；组件消费者采用反遮蔽叶解析，所有用户数据不进入 Git 或发行包。
- **清单驱动与声明式包策略**：`packaging/package-rules.json` 通过 `tools/sync_package_manifests.py` 生成 `packaging/portable-files.json`，`packaging/pack-policy.json` 声明 Pure Core 与各可选模型包边界，在 CI 中 0 漂移校验。
- **Protocol v2 签名差量与 WAL 原子更新（v4.3+）**：`release-assets.json` 配对 RSA-SHA256 签名 `release-assets.json.sig`（纯 Python 与 `.NET 4.8` 双端离线验签，公钥在 `packaging/release-signing-keys.json`，验签失败严格拒止）；应用退出后由独立 `VWA-Setup.exe --apply-update --transaction <uuid>` WAL 事务引擎执行原子提交与失败回滚，并保留 `v4.0–v4.2.4` 切口兼容。详见 [更新协议](UpdateProtocol.zh-CN.md)。
- **任务状态与文件依赖**：`task_contract.py` 汇总各阶段回执并保护仍在使用的上游素材不被缓存清理误删，详见 [任务状态与文件记录](TaskContracts.zh-CN.md)。
