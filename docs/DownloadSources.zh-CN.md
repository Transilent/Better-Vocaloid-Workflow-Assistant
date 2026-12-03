# 下载来源

[English](DownloadSources.en.md)

在 **模型与组件** 选中要安装的项目，再选 **下载来源**。每个组件各自记住选择。**设置与支持 → 下载与存储** 单独控制程序更新的来源，并行下载数由两者共用。

| 组件 | 补全来源 |
| --- | --- |
| FFmpeg、LibreSVIP、kashi-g2p、TiFA | 兼容版本的 LibreSVIP 和 kashi-g2p 优先从魔搭下载独立修复包；FFmpeg、TiFA 暂保留正式 Core 兜底。 |
| Karaoke 2、UVR Inst HQ 3 | 权重及两份固定版本的 VWA 配置都有已验证的魔搭来源，干净安装缺少两者时也可补齐。 |
| RomajiASR、GAME、RMVPE | 正式 Core 镜像未包含这些文件。只有缺失文件都有已校验来源时才展示单独补全入口，否则使用含该组件的匹配安装包。 |
| BS-RoFormer（CPU/CUDA） | 魔搭权重、GitHub 配置；Python 依赖走 PyPI 镜像，固定 PyTorch wheel 可走上交镜像。 |
| BS-RoFormer ONNX / WebGPU | 固定 GitHub 权重和配置继续使用原渠道；WebGPU wheel 有已验证的魔搭镜像和 PyPI 备用。 |
| 中英文识别（Qwen3-ASR DML） | 魔搭自建镜像提供同版本的三个 DML 文件；Hugging Face 和 HF-Mirror 保留为备用。魔搭上的其他 Qwen3-ASR 格式不是可替换的权重。 |
| 参考人声音色（WORLD）和 Pedalboard | WORLD 固定 wheel 提供魔搭和 PyPI 两种来源；Pedalboard 继续用固定 PyPI 渠道。 |

**自动选择**按文件切换到已核验备用源。**官方源直连**只用原始地址。指定魔搭只改变它实际托管的文件；其余文件继续使用各自的来源。Qwen 的离线安装必须使用包含固定版本权重的包，Core 包不带这些权重。

模型与运行库使用同一版本、大小和 SHA‑256。下载可取消、继续，完整校验通过后才会启用文件。下载字节数达到总量后，状态会切换到解包或校验，直到组件可用。下载报错时，从底部或「设置与支持 → 支持与日志」打开本机诊断并复制摘要，注明组件及 CPU / CUDA。摘要会记录失败文件、站点和跳转域名、错误码与已保留的字节数。**中文 / 英文歌词识别**的正常刷新检查文件存在及大小，完整校验可在组件卡片执行。

程序更新仍支持自动、官方、优先加速及 GitProxy、GH‑Proxy、ghfast.top。第三方加速仅用于公开文件，登录、上传及带签名的请求不改道。

BS‑RoFormer 与 Pedalboard 的命令行安装支持 `--download-source`。BS 新增 ID `modelscope`、`github-release`；PyPI 依赖新增 `pypi-ustc`。已有 `mirror` 命令仍可用，图形界面可直接选择实际站点。


网络中断可重试；分段缓存不会因备用线路不支持 Range 而丢弃。暂存文件通过固定大小和 SHA-256 后才会安装。

### Core 内置组件的独立补装

Core 可以预装常用组件；「内置」不代表只能靠安装包修复。发布新 Core 时，从最终 Core ZIP 按该版 `dependencies/manifest.json` 生成组件修复 ZIP，或为组件的全部文件提供准确的独立下载地址。不要把下载全量 Core 当作新发版的唯一修复方式。应用优先直补缺失文件，其次用独立修复 ZIP；已发布的整包仍可为旧版本兜底。

用 `tools/build_core_repair_packs.py --core <Core.zip> --out <目录> --component <ID>` 生成独立包，可重复传入 `--component`。发布前审核再分发条件，上传到魔搭数据集的 `components/core-repair`，按固定提交执行 `--verify-public <提交>` 验证匿名元数据、大小、SHA-256 和首尾 Range 响应。只有验证产出的 `PUBLIC-ROUTES.json` 才可并入 `components/runtime-features.json`。最后用没有 Core ZIP 和缓存的干净目录，走应用「组件管理」逐个补装，核验组件文件及实际功能，再发布 Core。

### 维护魔搭镜像

使用魔搭官方 [`ms-hub`](https://github.com/modelscope/modelscope_hub) 管理 `Transilent/vwa-release-mirror`，不用网页上传。维护端单独安装 `modelscope-hub==0.7.2`，不加入 VWA 运行时。需要写入时，在自己的终端执行 `ms-hub --endpoint https://www.modelscope.cn login`，在隐藏输入提示中输入具有所需仓库写权限的令牌，再用同一端点的 `whoami` 核对账号。令牌不要进入聊天、命令参数、日志或仓库。公开验收无需登录。

上传前准备只包含获准公开文件的暂存目录，核对每项的目标路径、体积、SHA-256、许可和当前远端路径是否已存在；已存在同哈希的文件跳过，已有不同内容则换新路径。用 `ms-hub --endpoint https://www.modelscope.cn upload Transilent/vwa-release-mirror <staged-dir> <remote-dir> --repo-type dataset --revision master --use-cache --commit-message "<message>"`，只允许增量上传，不用 `--sync`。成功后从固定提交匿名验证大文件 Range 响应以及小配置的完整 SHA-256，再更新运行时清单。
