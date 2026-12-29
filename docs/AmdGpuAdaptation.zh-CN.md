# AMD / Intel 显卡（非 N 卡）适配协作指南

[开发者总指南](DeveloperGuide.zh-CN.md) · [M4 真机 GPU 实测报告](archive/SeparationM4QualificationReport.zh-CN.md) · [架构说明](Architecture.zh-CN.md) · [贡献规范](../CONTRIBUTING.zh-CN.md)

本文档面向参与 VWA **跨厂商 Windows GPU（AMD Radeon 独显 / APU 核显、Intel Arc / 核显）** 验证与优化的协作者，记录 v4.1 已落地的跨厂商 ONNX 加速现状与后续值得贡献的真实缺口。

---

## 1. v4.1 当前 GPU 推理栈全景（已彻底退出 PyTorch 强制路线）

依据 [ADR-0006](adr/0006-production-hub-anti-nih-and-declarative-backends.md)，VWA 生产分离主线已全面转向**隔离 ONNX Runtime Worker**，旧版 6+ GB PyTorch CUDA 运行库已弃用，不再要求安装 PyTorch 即可在 NVIDIA / AMD / Intel 显卡上运行：

| 推理栈 | 覆盖功能 | 生产后端 | AMD / Intel 现状（v4.1） |
| :--- | :--- | :--- | :--- |
| **栈 1：分离专用隔离 WebGPU (`onnxruntime-webgpu`)** | Mel-Band RoFormer / BS-RoFormer ONNX 人声与和声分离（`separation_onnx.py`） | `WebGpuExecutionProvider` + 强制单块非有限值 CPU 回退 | **已落地并经实机验证**：已在 RTX 5070 与 **AMD Radeon 610M APU 核显** 完成真实硬件资格测试（详见 [M4 实测报告](archive/SeparationM4QualificationReport.zh-CN.md)）；自动检测 NaN/Inf 并安全回退 CPU |
| **栈 2：核心 ONNX Runtime (`onnxruntime-directml`)** | MDX 分离、RMVPE / SwiftF0 音高、GAME 音符检测、HubertFA / TiFA 对齐、RomajiASR、KashiG2P、Qwen3-ASR Encoder | `DmlExecutionProvider` (DXGI / DirectML) | **已可用**：支持 DXGI 适配器枚举、AMD/Intel/NVIDIA 识别与一键 CPU 回退并保留已完成分轨 |
| **栈 3：Qwen3-ASR LLM (`llama.cpp` GGUF)** | 中文 / 粤语 / 英语歌词识别大模型解码器 | `llama_backend`（`auto` / `cpu` / 原生后端 DLL） | **待更多 A 卡 / I 卡实机回归**：需验证不同 Adrenalin / Intel 驱动下的 Vulkan 显存占用与稳定性 |

---

## 2. 关键源码触点

| 文件 | 职责 |
| :--- | :--- |
| [src/vwa/preparation/separation_onnx.py](../src/vwa/preparation/separation_onnx.py) | 统一隔离 ONNX/WebGPU 分离 Worker、合约校验、有界滚动 OLA 与单块非有限值自动 CPU 回退 |
| [src/vwa/preparation/separation_registry.py](../src/vwa/preparation/separation_registry.py) | 声明式分离模型注册表、权重 SHA-256 与许可证门禁 |
| [src/vwa/preparation/mdx.py](../src/vwa/preparation/mdx.py) | 基础 MDX ONNX DirectML 分离（保持 `enable_mem_pattern = False` 与 `ORT_SEQUENTIAL`） |
| [src/vwa/app/runtime_devices.py](../src/vwa/app/runtime_devices.py) | DXGI 显卡枚举、推荐算力探测与线程配置桥 |
| [src/vwa/app/error_recovery.py](../src/vwa/app/error_recovery.py) | DirectML / WebGPU / CUDA 故障分类与一键 CPU 回退（保留已完成阶段） |
| [dependencies/vocal2midi2/inference/device_utils.py](../dependencies/vocal2midi2/inference/device_utils.py) | 底层 DXGI 枚举与 ONNX ExecutionProvider 选择 |
| [dependencies/vocal2midi2/inference/qwen3asr_dml/runtime.py](../dependencies/vocal2midi2/inference/qwen3asr_dml/runtime.py) | Qwen3-ASR `llama.cpp` 后端路由 |

---

## 3. 欢迎社区贡献的 GPU 专项任务

1. **更多真实显卡 WebGPU / DirectML 实测回执**：在 AMD RDNA2 / RDNA3 / RDNA4 独显（如 RX 6700 XT / 7800 XT / 9070 XT）、780M/890M 核显或 Intel Arc 显卡上运行 `tools/benchmark_separation_ablation.py --device webgpu` 与 `--device cpu`，核验 RTF、显存峰值与无 NaN 稳定性。
2. **FP16 vs FP32 WebGPU 图稳定性排查**：M4 实测发现部分外部导出的 FP16 ONNX 图在强制 WebGPU 下会产出 NaN/Inf；欢迎熟悉 ONNX Runtime WebGPU / WGSL 算子边界的协作者排查高质模型导出时的数值溢出节点。
3. **`llama.cpp` Vulkan 在 A 卡 / I 卡上的长时稳定性**：验证 Qwen3-ASR 连续多首批量准备队列下的显存释放与驱动稳定性。
4. **驱动异常识别补全**：在 `src/vwa/app/error_recovery.py` 补充更多 AMD Adrenalin / Intel 驱动重置错误码与友好提示（同步更新 `assets/i18n/{en,ja}/*.json`）。

---

## 4. 实机 PR 验收核对清单

提交涉及真实 GPU 后端改动的 PR 时，请在 PR 描述的 `real_material_dsp` 维度附上：
- 显卡型号、Windows 版本与驱动版本；
- 真实歌曲的 WebGPU / DirectML vs CPU 耗时（RTF）、峰值显存与输出数值有限性检查；
- 异常设备强制回退 CPU 的验证记录（无僵尸子进程残留）。
