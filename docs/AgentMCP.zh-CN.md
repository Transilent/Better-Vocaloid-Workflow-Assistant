# VWA 4.x 本地 MCP

> 演进规划：当前 MCP 已深度支持真人修音闭环（`chorus_ops`）与基础全曲工具；后续将在 **v4.2（M7 · Song-Level MCP 2.0）** 基于 Qt-free 共享歌曲命令层扩展全曲准备/调音/混音客观 Diff/PV 操控与单写入者桌面 GUI Command Bridge，详见 [路线图](ROADMAP.md) 与 [贡献指南](../CONTRIBUTING.zh-CN.md)。

从 VWA 安装目录执行以下命令，生成客户端配置。VWA 使用现有 Python 和音频运行库。

    ./tools/Setup-AgentMCP.ps1 -ExchangeRoot C:\VWA-Exchange

源码开发可用 WorkerPython 参数指定维护环境中的便携 Python。ExchangeRoot 为可选的已有目录，用于打开和保存工程目录以外的文件。ControlDirectory 为可选的已有目录，用于额外写出 vwa-mcp.json。将输出的 vwa 配置合并到支持本地 stdio MCP 的客户端。

| 工具 | 用途 |
| --- | --- |
| list_projects | 列出歌曲工程。传入列表中的 project 路径可查看详情，也可直接调用 get_project_summary。 |
| run_preparation | 从 B 站来源或本地音频新建并处理歌曲，或用 project 继续已有准备。 |
| convert_score_project | 将 source 转成 target_format，可指定 output_dir。 |
| apply_tuning_style_and_export | 将 style 唱腔风格应用到 source，另存为 output。 |
| analyze_and_correct_chorus | 使用已有修音工程中的参照乐谱修正音高、节奏或两者，并另存为 output。 |
| chorus_ops | 在一个 .vwachorus 中查询、试听、选段、修复、精调、复测和撤销。先调用 describe_capabilities。 |
| export_mixdown | 使用原生混音请求导出 WAV。请求含 instrumental_path、vocals、output_path 及混音参数。 |
| package_delivery | 从当前工程已保存的成品和交付文案生成发布资料包。 |
| get_diagnostics | 查看版本与近期操作摘要。 |

使用项目路径和交换目录路径时，输出选择新文件名。运行失败时，工具返回结构化错误。已有歌姬和修音工程均可通过桌面程序打开。


## 真人精修与试听

`chorus_ops` 的 source 指向工程，action 为下列操作名，args 为参数对象。源码树也可用 `tools/vwa_chorus_cli.py <工程> <操作> --args-file <UTF-8 JSON>`。使用具备 VWA 依赖的 Python 并加 `-B`。MCP 中的路径需在工程或交换目录内，包括嵌套的候选和批量操作。

### 推荐流程

1. `status` 取得轨道 ID 和 revision。用 `checkpoint` 保存基线。写入操作可传 if_revision 以拒绝过期的修改。尽量由一个写入方维护工程。CLI 不会替换桌面内存中的未保存工程。
2. `detect_artifacts` 对单轨窗口返回疑似削波、脉冲和低频冲击。按风险提示试听。起音和低音也可能被标记。不要直接批量采用全部提示。
3. `scan_recordings` 对 path 文件夹下的 WAV、FLAC 和 AIFF 建立本地声学指纹。可用 prefix 过滤歌手，按文件内容复用缓存。扫描只读。后续 `find_takes` 传相同文件夹，或省略 path 使用工程中已导入的备选轨。
4. `find_takes` 接受 track、start、end、limit、prefix、context_s、lyrics、language。先比较声学轮廓，再看相位、电平、接缝与削波。context_s 取 0–12 秒，使用选区后续音频辨别相同旋律。开头有明显空洞的选区可尝试 6 秒。可选歌词比较使用本机 ASR，语言为 zh、yue、ja、en。短句和拖腔有误识别风险，transcript 含少量后续歌词。score 只供排序，不代表正确概率。coverage 为估计有声覆盖，clipped_windows 为选段前时轴上的疑似削波窗口。检查是否应在破损前切换另一条录音。
5. 将候选的 select 对象复制到 `render_ab_matrix` 的临时 ops 中并补入 action 为 select_take。试听满意后将同一对象作为 `select_take` 参数，同时传入基线 if_revision，也可放入 `batch` 的 ops。保存源片段位置、增益和独立淡化，实际写入区间见 seam。相邻智能选段直接彼此交叉淡化。默认清除被替换区间的旧音高、音符拆并、修复和音节增益。clear_pitch=false 可保留音高与拆并。
6. `repair_region` 使用 kind 为 declip、depop 或 declick，strength 取 0–1。declip 只估算短平台，depop 衰减选区低频，declick 对明确标出的不超过 1 ms 的脉冲插值。同一轨道同一区域再次修复会替换上一次修复。用 `clear_region` 的 kind=repair 清除。保留源文件。
7. `protect_region` 恢复并锁定选区的演唱音高。局部修音可调用 `nudge_pitch`，例如 `{"track":"v1","time":14.3,"width_ms":45,"offset_cents":25}`。width_ms 为高斯曲线标准差，作用范围为中心两侧各 4 倍标准差，遇到保护区跳过。避免对未复核的新演唱沿用旧曲线。
8. `measure_rendered` 对实际渲染后的单轨重新提取 RMVPE。可选 compare_prediction=true 比较修音计划与渲染后音高。include_f0=true 才返回有声帧明细。report_accuracy、inspect_window 是选段后基频叠加计划修音量的预测。两类结果均不能代替听感。
9. `get_changes` 返回近期 CLI/MCP 修改记录，默认 5 项，可传 since 版本和 limit。写操作可附 note 保存取舍理由。音频留在本地，只将最有争议的几秒发送给能听音频的 Agent。审阅历史存放在工程同级的隐藏 history 文件夹中，已有工程可用 undo、restore 回退。

### 时间与试听

新精调动作的 start、end、time 使用工程秒。source_start 使用候选源文件秒。旧 set_pitch_curve 和音节增益使用主轨素材秒。工程时间经过时序编辑映射后可能对应不同素材区间，跨不连续点的修改请拆成连续选段。指定 source_start 时，默认仍在附近寻找相位合适的位置。要精确指定边界，传 refine=false 和 search_ms=0。fade_ms 可传左右淡化毫秒数组，gain_db 可覆盖自动电平。

render_clip、render_ab_matrix、measure_rendered 和 detect_artifacts 支持 raw 原主轨、comp 选段后、original 录音修复后，以及 pitch、timing、processed。processed 包含修音工程处理，未经过后续混音台。局部渲染保留完整相连音高片段及增益依赖，有时序变形的轨道使用整轨路径确保一致。对比可传 match_lufs，统一低于峰值上限，片段至少 400 ms。极短片段用 match_rms_db。下例为不提交工程的对比参数。

```json
{
  "start": 9.6, "end": 14, "tracks": ["v1"], "include_backing": false,
  "output_dir": "auditions", "match_lufs": -22,
  "candidates": [
    {"label": "原录音", "variant": "raw"},
    {"label": "现有曲线", "engine": "signalsmith"},
    {"label": "周期同步", "engine": "cycle"},
    {"label": "局部微调", "engine": "cycle", "ops": [
      {"action": "nudge_pitch", "track": "v1", "time": 11.7, "width_ms": 42, "offset_cents": -18}
    ]}
  ]
}
```

候选只改内存中的副本。引擎对照需要工程已有非零音高曲线。使用 `set_pitch_engine` 设置 engine 为 cycle 才会保存该实验引擎。auto 沿用既有行为。
