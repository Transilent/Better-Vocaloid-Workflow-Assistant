# Beta 2 后格式保真续作

基线为发布合并提交 `bdbe49beaebe47c4e4fde4e9dad4a42efab04356`。本分支 `dev/post-beta2-format-rounds-20261203` 专做第 5 项。第 1 项的原样另存和多轨失败防护由独立工作树负责。本分支若需要共同基础，只做可撤换的局部移植，回执须标明实验基础和依赖；项目 #1 的集成单独验收。原工程、音频、旧开发树及发行组件均作只读来源。测试只使用隔离副本，工程和音频留在本机。

## 差异与旧证据

旧工作从 `93c165b3601272e26528772810ba8e1fdc120efb` 开始，旧终点是 `4919c481b6a75102a102e6dd0729e01f5411291e`。`git diff --shortstat bdbe49b..4919c48` 显示 68 个文件，包含安装、组件清单、下载和语言准确性等差异。只移植当前轮必需路径。`main` 本地引用当时为 `56df07b`，缓存的 `origin/main` 为 `c1f2ef6`；基线以明确的发布合并 SHA 为准。Beta 2 的格式转换入口、转换服务、工作进程和测试都有现成调用路径，旧九轮验证需在该基线重新跑。

旧证据根 `C:/vwa/work/runs/20261203-format-fidelity-implementation`。后续回执列出实测代码提交和验证命令。

| 旧轮及提交 | 已有样本与可核对断言 | 回执和边界 |
| --- | --- | --- |
| 1 · `80d448d102eaa4a661d34a9cb9ed8a80669295b5` | 7 份真工程字节副本一致；ASAP 复杂谱重建读回差异被拦截 | `round1/acceptance.json`，由第 1 项负责重新验收 |
| 2 · `34e23dcdf088f1d094793cb43492b43cb33377f3` | Yamaha VSQX4 Starter 逐音消除 1.875 秒偏移；VSQX3 逐音回归；V6 119 音、175 BPM、两种归档 WAV SHA 一致 | `round2/acceptance.json`，未在 VOCALOID 4/6 回开试听，非 480 PPQ 与 VPRX AI 曲线待查 |
| 3 · `25ad959c460f06473bcc3350bd9926cbd460d2d8` | An Xiao SVP v126 保留 NUL+CRLF；SV2 衍生 UFData 改一词保住 6,121 音高点；USTX 兼容读取保住相对路径 | `round3/acceptance.json`，未在 Synthesizer V Studio 或 UFData 目标工具回开试听 |
| 4 · `bb299c88fa550a11d40b67915c3d57ca8f3b30fd` | ASAP 演奏和谱 MIDI SHA 一致；384 PPQ、59 档力度、CC/调号/端口；合成弯音剥离只改变指定事件 | `round4/acceptance.json`、`acceptance.py`，未在 DAW 试听 |
| 5 · `227e3a63fb2723f59de6b9b152181b5fde66bad2` | ASAP 原谱逐音指纹；两份 GTSinger 95 BPM 逐音时值和连音；MXL 包装对照，复杂谱重建受门禁 | `round5/acceptance-app.json`、`acceptance-music21.json`，未在记谱/调音宿主试听 |
| 6 · `cf2e1008f8e56061acfbdd1381c83a0f4647d745` | OpenUtau 0.10 的 3 个 SP、1 个 AP，1,132 原生项和掩码；0.6 空首轨；合成 WAV 验证媒体引用 | `round6/acceptance.json`、`verify-ustx.py`、`verify-ustx-offscreen.py`；公开 0.10 缺配套 WAV，未在 OpenUtau 试听 |
| 7 · `e232c6322c1939401db3d98d847d60cfa57e6858` | CeVIO AI 8/8.5、CS7、VoiSona 四份工程 12 条路线的逐音和拍速核对 | `round7/acceptance.json`、`verify-ccs.py`，未在 CeVIO/VoiSona 试听 |
| 8 · `0b7aa49e3e60008dd8d504be01e096f2711e598d` | 8 份 X Studio 模板，4,075 可见唱音；3 份另转 USTX；旧 SVIP 音量/气息独立读回，非零曲线来自合成对照 | `round8/acceptance.json`、`verify-xs.py`，未试听 |
| 9 · `4919c481b6a75102a102e6dd0729e01f5411291e` | X Studio 3.0.3 实机另存重开，802 个音量点随三音片段移 1,920 tick；宿主另存清除探针 AP | `round9/acceptance.json`、`check-host-outcome.py`，未试听；音量单位和 AP 保留没有写入承诺 |

## 执行顺序与门槛

1. **MIDI**。独立读回 SMF 类型、PPQ、分轨及有序绝对 tick/事件值，查全轨 SHA、抽轨、弯音、CC/RPN、力度、拍速及跨格式损失提示。用两份 ASAP 和带弯音合成夹具。旧轮 4 为移植参考。
2. **USTX**。原生全量/分轨、空轨、SP/AP、掩码与相对媒体，再查跨格式时序。用 public-mune 0.10、public-children 0.6 和合成实际 WAV。旧轮 3 和 6 的 USTX 补丁为参考。
3. **VSQX/VPR(X)**。对照 Starter、VSQX3 和 V6，分开验证预备小节、有效速度和内嵌 WAV。旧轮 2 为移植参考。
4. **SVP/UFData**。An Xiao v126 封装、SV2 衍生的 UFData 参数及改词后的未改轨，分别读回。旧轮 3 为移植参考。
5. **MusicXML/MXL**。复核真实钢琴和单声部声乐、主谱与容器、连音和跨格式速度。独立使用 music21；复杂多声部没有实证前保持门禁。旧轮 5 为移植参考。
6. **CCS**。四份宿主工程逐音核对拍号、速度和绝对时长，再跑合成小节边界。旧轮 7 为移植参考。
7. **SVIP3**。八份安装模板及 X Studio 宿主另存证据逐项重跑或复算。写入范围以已验证事实为限；音量的绝对坐标与终止点可验证，音量单位仍需标定，AP 保留不在承诺范围。旧版 SVIP 使用独立字段验证。DS/DSPX 和额外参数等有可重复证据再扩展。旧轮 8–9 为参考。

每轮从 Quick 格式转换入口走至少一条真实路线，记录输入原件与隔离副本 SHA、成品 SHA、第三方解析或独立读取断言和相对媒体结果。纯本轮代码提交后立即写入回执及下一步。发生可恢复失败先修复并重跑。若运行时无法核验、原始 SHA 改变、读回逐音/逐事件不符、或缺少证明某参数可保留的实测，停止该项承诺并记证据，继续独立路线。分别报告隔离单测、真实素材结构/时序或 DSP、离屏 Quick、宿主重开和真人试听。只在本地工作。

## 本次验证进度

- MIDI · 3a51f773c35f8331f11e1d2b0ed37cfcc88bd61f。Quick 离屏载入及保存已通过，验证时将同格式路径的互转库探测关闭。ASAP 演奏与配套谱的原件、副本及成品 SHA 分别为 ac997e788c8a4029ebd7b221e1839ce35c8e7c0c35b34b684ff0d633cbfbb9da 和 588d7096486bda2a12383ee8a46348cc7ec7335fbf9c50eba4dd5edc8bfd1860。独立 SMF 解析逐轨核对事件状态、值、次序、绝对 tick、PPQ。ASAP 演奏的 59 档力度和 384 PPQ 完整保留；配套谱的 5 CC、2 调号、2 端口完整保留。960 PPQ 合成拆轨保持设置轨、拍号、变速、RPN、踏板、力度与收音位置，仅删除指定弯音。真实 MIDI→USTX 报告 59 档力度与 Program Change 未迁移；该路只核实实际损失提示与输出读取。SMF 2/SMPTE 仍限定字节副本需求。MIDI 模块单测 8 项通过，完整子进程套件仍在运行。未做 DAW 宿主重开、真人试听或音频 DSP 检验。
- 复跑：在分支根设置 VWA_EXPORT_RUNTIME 为隔离目录的 dependencies/export，VWA_TEST_QT6_ROOT 为 runtime/qt6，QT_QPA_PLATFORM=offscreen，BVWA_TESTING=1。使用该目录下 dependencies/vocal2midi/python/python.exe -B C:/vwa/work/runs/20261203-post-beta2-format-rounds/midi/verify-midi-quick.py。原始回执同目录 acceptance.json。运行库复制源为 20261203-beta2-release/beta2-clean-setup，实测 Python 3.12.10、mido 1.3.3、Qt 6.10.3、LibreSVIP 2.9.2。
- 下一轮 USTX：局部复用 MIDI 原生写出的临时文件发布函数，分别验证原生结构与相对 WAV 路径、跨格式物理轨与逐音时间。项目 #1 尚无集成结论。

- USTX · 711985db33a74fa15535462213f378ec631863a9。Quick 离屏入口用两份真实源工程副本进行原生保存和转 MIDI。0.10 public-mune SHA 20ea84b3557794d2ed00918d6c371e1d2539cf0ee8ac3260ecac4ce6b60d7e81，原生 1,132 项与 4,008 个曲线点，同目录成品字节相同；跨目录的 WAV 引用解析到同一位置，公开样本缺该 WAV。独立 YAML 1.2 和 SMF 解析确认全部 6 个演唱轨的 1,128 个发声音符的键位、起止、拍号和速度；3 个 SP 和 1 个 AP 保留在原生工程，转换回执单列。0.6 public-children SHA 4191b1486bb9117379620d21c58659e6b479e8bd7e8f9aa0cc6a8d825287b40e，678 音与 47,129 曲线点，原生字节一致；4 条演唱轨逐音转 MIDI。合成 WAV 夹具核对路径、裁剪字段和 PCM 文件 SHA cca778bcb1b0e44af96ce59923e7b20bfb4c015a15aecbcf1a375b5a784a18c1。
- 复跑：沿用 MIDI 的隔离运行库环境，执行同一 Python -B C:/vwa/work/runs/20261203-post-beta2-format-rounds/ustx/verify-ustx-quick.py。结果见同目录 acceptance.json。USTX 专项 5 项、转换模块 8 项、端到端 2 项通过。USTX 调音 5 项中有 1 项日语汉字批量歌词读音失败，已用相同运行库在 3c8e87d 上复现（tuning-baseline.log）。MIDI 回执中的端到端 2 项已通过；库中没有独立 test_project_score_reader.py 测试文件。未在 OpenUtau 重开或试听。
- 下一轮 VSQX/VPR(X)：先查预备小节、归档有效速度与内嵌媒体，拦截时序读回不符的成品。

- VOCALOID · 16621045afd91179342ed09131352f9a132b71e0。Quick 离屏独立 XML/ZIP 解析六条路线：VSQX3 120 音、VSQX4 Starter 25 音同格式及转 VPRX、V6 119 音转 VPR 或 VPRX、V7 300 音同格式。各物理轨的键位、音符绝对起止 tick、有效速度、拍号和秒数相同。V6 成品均保持 175 BPM 和内嵌 WAV SHA 6aea408874463ef6ddd842340a8b95ce9029b7707d8399d988f93c2b45ed85a6，WAV 的片段起点不变。成品目录无额外 WAV。四份真源文件 SHA 复核不变，完整值与成品 SHA 见本轮回执。工作进程端到端 4 项通过，包括预备小节后换拍和启用全局速度的变体。
- 复跑：沿用 MIDI 的隔离运行库环境，执行同一 Python -B C:/vwa/work/runs/20261203-post-beta2-format-rounds/vocaloid/verify-vocaloid-quick.py。验收见同目录 acceptance.json。非 480 PPQ VSQX 重建与无法稳定匹配物理轨的 VPR 暂停发布成品。未核实 VPRX 原专有 AI/音素位置，也未在 VOCALOID 4、6、7 宿主回开或试听。
- 下一轮 SVP/UFData：用调音入口实际提交一处歌词更改，独立解析原版号、封装和曲线。

- SVP/UFData · f72841d77731e6a65abaa46768f5570bae494847。应用调音会话的导入、候选写入/验证及验证副本导出均执行。独立 JSON 对比各只改变一处歌词。An Xiao v126 源 SHA 2c8b2349ed953fd9b3d26f7ada48b505ca753d9cf4c8904cba2dfd6cd3975eea，保留 00 0d 0a 结尾；Quick 从 496 音中按首轨转 MIDI 的 192 音由独立 SMF 逐音核对起止与键位。SV2 衍生 UFData 源 SHA 97c37ce70ed8826413f6bca10bade04667795765f59801809775a9f8251b2781，首轨 6,121 个曲线点逐值一致，其他轨和 430 音几何不变。合成测试覆盖 BOM、NUL 顺序和损坏尾部，以及未知重复坐标拒绝。
- 复跑：沿用 MIDI 的隔离运行库环境，执行同一 Python -B C:/vwa/work/runs/20261203-post-beta2-format-rounds/svp-ufdata/verify-svp-ufdata.py。输出见 acceptance.json。ACE/UFData 测试 12、调音工作流 20、转换模块 9 项通过。未在 Synthesizer V Studio 或 UFData 目标宿主回开或试听。
- 下一轮 MusicXML/MXL：原谱先字节另存，跨格式对单声部验证逐音时值与速度，复杂多声部保持门禁。

- MusicXML/MXL · 1d8d4f44dfb196bf49cdf98363f590d6251faddd。Quick 离屏走四份工程。ASAP 双谱表原谱 SHA aa2330ea2a70913748e8d80f629047b0fc663da15ac6d73e068445d940a1bb75 原样保存，music21 10.1.0 的排版前谱面事件指纹与连音指纹相同，953 个谱面音高、923 个连音合并音高；Quick 拦截复杂谱跨格式。GTSinger 两份原谱字节一致，保留 21/15 个谱面音符、12/9 个歌词项和 2/1 道圆滑线。转 MIDI 和 USTX 后独立比较 14/10 个发声音符的键位、起止与 95 BPM。MXL 对照提取主谱字节与第一份原谱一致；含附属条目的容器不解包为原谱交付。合成曲验证 tick 1,920 的 150 BPM 在 USTX 成品中原位写出。
- 复跑：沿用 MIDI 的隔离运行库环境，VWA_TEST_MUSIC21 指向隔离的 music21 10.1.0（从标准夹具目录 music21-runtime 复制）。执行同一 Python -B C:/vwa/work/runs/20261203-post-beta2-format-rounds/musicxml/verify-musicxml-quick.py。验收含源、主谱及输出 SHA 见同目录 acceptance.json。MusicXML 专项 10 项及 258 项源码布局检查通过。未在记谱/调音宿主重开或试听。
- 下一轮 CCS：复核四份 CeVIO/VoiSona 的初始非 4/4 与拍速变化，并逐音读回三种目标。

- CCS · b727c1bd3791b13dc15fdd8c2a605ed7f0033c9b。Quick 离屏 4 份真实 CeVIO AI 8、AI 8.5、CS7 与 VoiSona，共 42 个歌唱音符、12 条 CCS/MIDI/USTX 路线。独立 XML、SMF 和 YAML 读回逐轨起止、键位、拍号和速度。AI 8 的 8/8→3/4 如实保留，VoiSona 5/16 起步、tick 3,600 变 4/4，速度在 0/960/3,840 tick 为 120/227/120 BPM。首音均在 tick 1,920。全组最大秒级边界误差约 1.084 微秒，发生在 MIDI 速度字段量化。输入源和隔离副本 SHA 同，路径与输出 SHA 见回执。
- 复跑：沿用 MIDI 的隔离运行库环境，执行同一 Python -B C:/vwa/work/runs/20261203-post-beta2-format-rounds/ccs/verify-ccs-quick.py。验收见同目录 acceptance.json。CCS 专项 3 项通过，包括合成首音 tick 0、拒绝无法精确映射的工程和源 SHA 变化。朗读轨及专有声库、表情由原工程保留，未在 CeVIO/VoiSona 重开或试听。
- 下一轮 SVIP3：重跑八份已归档模板副本及旧 SVIP，复算旧宿主另存和移位见证；跨格式限定已验证场景。

- SVIP3 · 6802a8915940c5ded9b6c22a1bae9077c97dc752。Quick 离屏用八份旧轮已归档安装模板的隔离副本，验证 3.0.0、3.0.1、3.0.3。独立 Protobuf、SMF/YAML 解析，MIDI 共 4,075 个可见唱音，另三份 USTX 共 1,729 音，逐轨键位、起止、拍号和速度一致；129 个休止及 104 个超出裁剪窗的音符未转成唱音。核对八份原归档副本及各自另一份存档的 SHA，所有输入保持原 SHA。跨格式仅开放 MIDI 和 USTX，当前没有 SVIP3 重建写入。三份旧二进制 SVIP 同格式重建后原始字段核对 1,431 个音的几何，实样没有非零音量和气息自动化；用合成独立双曲线验证两个通道及错写检测。
- 复算旧 X Studio 宿主证据：宿主写出的 802 个音量点和三音片段精确平移 1,920 tick，绝对坐标首尾 2,000/2,801→3,920/4,721，数值逐位相同，末点保留 -1。独立解码确认证据中 AP 探针 3→0。此轮读取旧宿主成品，未重新在 X Studio 内另存或试听。音量数值单位尚未标定，AP 保留不在承诺范围。
- 复跑：沿用 MIDI 的隔离运行库环境，执行同一 Python -B C:/vwa/work/runs/20261203-post-beta2-format-rounds/svip3/verify-svip3-quick.py。完整 SHA 和独立读回数据见 acceptance.json。X Studio 专项 3 项通过，i18n 检查通过。
- 下一步：在同一隔离分支汇总全部转换回归及交接证据。复杂多声部 MusicXML、DS/DSPX、超出已验证范围的参数和宿主听感继续等待可靠样本。

## 交接验收

- 七个顺序执行主题均有独立代码提交、可复跑命令、原件与成品 SHA 及 Quick 离屏入口回执。源工程和音频均为只读来源，验收采用隔离副本。回执根 C:/vwa/work/runs/20261203-post-beta2-format-rounds，汇总见 final/verified.json。
- 隔离测试通过 66 项，另通过架构守卫及项目/音频导出脚本。项目导出首跑缺 FFmpeg，用已验证 Beta 2 的同一二进制补齐并核对 SHA 后通过，保留首次日志和重跑日志。源码布局 258 项，语言目录中英日回退检查通过。另在前一提交复现 USTX 日语批量歌词 1 项失败，见 ustx/tuning-baseline.log。
- 真实素材结构与时序、PCM/内嵌 WAV 字节校验已覆盖。实际宿主重开只引用九轮历史 X Studio 证据，本轮对原始另存文件独立复算。真人试听和真实素材音频 DSP 未验。第 1 项集成仍独立，当前交付为本地分支。
- 后续集成入口：对照第 1 项最终的发布函数和另存入口，在获授权后处理重复发布逻辑并复跑本计划的回执脚本。VPR 多片段物理轨对应、非 480 PPQ VSQX 及复杂多声部谱保持既有门槛。额外 DS/DSPX 和 SVIP3 音量映射均等待可复算样本或宿主标定。
