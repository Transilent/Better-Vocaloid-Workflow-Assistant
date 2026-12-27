# VWA 4.x 本地 MCP

## 选择运行环境

- `lightweight_score`（Windows、macOS、Linux，Python 3.11+）可用 `uvx vwa-mcp --jobs-dir /path/to/jobs --exchange-root /path/to/exchange` 启动。缓存就绪后目标约 3 秒，首次下载耗时取决于网络。每首歌放在 jobs 的独立子目录，包含 `project.vwa.json` 或 `request.json`。交换目录须已存在。可用 `VWA_JOBS_DIR` 指定工程根目录，命令行优先。用 `song_ops` 检查、预览、编辑乐谱及撤销。
- `desktop_full`（Windows）使用下方本机命令，支持音频、AI 和交付。转换需 LibreSVIP 导出组件。可用 `VWA_DESKTOP_ROOT` 指定安装位置供只读检测。轻量进程不会自动切换或下载组件。用 `get_diagnostics` 查看可用工具和操作，遇到 `RUNTIME_REQUIRED` 时按提示手动配置。

> **Song-Level MCP 2.1** 固定暴露十个工具（源码约束 `src/vwa/mcp/*.py <= 500` 行）。离线歌曲命令与真人修音各自维护历史。按 [ADR-0007](adr/0007-whitebox-vocal-pivot-and-phrase-centric-editing.md)，VWA 已取消桌面 GUI 邮箱遥控桥，演进重心聚焦外部编辑器与纯文本大模型无法单独完成的**白盒人声声学处理、已有工程注入原唱、白盒风格卡片与渲染干声声学 Diff 质检**，详见[路线图](ROADMAP.md)与[贡献指南](../CONTRIBUTING.zh-CN.md)。

从 VWA 安装目录执行以下命令，生成客户端配置。VWA 使用现有 Python 和音频运行库。

    ./tools/Setup-AgentMCP.ps1 -ExchangeRoot ./exchange

源码开发可用 WorkerPython 参数指定维护环境中的便携 Python。ExchangeRoot 为可选的已有目录，用于打开和保存工程目录以外的文件。JobsDir 指定已有工程根目录，对应 `--jobs-dir`。ControlDirectory 为可选的已有目录，用于额外写出 vwa-mcp.json。将输出的 vwa 配置合并到支持本地 stdio MCP 的客户端。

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
| song_ops | 查看整首歌、调音、混音、比较成品、检查视频或回退操作。 |

使用项目路径和交换目录路径时，输出选择新文件名。运行失败时，工具返回结构化错误。已有歌姬和修音工程均可通过桌面程序打开。


## 歌曲命令

新建歌曲时，`run_preparation` 可选 `voice_mode`（dual、single）、`partition_policy`（raw、light_repair、strong_repair、preserve_unison）、`expression_tier`（notes_only、pitch_only、full_reference）、`project_formats`（如 `["svp","ustx"]`）和 `svp_version`（sv1_compat、sv2_native）。继续已有工程时沿用原准备请求。

将 `list_projects` 中的工程名或完整目录传给 `song_ops.project`。相对路径从歌曲目录解析；绝对路径限于工程或交换目录，嵌套的音轨路径同样受限。每个输出使用新文件名。

| action | args 和结果 |
| --- | --- |
| describe_capabilities | 列出可用操作与当前运行分层（`lightweight_score` / `desktop_full`）。 |
| inspect_song | 查看分轨、乐谱、准备阶段 M6A 表现力提案和宿主协商回执、版本、最近五次操作与 next_steps。 |
| inspect_phrases | 按权威分句查看乐句列表，同时返回 `lyric_display`（带标点汉字）与 `score_lyrics`（带空格拼音）、音域与核对预警；支持传 `attach_reference_lyrics` 挂钩汉字对照并重分句且 **100% 不改工程拼音**（跨平台轻量版可用）。 |
| arrange_phrase_styles | 声明式乐句级多风格编排与稀疏编译：支持 `default_style` + `assignments`（每段传 `phrase_indices`、`source`=`style`/`reference`/`blend`、`card`、强度与 `transition_ms`）与 `expression_density`（默认 `editable`），导出新工程副本并返回宿主能力协商回执（跨平台轻量版可用）。 |
| distill_style_card | 从选定 `phrase_indices` / `spans` 与可选原唱干声批量蒸馏白盒风格卡片 JSON（返回 8 项白盒手感特征与 `card_id`，并可保存至用户风格库供 `arrange_phrase_styles` 复用，需 `desktop_full`）。 |
| inject_reference_to_score | 对已有干净工程无损注入原唱白盒参数（100% 保留原音符与歌词不动，三级自动对齐），导出新工程副本与 `<output-stem>.injection_receipt.json`（需 `desktop_full`）。 |
| diff_rendered_vocal | 成品质检（原唱 vs 外部编辑器渲染干声）：自动完成全局偏移校准与响度匹配，逐句/逐音符诊断音准、颤音、抢拖拍、响度与气声偏差，返回带目标宿主通道名与具体音节的拟人可实操修复建议并保存 `render_diff_report.json`（需 `desktop_full`）。 |
| finalize_host_project | 宿主工程就绪门禁与便携打包：校验声库绑定（识别未绑定与 `Tianyi_CHN` 等默认占位）、音频引用便携性与静音伴奏轨、曲线密度与高危待核对项；支持绑定 `voicebank_name`、替换 `backing_audio` 并打包至相对目录 `package_dir`，诚实返回 `host_ready` 与阻断清单（跨平台轻量版支持同格式校验打包）。 |
| audit_score | 一键乐谱体检：估算曲目调式、检测稀疏副轨、幽灵碎音/音高跳变/歌词异常与曲线密度，返回可直接交由 `preview_edits`/`edit_notes` 确认的 `ready_operations`（跨平台轻量版可用）。 |
| rescue_tone_pitch | 用体检返回的音符 ID 或严重度筛选倒字，先以 `dry_run=true` 预览。正式写入会生成原生副本并复核音高线，可用 `undo_last` 撤销。 |
| audit_tone_alignment | 华语四声与粤语 `0243`/JyutFit 倒字协音只读体检：自动处理普通话变调与粤语多音词/入声，并结合 6 宿主原生音高线复核已补偿项，返回倒字点、候选声调与音高线修音提示（跨平台轻量版可用）。 |
| compare_lyrics | 带状 DP 汉字↔拼音逐字对照：传入 `reference_text`，返回一致率与逐字对齐状态（一致/错字/丢字/多字，跨平台轻量版可用）。 |
| inspect_tuning | 可用 anchor_offset 和 anchor_limit 控制锚点分页。默认打开活动工程或首个导出乐谱。可传 source、track_index（从 0 开始）、start_s、end_s、offset、limit（默认 50，最多 500）、include_curves，返回 `note_id`、`placement_id`、`editable_fields`、分页稀疏锚点与 `source_sha256`。 |
| edit_notes / edit_curves / batch / preview_edits | 通过无损 `ScoreEditEngine` 预览或提交稀疏音符/曲线编辑（覆盖 `svp`/`acep`/`ustx`/`vpr`/`vprx`/`vsqx` 原生稀疏 Codec；写操作建议传 `if_revision` 与 `command_id`）。 |
| apply_tuning | mode 选 reference、style 或 preserve。参考音频 source_audio 默认主唱或人声，双轨另需和声。风格需 style_path。可传 output、strength（0–1）及下列开关。 |
| inspect_mixdown | 查看混音参数、分轨、上次导出及实测指标。 |
| update_mixdown_and_render | 接受原生 request 或按轨道 ID 提交 track_updates，支持 gain_db、pan、offset_ms、mute、solo、deess。master_updates.target_lufs 用作目标记录。render 为 false 时只存设置。独奏或旁通导出须确认 keep_audition。可传 output_path。 |
| diff_mixdown | 比较 before_path 和 after_path，可附 instrumental_path 和 vocal_paths。返回综合响度、采样峰值、四频段能量、立体声宽度及差值。短片或静音的响度可能为空。 |
| preview_contact_sheet | 传 video_path 和 PNG output_path，可选 cols、rows、tile_width 和 timestamps_s。默认按时长的 5% 到 95% 取六帧。 |
| get_journal | 传 limit 或 since_seq 查看命令、song_revision 与 can_undo。 |
| checkpoint / list_checkpoints | 用 label、actor 和可选 asset_paths 保存当前工程，或列出可恢复的 checkpoint_id。 |
| restore_checkpoint / undo_last | 按 checkpoint_id 恢复工程，或撤销最近一次尚未撤销的修改。恢复操作本身也可以撤销。 |

### White-box song arguments

Use `inspect_tuning` with `compact=true` and `curve_summary_only=true` for paged notes
and per-channel density without anchor payloads. Read `bpm`, `ticks_per_second` (initial tempo),
`track_name`, `editable_fields` and track `placement_ids` once. For a first pass, call
`audit_score` with optional `source`, `track_index` and `reference_text`. Review its estimated
key, sparse secondary tracks, note anomalies and `curve_density`. Treat these as suggestions.
Pass selected `ready_operations` as `operations` to `preview_edits` before `edit_notes` on the same source.

Read `describe_capabilities.op_schemas` for note and curve operations. Use absolute `onset_s`
and elapsed `duration_s` in an update patch or add note, or supply `timebase="seconds"`
with `onset` and `duration`. Unknown fields and conflicting units fail validation.
On desktop, give `run_preparation` exactly one of `source`, `project` or `imported_stems`
(exchange paths for lead or vocals plus optional backing and instrumental). Check `stages`
and `artifact_changed` on resume. With `VWA_JOBS_DIR`, saved style cards use its `_style_library`.
Use the bundled Python from `VWA_DESKTOP_ROOT` and inspect `get_diagnostics` for effective
roots, `world_ready`, `export_runtime_ready` and `writable_check`.

Call `song_ops` with `project`, `action` and an `args` object. Discover the 28 actions with
`describe_capabilities` and check `available_song_actions` and `desktop_required_song_actions`.
Relative paths start at the song directory. Absolute inputs must stay in that directory or the
exchange root. Use a fresh song-local `output` with the source extension.

| Action | Keys in `args` |
| --- | --- |
| `audit_tone_alignment` | `source`, `track_index`, `language` (`auto`/`zh`/`yue`), `reference_text`, `include_rescued`, `min_severity` (`medium`/`high`/`info`) |
| `rescue_tone_pitch` | `source`, `output`, `track_index`, `language`, `reference_text`, `note_ids` (from audit) or `min_severity` (default `high`), `intensity` (`light`/`standard`/`strong`), `dry_run`, `if_revision`, `command_id`, `actor`, `note` |
| `inspect_phrases` | `source`, `track_index`, `voice`, `attach_reference_lyrics` (text, not a filename) |
| `generate_harmony_track` | `source`, `output`, `track_index`, `mode`, `key`, `scope`, `phrase_indices`, `min_pitch`, `max_pitch`, `min_note_ms`, `pitch_damp`, `loudness_db`, `soften_backing`, `onset_shift_ms`, `release_trim_ms`, `dry_run` |
| `arrange_phrase_styles` | `source`, `output`, `track_index`, `default_style`, `assignments`, `expression_density` |
| `inject_reference_to_score` | `source`, `output`, `audio_path` or `voice_sources` (voice to path), `strength`, `expression_options`, `expression_density` |
| `distill_style_card` | Required `name`, optional `source`, `reference_audio`, `track_index`, `phrase_indices`, `spans` (seconds), `tags`, `output_json`, `save_to_library` |
| `diff_rendered_vocal` | Required `rendered_audio`, optional `reference_audio`, `source`, `track_index`, `global_offset_s`, `transpose_semitones`, `save_report` |
| `finalize_host_project` | Optional `source`, `target_host`, `voicebank_name`, `backing_audio`, `package_dir`, `output`, `strip_silent_audio`, `strip_empty_vocal_tracks`, `max_pts_per_note`, `dry_run`, plus `actor`, `if_revision`, `command_id`, `note` |

`generate_harmony_track`, `arrange_phrase_styles`, `inject_reference_to_score` and `finalize_host_project` accept `actor`, `if_revision`, `command_id` and `note` for mutations.
Reuse the same ID and arguments for retries. On `revision_conflict`, read `get_journal` again.
For dual display, supply matching Hanzi for a score with pinyin notes. Unmatched text can fall back to score lyrics.
Use zero-based `phrase_indices` or `phrase_index` in each assignment. Set `source` (alias `mode`) to
`style`, `reference` or `blend`. A `card` can be a built-in ID, a saved `card_id` or a scoped file.
Optional controls are `strength`, `pitch`, `pitch_amount`, `dynamics`, `adherence` and `transition_ms`.
Density accepts `editable` (default), `dense` or `original`. Check the host mapping in `capability_negotiation`.
`inject_reference_to_score`, `distill_style_card` and `diff_rendered_vocal` require the desktop server (`finalize_host_project` runs in `lightweight_score` for same-host validation/packaging; cross-host conversion requires `LibreSVIP`). Injection rejects confidence below 0.8 before publication.

参考调音可选 dynamics、tension、breathiness、voicing、falsetto、mouth_opening、phoneme_timing、auto_breath。SVP 支持 loudness_compensation 和 calibration_applied。以返回的 capability_negotiation 为准，检查实际写入和降级项。

编辑参数包括 `source`、`operations`（或 `ops`）、`policy`、`dry_run`、`timebase`、`ppq`、`source_sha256`（或 `expected_source_sha256`）、`note` 和版本控制字段。比较歌词用 `compare_lyrics`，传 `reference_text`，可选 `source`、`track_index`、`compare_mode`、`write_mode`、`limit`。撤销上次撤销用 `undo_previous_undo`。

先保存并关闭桌面工程。用 inspect_song 取得 song_revision，再给调音、混音、恢复和撤销传入 if_revision 和唯一 command_id。断线重试使用相同 ID，幂等回执带 idempotent_replay。遇到 revision_conflict 时核对 expected_revision 和 actual_revision，重读后再决定是否提交新命令。每次修改或回退都增加版本。旧工具和桌面修改不参与此版本检查。快照恢复整个工程文档，保留磁盘上的导出文件，请避免同时写入。

例如，假设初始版本为 7，下列对象依次作为 song_ops 的参数传入。

```jsonl
{"project":"moon","action":"checkpoint","args":{"label":"副歌调整前"}}
{"project":"moon","action":"inspect_tuning","args":{"track_index":0,"start_s":45,"end_s":60,"limit":20}}
{"project":"moon","action":"apply_tuning","args":{"mode":"reference","strength":0.45,"if_revision":7,"command_id":"moon-ref-1"}}
{"project":"moon","action":"update_mixdown_and_render","args":{"track_updates":{"lead":{"gain_db":-1,"offset_ms":20}},"if_revision":8,"command_id":"moon-mix-1"}}
{"project":"moon","action":"undo_last","args":{"if_revision":9,"command_id":"moon-undo-1"}}
```

日常可直接要求助手“先查看这首歌的宿主回执，列出副歌缺失的表现力参数，再等我决定是否重做调音”，或“将主唱降低 1 dB 后另存，与上一版比较响度和临场区，最后把成片拼成六格图供我检查字幕”。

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
