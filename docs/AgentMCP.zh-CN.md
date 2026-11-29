# VWA 4.0 本地 MCP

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
| export_mixdown | 使用原生混音请求导出 WAV。请求含 instrumental_path、vocals、output_path 及混音参数。 |
| package_delivery | 从当前工程已保存的成品和交付文案生成发布资料包。 |
| get_diagnostics | 查看版本与近期操作摘要。 |

使用项目路径和交换目录路径时，输出选择新文件名。运行失败时，工具返回结构化错误。已有歌姬和修音工程均可通过桌面程序打开。
