# M4A 分离候选模型上游摸底与评估指南（2026-12-20）

## 1. 架构决策（Wrap，不自研训练/不引入 PyTorch）

继续沿用 VWA 的隔离 ONNX Runtime（WebGPU / CPU）子进程，**直接包裹（Wrap）现有 ONNX 导出模型**：
- 保留现有的居中周期 Hann 窗 STFT/iSTFT 变换，将整曲级 OLA 累加器统一替换为单分块有界滚动流式实现（`RollingOverlapAdd`），并收敛 `roformer_onnx.py` 中重复的双份 Worker 与子进程启动器；
- [ZFTurbo/MSS_ONNX_TensorRT](https://github.com/ZFTurbo/MSS_ONNX_TensorRT) 将 STFT 放在图外并在宿主侧依赖 PyTorch，[nomadkaraoke/python-audio-separator](https://github.com/nomadkaraoke/python-audio-separator) 也有特定后端的 RoFormer 依赖，二者均不适合作为 VWA 运行时依赖；
- [MVSEP 榜单数据](https://de2.mvsep.com/news/70?lang=en)覆盖多种模型变体，但不等价于 Windows WebGPU 跨显卡实测通过。

---

## 2. 三个候选模型上游核查结果

以下三款导出均使用 **44.1 kHz 双声道、FFT 2048**，宿主侧输入张量为 `[1, T, 4100]`（帧 × 频点 × 声道 × 实虚部），输出单个复数掩码 `[1, 1, 2050, T, 2]`；在 VWA 中统一使用显式声明的 `adapter: "stft_complex_mask"` + `mask_layout: "frames_major"`（先乘复数掩码再做 iSTFT，互补轨由减法导出）：

### ① Stage 1 总人声候选：`ViperX ep317`
- **架构纠偏**：[ZFTurbo 上游配置](https://github.com/ZFTurbo/Music-Source-Separation-Training/blob/main/configs/viperx/model_bs_roformer_ep_317_sdr_12.9755.yaml) 明确标定 `ep_317_sdr_12.9755` 为 **BS-RoFormer**（而 [Kimberley Jensen 的 Mel-Band RoFormer](https://github.com/KimberleyJensen/Mel-Band-Roformer-Vocal-Model) 是另一个不同权重）。未检索到 AU-ki 或 Acapellas 发布的 ep317 ONNX。
- **现有 ONNX 导出**：
  - [xycld/BS-RoFormer-ONNX](https://huggingface.co/xycld/BS-RoFormer-ONNX)：FP32 + 外部数据文件；
  - [clementoeee/bs-roformer-ep317-onnx](https://huggingface.co/clementoeee/bs-roformer-ep317-onnx)：已合并打包并将宽 `Split` 改写为 `Slice` 节点，上游报告可在 WebGPU 运行；参数为 `hop = 441`、`chunk_size = 352800`、`T = 801`。
- **协议风险**：导出仓库标为 MIT，但注明基于 MUSDB18-HQ 训练；商用或随安装包再分发前必须核清原始权重条款。

### ② Stage 2 主伴唱（Karaoke）候选：`aufr33 / viperx Karaoke`
- **现有 ONNX 导出**：[Project42/mel-band-roformer-karaoke-webgpu](https://huggingface.co/Project42/mel-band-roformer-karaoke-webgpu)（及其镜像 [Acapellas/mel-band-roformer-karaoke-webgpu](https://huggingface.co/Acapellas/mel-band-roformer-karaoke-webgpu)）对应 [bdsqlsz/mel_band_roformer_karaoke_aufr33-ONNX](https://huggingface.co/bdsqlsz/mel_band_roformer_karaoke_aufr33-ONNX)（SDR 10.1956）。浏览器 WebGPU 图已改写宽 `Split` 与 `Einsum`；参数为 `hop = 441`，在总人声上预测主唱掩码。
- **协议风险**：导出卡标注 MIT，但原始 checkpoint 的商用与再分发授权仍未最终核实。
- **对照建议**：保留 [becruily/bs-roformer-karaoke](https://huggingface.co/becruily/bs-roformer-karaoke) 作为独立对照组。

### ③ Stage 1 总人声候选：`BS-PolarFormer`
- **现有 ONNX 导出**：[ZFTurbo v1.0.20](https://github.com/ZFTurbo/Music-Source-Separation-Training/releases/tag/v1.0.20) 引入极坐标位置编码；[bgkb/bs_polarformer](https://huggingface.co/bgkb/bs_polarformer) 发布了 [WebGPU 导出文件](https://huggingface.co/bgkb/bs_polarformer/tree/main)（在 [convert_to_onnx.py](https://huggingface.co/bgkb/bs_polarformer/blob/main/convert_to_onnx.py) 中级联改写了 `Split`/`Concat`）。
- **关键推理参数**：务必使用模型段的 [`stft_hop_length = 512`](https://huggingface.co/bgkb/bs_polarformer/blob/main/model_bs_polarformer_float16.yaml)（不要误用音频段里的 441），并按 [run_onnx_inference.py](https://huggingface.co/bgkb/bs_polarformer/blob/main/run_onnx_inference.py) 清零直流分量（`zero_dc: true`）。
- **协议风险**：导出仓库标注 MIT，但捆绑或商用前需核实 [原始权重授权范围（Issue #259）](https://github.com/ZFTurbo/Music-Source-Separation-Training/issues/259)。

---

## 3. 本机验证准入要求

- 本轮仅完成架构落地与上游核查，**尚未下载、校验或扶正任何候选权重**；`components/roformer-onnx.json` 与默认 UI 预设保持不动。
- 实测优先选用已做 WebGPU 图改写的 ONNX 文件：先跑 `--inspect-onnx` 查算子与固定维度，再在真实 NVIDIA / AMD / Intel 设备上**分别对比纯 CPU 与强制 WebGPU**（仅靠 `auto` 自动回退不能算 WebGPU 过关），最后对响度匹配的 15 秒困难片段做真人盲听。

---

## 4. 本机六组对照评测命令

先确认已安装现有的 `Duality` 与 `BS-RoFormer Karaoke ONNX` 组件；将下载并核验后的三个 ONNX 文件放在 `local/` 目录下，同目录新建 `local/candidates.json`（核验完文件后补齐 `sha256`，如需匹配 YAML 可填 `config_path`）与 `local/clips.json`（如 `[{"id":"clip1","audio_path":"mix.wav","duration_sec":15}]`）。运行前先用 `--inspect-onnx` 核对各模型固定时间维（下列 `chunk_size: 352800` 为基准示例）：

```json
{
  "models": {
    "viperx_ep317_vocals_onnx": {"model_path": "ep317.onnx", "adapter": "stft_complex_mask", "license": "MIT"},
    "aufr33_viperx_karaoke_onnx": {"model_path": "karaoke.onnx", "adapter": "stft_complex_mask", "license": "MIT", "chunk_size": 352800},
    "bs_polarformer_vocals_onnx": {"model_path": "polar.onnx", "adapter": "stft_complex_mask", "license": "MIT"}
  },
  "presets": {
    "local_pair": {"pass1": "viperx_ep317_vocals_onnx", "pass2": "aufr33_viperx_karaoke_onnx"}
  }
}
```

```powershell
$py = (Get-Content ../paths.json -Raw | ConvertFrom-Json).python
foreach ($name in 'ep317','karaoke','polar') {
    & $py -B tools/benchmark_separation_ablation.py --inspect-onnx "local/$name.onnx"
}
& $py -B tools/benchmark_separation_ablation.py `
    --manifest local/clips.json `
    --candidate-config local/candidates.json `
    --models duality_karaoke duality+aufr33_karaoke viperx_ep317+bs_roformer local_pair polarformer+bs_roformer polarformer+karaoke
```
