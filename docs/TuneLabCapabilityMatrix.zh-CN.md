# TuneLab 本机能力矩阵

2026 年 12 月 21 日，在 Windows x64、.NET 8.0.24 上实测 TuneLab **2.1.0（b57bc06）**。发现 TuneLab.exe 和 TuneLab.Cli.exe，仅启动后者。每次探测在临时目录下创建独立的 `TUNELAB_DATA_DIR`，复制样本后运行，结束时清理。结果只描述空白配置，不能据此推断用户日常配置中有哪些声库。

使用 VWA 随附的 LibreSVIP 按兼容版本 1 生成 .tlpx。Lead 轨有两个音符，起点为 480 和 960 tick，各长 480 tick，音高为 MIDI 60、62，歌词均为 la。

## 命令实测

所有命令均带 `--headless`。最后两项另加 `--project <样本副本>`。除首行外，标准错误均为空。

| 命令 | 退出码 | 输出摘要 |
| --- | ---: | --- |
| `--help` | 2 | 标准错误提示无界面模式需要具体命令，标准输出仍列出命令组及 `tunelab mcp` |
| `app info --json` | 0 | 版本和构建号如上，数据目录指向沙箱，hasEditor 为 false |
| `project export --help` | 0 | 内置 tlp、tlpx，其他格式取决于扩展。本次只查帮助 |
| `project export-audio --help` | 0 | 按扩展名导出 WAV、MP3、FLAC 或 OGG，合成为单个混音文件 |
| `script list --json`、`preset list --json` | 各 0 | 脚本、预设列表均为空 |
| `source list --json` | 0 | 歌声、乐器两组引擎列表均为空 |
| `project status --json` | 0 | PPQ 480、120 BPM、4/4，Lead 轨含 1 个片段、2 个音符 |
| `project export-audio --path <沙箱内的绝对路径.wav> --timeoutSeconds 20 --yes --json` | 0 | applied，等待 0.1 秒，3 秒双声道 WAV，44.1 kHz、16 位、529246 字节。silent 和 degraded 均为 null，解码后全文件绝对峰值为 **0** |

命令组有 app、editor、project、script、preset、sandbox、docs、setting、keybinding、action、source、effect、extension。帮助列出通过标准输入输出提供命令的 MCP 服务，未启动服务或验证客户端握手。

## M8 决策

**可推进**无界面工程读取与结构校验。**暂不接入**无人值守的歌声渲染回传。空白配置可成功写出全静音文件，退出码、字节数和 silent 字段都不足以证明合成成功。按 [TuneLab 手册](https://github.com/LiuYunPlayer/TuneLab/blob/master/docs/user-manual.zh-CN.md)，歌声合成依赖扩展。下一轮需在隔离环境中配置有授权的引擎和匹配声库，为片段指定声源，用已知应发声的样本复测，核对时间位置、非静音区间及人工听感。不能用允许不完整渲染的选项绕过检查。

## 互通方案选型

- 采用（Adopt）[commonnote 开放规范](https://github.com/ExpressiveLabs/commonnote) 与其 MIT 参考实现的字段约定。复用 VWA 的工程时钟及撤销机制，不附带宿主脚本。
- 封装（Wrap）本机 [TuneLab CLI](https://github.com/LiuYunPlayer/TuneLab)，沿用 LibreSVIP 写入工程，按进程隔离，不分发编辑器或声库。
- 采用（Adopt）[REAPER 文本工程字段](https://fileformats.org/audio/music-project/rpp/items/)及 [WDL 引号约定](https://github.com/justinfrankel/WDL/blob/main/WDL/lineparse.h)。仅导出音轨和音频片段，无需引入 [rpp](https://pypi.org/project/rpp/) 的 PLY 解析器或原生绑定。
