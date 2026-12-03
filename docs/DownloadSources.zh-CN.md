# 下载来源

[English](DownloadSources.en.md)

在 **模型与组件** 选中要安装的项目，再选 **下载来源**。每个组件各自记住选择。**设置与支持 → 下载与存储** 单独控制程序更新的来源，并行下载数由两者共用。

| 组件 | 补全来源 |
| --- | --- |
| FFmpeg、LibreSVIP、kashi-g2p、TiFA | 本机文件清单与正式 Core 一致时，可从魔搭 Core 安装包补齐。完整包校验后可复用，仅替换需要修复的文件。 |
| Karaoke 2、UVR Inst HQ 3 | ONNX 权重已核验可从魔搭下载；需要本机保留配套的 VWA 固定版本配置。两者都缺失时仍用含有该组件的匹配安装包，不混用仓库里的其他配置。 |
| RomajiASR、GAME、RMVPE | 正式 Core 镜像未包含这些文件。只有缺失文件都有已校验来源时才展示单独补全入口，否则使用含该组件的匹配安装包。 |
| BS-RoFormer（CPU/CUDA） | 魔搭权重、GitHub 配置；Python 依赖走 PyPI 镜像，固定 PyTorch wheel 可走上交镜像。 |
| BS-RoFormer ONNX / WebGPU | 固定 GitHub 权重和配置，运行库 wheel 走 PyPI；暂未确认魔搭副本。 |
| 中英歌词识别（Qwen3-ASR DML） | Hugging Face / HF-Mirror 可能最终连接到同一 Hugging Face CDN。魔搭入口须确认 3 个精确 DML 文件；Qwen 官方仓库其他格式不能混用。 |
| 参考人声音色（WORLD）、Pedalboard | 官方 PyPI 和包镜像，不把魔搭当 PyPI 镜像使用。 |

**自动选择**按文件切换到已核验备用源。**官方源直连**只用原始地址。指定魔搭只改变它实际托管的文件；其余文件继续使用各自的来源。Qwen 的离线安装必须使用包含固定版本权重的包，Core 包不带这些权重。

模型与运行库使用同一版本、大小和 SHA‑256。下载可取消、继续，完整校验通过后才会启用文件。下载字节数达到总量后，状态会切换到解包或校验，直到组件可用。下载报错时，从底部或「设置与支持 → 支持与日志」打开本机诊断并复制摘要，注明组件及 CPU / CUDA。摘要会记录失败文件、站点和跳转域名、错误码与已保留的字节数。**中文 / 英文歌词识别**的正常刷新检查文件存在及大小，完整校验可在组件卡片执行。

程序更新仍支持自动、官方、优先加速及 GitProxy、GH‑Proxy、ghfast.top。第三方加速仅用于公开文件，登录、上传及带签名的请求不改道。

BS‑RoFormer 与 Pedalboard 的命令行安装支持 `--download-source`。BS 新增 ID `modelscope`、`github-release`；PyPI 依赖新增 `pypi-ustc`。已有 `mirror` 命令仍可用，图形界面可直接选择实际站点。


网络中断可重试；分段缓存不会因备用线路不支持 Range 而丢弃。暂存文件通过固定大小和 SHA-256 后才会安装。

### Core 内置组件的独立补装

Core 可以预装常用组件；「内置」不代表只能靠安装包修复。发布新 Core 时，从最终 Core ZIP 按该版 `dependencies/manifest.json` 生成组件修复 ZIP，或为组件的全部文件提供准确的独立下载地址。不要把下载全量 Core 当作新发版的唯一修复方式。应用优先直补缺失文件，其次用独立修复 ZIP；已发布的整包仍可为旧版本兜底。

用 `tools/build_core_repair_packs.py --core <Core.zip> --out <目录> --component <ID>` 生成独立包，可重复传入 `--component`。发布前审核再分发条件，上传到魔搭数据集的 `components/core-repair`，按固定提交执行 `--verify-public <提交>` 验证匿名元数据、大小、SHA-256 和首尾 Range 响应。只有验证产出的 `PUBLIC-ROUTES.json` 才可并入 `components/runtime-features.json`。最后用没有 Core ZIP 和缓存的干净目录，走应用「组件管理」逐个补装，核验组件文件及实际功能，再发布 Core。
