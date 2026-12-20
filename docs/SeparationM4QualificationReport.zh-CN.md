# M4 分离候选模型真机 WebGPU 资格检验与真实素材消融报告

> 测试日期：2026-12-20  
> 仓库基线：`2c1aaf0`（M3 声明式 ONNX 注册表 + 有界滚动 OLA）+ 本轮 M4 真机加固补丁  
> 硬件环境：**NVIDIA GeForce RTX 5070 Laptop GPU** + **AMD Radeon(TM) 610M**，Windows 11，便携 Python 3.12，隔离运行库 `onnxruntime-webgpu 1.27.0`  
> 原始评测产物：`C:\vwa\work\runs\m4-ablation-20261220\`（`webgpu_qualification.json`、`ablation_report.json`、`ablation_report.md`）  
> 响度匹配匿名盲听包：`C:\vwa\work\runs\m4-blind-listening-20261220\`

---

## 一、核心结论（一句话版）

**不扶正任何一款当前社区第三方的 WebGPU 候选 ONNX 权重进入 VWA v4.1 默认生产预设；现有生产组合 `duality_karaoke`（`Duality+KARA2` + `BS-RoFormer Karaoke ONNX`）在真机 Windows WebGPU 稳定性、推理速度与真值多轨 SI-SDR / 串音抑制上全面胜出。**

实测给出的三条硬证据：
1. **稳定性红线**：`bgkb/bs_polarformer`（`polar_webgpu_fp16.onnx`）与 `Project42/mel-band-roformer-karaoke-webgpu`（`karaoke_fp16.onnx`）在 RTX 5070 强制 `WebGpuExecutionProvider` 下分别于第 2、第 3 个分块输出 **非有限值（NaN/Inf）**，无法通过 Windows WebGPU 资格检验；
2. **可用性红线**：`clementoeee/bs-roformer-ep317-onnx`（`ep317.onnx`）虽能在强制 WebGPU 下 0 回退完成，且第一阶段总人声 SI-SDR 比 `duality_kara2` 高 `+1.89 dB`（`14.722` vs `12.833 dB`），但当前 FP32 ONNX 图在 RTX 5070 WebGPU 上推理 15 秒片段耗时 **649.19 秒（RTF = 43.28x）**，比 `duality_kara2`（`6.17 秒`，`RTF = 0.41x`）慢 **105 倍**，且端到端级联 `BS-RoFormer Karaoke` 后的主唱/和声 SI-SDR（`5.33 / 5.22 dB`）反而低于现有 `duality_karaoke`（`6.24–6.33 / 6.04–6.11 dB`）；
3. **主唱完整性红线**：`duality + aufr33_viperx_karaoke`（`auto` 第 0 块非有限回退 CPU，`RTF = 36.87x`）在 `gt_duality_30s` 上虽然把 `backing_into_lead` 压到 `0.00026`，但**主唱有声帧召回率暴跌至 `36.9%`**（对比 `duality_karaoke` 的 `89.3%`），主唱 SI-SDR 暴跌至 `1.62 dB`，属于典型的“过度切和声连主唱一起切碎”。

---

## 二、候选模型文件校验与 `--inspect-onnx` 实测张量契约

三款候选权重均下载自 HuggingFace 固定 commit 并完成本地 SHA-256 校验（未写入 `components/roformer-onnx.json`）：

| 模型 ID | 上游仓库与固定 Commit | 文件名与大小 | SHA-256（已校验） | 实测输入张量 | 实测输出张量 | WebGPU 敏感算子扫描 |
|---|---|---|---|---|---|---|
| `viperx_ep317_vocals_onnx` | `clementoeee/bs-roformer-ep317-onnx` `@df961e9e` | `ep317.onnx`（644,725,043 B） | `f478ec00943d1ea9c03af66bbf4f94d2e05dff28ba1348ec46836e7d05de8d53` | `input: [1, 801, 4100]` (`float32`) | `output: [1, 1, 2050, 801, 2]` (`float32`) | `Split`, `Concat` |
| `aufr33_viperx_karaoke_onnx` | `Project42/mel-band-roformer-karaoke-webgpu` `@e369d3ad` | `karaoke_fp16.onnx`（460,432,035 B） | `a733bd2319e736d0f11483bcb655997c889e3c41536b01c2409df31fe4b71b3e` | `stft_features: [B, T, 4100]` (`float32`) | `mask: [B, D1, 2050, T, D4]` (`float32`) | `Split`, `Concat`, `ScatterND` |
| `bs_polarformer_vocals_onnx` | `bgkb/bs_polarformer` `@9158719e` | `polar_webgpu_fp16.onnx`（108,302,219 B） | `51015f20d3b2d981eaad706a442b1ce00967826aef2638b324029ca240bd197e` | `stft_features: [B, T, 4100]` (`float32`) | `mask: [B, 1, 2050, T, 2]` (`float32`) | `Concat`, `Einsum` |

**本轮发现并修复的真实代码/契约问题**：
1. 尽管两个候选文件名带 `fp16`，实测三者 ONNX 入口/出口张量类型均为 `tensor(float)`（内部权重 FP16 计算）；
2. `PolarFormer` 官方 YAML 实际指定 `chunk_size = 588800`、`stft_hop_length = 512`、`zero_dc = true`，已同步到 [separation_registry.py](file:///C:/vwa/workspace/vwa/src/vwa/preparation/separation_registry.py)；
3. 针对 WebGPU 中途输出 NaN/Inf 的真实故障，在 [separation_onnx.py](file:///C:/vwa/workspace/vwa/src/vwa/preparation/separation_onnx.py) 增加逐分块非有限值硬校验：强制 `device='webgpu'` 时立即诚实报错，默认 `device='auto'` 时于精确分块回退 CPU 并记录 `fallback_chunk` / `fallback_reason` / `inference_sec`；
4. 在 [separation_ablation.py](file:///C:/vwa/workspace/vwa/src/vwa/preparation/separation_ablation.py) 与 [benchmark_separation_ablation.py](file:///C:/vwa/workspace/vwa/tools/benchmark_separation_ablation.py) 增加 `--device auto|webgpu|cpu` 透传，并在 [separation_audition.py](file:///C:/vwa/workspace/vwa/src/vwa/preparation/separation_audition.py) 让 `duality` / `duality_karaoke` 与候选组合共享不可变 `pass1` 缓存及逐阶段遥测。

---

## 三、真机强制 WebGPU vs CPU 资格检验（15 秒真实音频 `gt_duality_30s`）

| 模型 | 强制 `webgpu` 状态 | WebGPU 推理耗时 / RTF | 分块统计（GPU/CPU） | CPU 推理耗时 / RTF | WebGPU vs CPU 数值一致度 | 滚动 OLA 峰值缓冲 |
|---|---|---:|---|---:|---|---:|
| **`duality_kara2`**（生产） | **PASS（0 回退）** | **6.17 s / 0.41x**（冷加载 5.81s） | 5 / 0 | 36.55 s / 2.44x | **SNR 50.68 dB**（总人声）/ **47.23 dB**（和声），`rms_diff = -73.8 dB` | `484,659` 帧 |
| **`bs_roformer_karaoke_onnx`**（现有精修） | **PASS（0 回退）** | **20.38 s / 1.36x**（独享 GPU；并发 MDX 时 67.34s） | 13 / 0 | 457.72 s / 30.51x | **SNR 51.02 dB**（主唱），`rms_diff = -77.9 dB` | `440,832` 帧 |
| `viperx_ep317_vocals_onnx`（候选） | **可用但极慢（0 回退）** | **649.19 s / 43.28x**（冷加载 2.92s） | 6 / 0 | 未跑（WebGPU 已 105x 慢于 Duality） | — | `352,800` 帧 |
| `aufr33_viperx_karaoke_onnx`（候选） | **FAIL（第 3/6 块非有限值）** | 失败（`auto` 第 0 块即转 CPU，RTF 36.87x） | 触发 NaN/Inf | 触发回退可跑完（~553s） | — | `352,800` 帧 |
| `bs_polarformer_vocals_onnx`（候选） | **FAIL（第 2/5 块非有限值）** | 失败（`Invalid separated audio`） | 触发 NaN/Inf | — | — | `588,800` 帧 |

> 注：所有通过的模型 `sum_max_error = 2.98e-8`，滚动 OLA 峰值缓冲严格锁定在单分块 `O(chunk_size)`（约 2.7–4.5 MB/声道）。

---

## 四、真实素材受控消融评测（12 首真实素材 × 4 策略，共 148 个单元）

### 4.1 样本对齐多轨真值对照：`gt_duality_30s`（中文双轨和声真值，15s）

> 注：严格区分**数学互补残差**（所有方案均 `< -151 dB`，仅代表 `lead + backing ≈ vocals` 的代数一致，不代表听感好坏）与**感知/串音质量指标**。

| 模型组合 | 策略 | 总人声 SI-SDR | 主唱 SI-SDR | 和声 SI-SDR | 主唱召回 | 和声召回 | 和声漏入主唱 `backing_into_lead` | 实际执行设备 |
|---|---|---:|---:|---:|---:|---:|---:|---|
| `dual`（MDX） | `raw` | — | `0.37 dB` | `4.34 dB` | `75.9%` | `79.5%` | `0.01462` | DirectML |
| `duality`（三轨） | `raw` | `12.83 dB` | `5.73 dB` | `5.36 dB` | **`92.6%`** | `82.3%` | `0.02185` | **WebGPU** |
| `duality`（三轨） | `repair` | `12.83 dB` | `5.77 dB` | `5.39 dB` | `92.6%` | `82.3%` | `0.02204` | **WebGPU** |
| **`duality_karaoke`**（现和声精修） | **`raw`** | `12.83 dB` | **`6.24 dB`** | **`6.04 dB`** | `89.3%` | **`92.2%`** | **`0.00190`** | **WebGPU** |
| **`duality_karaoke`**（现和声精修） | **`repair`** | `12.83 dB` | **`6.33 dB`** | **`6.11 dB`** | `89.2%` | `92.1%` | `0.00194` | **WebGPU** |
| `viperx_ep317 + bs_roformer`（候选） | `raw` | **`14.72 dB`** | `5.33 dB` | `5.22 dB` | `90.5%` | `91.2%` | `0.01349` | WebGPU（极慢 670s） |
| `duality + aufr33_karaoke`（候选） | `raw` | `12.83 dB` | `1.62 dB` | `3.20 dB` | `36.9%`（严重误切） | `92.8%` | `0.00026` | CPU 回退（553s） |

- **另两组真值素材摘要**：
  - `gt_pop_dual_16s`（样本对齐流行双轨）：`duality_karaoke` 将和声召回率从 `33.0%`（MDX）/ `34.2%`（Duality）大幅拉升至 **`96.8%`**，活跃重叠度从 `0.397` 降至 **`0.099`**，主唱 SI-SDR 保持 `24.7 dB`；
  - `gt_ja_vocal_14s`（日语总人声真值）：`dual` 总人声 SI-SDR `26.11 dB`，`duality` `15.89 dB`（轻配器独唱场景内置 MDX 依然不弱）；
  - `gt_multitrack_zh_30s`：该夹具为混音对齐测试素材，原混音与干声参考存在刻意时间偏移（导致所有模型波形级 SI-SDR 为 `-51 dB`，已剔除对齐偏差干扰，不纳入 SI-SDR 横评；其帧级主唱召回率为 `duality_karaoke 88.2%` > `duality 87.9%` > `dual 86.3%`）。

### 4.2 8 首真实非真值歌曲（中/日/粤/重和声组合）的后处理策略影响

| 模型 | 策略 | 活跃重叠度均值 | 主唱 F0 漂移（相对于 `raw`） | 15s 起音数变化（相对于 `raw`） | 平均 RTF（含缓存切换） |
|---|---|---:|---:|---:|---:|
| `dual`（MDX） | `raw` / `keep_unison` | `0.3522` | `0.00 cents` | `0.00` | `0.10x`（首跑 `5.11x`） |
| `dual`（MDX） | `limited` | `0.3570` | `0.93 cents` | `0.00` | `0.27x` |
| `dual`（MDX） | `repair` | `0.3572` | `2.46 cents` | `0.00` | `5.11x`（首跑） |
| `duality`（WebGPU） | `raw` / `keep_unison` | `0.3298` | `0.00 cents` | `0.00` | `0.05x`（首跑 `0.82x`） |
| `duality`（WebGPU） | `limited` | `0.3296` | `5.31 cents` | `0.00` | `0.12x` |
| `duality`（WebGPU） | `repair` | `0.3215` | **`13.17 cents`** | `0.00` | `0.82x`（首跑） |
| `duality_karaoke`（WebGPU） | `raw` / `keep_unison` | `0.3587` | `0.00 cents` | `0.00` | `0.05x`（首跑 `2.10x`） |
| `duality_karaoke`（WebGPU） | `limited` | `0.3521` | `2.17 cents` | `-0.88` | `0.13x` |
| `duality_karaoke`（WebGPU） | `repair` | `0.3449` | `6.02 cents` | **`-2.50`** | `2.10x`（首跑） |

**重要工程洞察**：
- 在 `duality` 与 `duality_karaoke` 这类较干净的新模型上，强行叠加 `repair` 对真值 SI-SDR 仅带来 `+0.04 ~ +0.08 dB` 极微弱增益，却会在真实歌曲上引入 `6.0 ~ 13.2 cents` 主唱 F0 漂移并平均减少 `2.5` 个起音/15s；
- M1–M2 已将 `raw` / `limited` / `repair` / `keep_unison` 全部开放给用户并支持 0 重算 15 秒对比试听，后续经盲听确认后可评估将 `duality_karaoke` 档默认后处理收敛为 `limited` 或 `raw`。

---

## 五、授权与准入判定 + 下一步建议

| 候选模型 | WebGPU 资格 | 客观质量 | 原始权重再分发授权 | M4 准入结论 |
|---|---|---|---|---|
| `duality_kara2`（现有） | **PASS**（0.41x） | 优（主唱召回 92.6%） | Apache-2.0（已核验） | **维持默认高质三轨推荐** |
| `duality_karaoke`（现有） | **PASS**（2.10x 含二段） | **综合第一**（串音降 11.5x） | 现有实验组件已托管 | **维持和声精修推荐** |
| `viperx_ep317_vocals_onnx` | **REJECT**（RTF 43.3x 过慢） | Stage1 +1.89 dB，但级联反降 | MUSDB18-HQ 原始权重条款待核 | **不扶正**（除非未来获得 FP16 + WebGPU 图优化导出） |
| `aufr33_viperx_karaoke_onnx` | **REJECT**（WebGPU 输出 NaN） | 主唱召回暴跌至 36.9% | 原始权重商用/再分发未核实 | **淘汰** |
| `bs_polarformer_vocals_onnx` | **REJECT**（WebGPU 输出 NaN） | 未完成有效 WebGPU 输出 | 原始权重授权范围未核实 | **不扶正**（等上游修复 FP16 WebGPU 数值溢出与授权明确） |

### 真人盲听验收指引（Human Listening Gate）
已生成 4 首代表性素材的响度匹配 15 秒匿名盲听包：
- 路径：`C:\vwa\work\runs\m4-blind-listening-20261220\`
- 内容：`gt_duality_30s`（7 套方案 A–G）、`gt_multitrack_zh_30s`（5 套 A–E）、`gt_pop_dual_16s`（5 套 A–E）、`local_zh_group`（5 套 A–E，真实重和声中文组合）
- 说明与封存对照键：`README.txt` 与 `BLIND_KEY_DO_NOT_PEEK.json`。请先听 WAV 打分后再对照揭晓，再最终决定是否调整默认 `partition_policy`（例如默认改为 `limited`）或直接进入 M5 / v4.1 发版准备。
