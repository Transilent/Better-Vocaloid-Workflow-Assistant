# VWA 魔搭全组件镜像与 GitHub Actions 评估

## 镜像范围和使用顺序

运行时按固定文件大小及 SHA-256 绑定镜像；不允许把另一模型版本或不同格式当成替代。组件原渠道保留。只有匿名下载验收通过才挂入口；小配置整文件验哈希，大文件比对远端元数据并测首尾 HTTP Range，实际安装仍全量校验。内置组件走「单文件修复 → 独立组件 ZIP → 仅老版保留 Core 兜底」，不发布依赖全量 Core 的新修复路线。

| 组件 | 进展与下一步 |
|---|---|
| Qwen3-ASR DML | 三个固定文件已自建；保留 HF 备用。 |
| Karaoke 2、UVR Inst HQ 3 | 魔搭现有的精确权重及自建配置已接入；两者干净安装通过。权重未重新声明许可或重复发布。 |
| kashi-g2p | 独立修复包已发布并通过公开校验，保留 LICENSE、词典署名和再分发条件。 |
| LibreSVIP | 独立修复包已发布并通过公开校验，保留运行环境中的第三方许可证文件。 |
| WORLD/PyWORLD | 固定 Windows/Python wheel 已发布并通过公开校验，保留 PyWORLD 与 WORLD 许可证。 |
| BS-RoFormer ONNX/WebGPU | 固定 WebGPU wheel 已发布并通过公开校验；两份 ONNX 权重和配置保留固定 GitHub 源，模型再分发条件另核。 |
| BS-RoFormer CPU/CUDA | 已有公开精确权重、固定 GitHub 配置、PyPI 与 PyTorch 上游；不把未知许可权重或 CUDA 二进制成套搬入公共仓库。 |
| TiFA、GAME | 权重为 CC BY-NC-SA 4.0。需针对实际衍生 ONNX 审核非商业、署名和相同方式分享条件，不能按项目代码许可证处理。 |
| RomajiASR、RMVPE | 缺少 VWA 所用精确导出权重的再分发依据，不能因上游代码可用而推定权重可再托管。 |
| FFmpeg | 精确 Jellyfin Windows 构建启用了 GPL/v3；需准备对应源码、构建配置与公告后才作为独立镜像发布。 |
| Pedalboard | 保留固定 PyPI 安装与校验入口；整理 GPL 对应源码及第三方公告后再镜像。 |

Windows 上传使用 `tools/modelscope_direct_cli.py` 的独立进程，忽略系统和环境 HTTP 代理，不允许同步删除，默认对实际连接 IP 逐一做物理路由检查。若维护者使用已确认命中 DIRECT 的 Clash TUN 模式，CLI 仍禁用 HTTP 代理继承，并逐个请求检查实际主机命中内核前置 DIRECT 域名规则，不能以「网页访问成功」替代核验。

魔搭已验收的首批新增资产固定提交：`761128adc171b92df632ba92e9d32e06e1bbe5ef`；含四份安装资产和两份许可说明，本轮没有启用自动上传。

## GitHub Actions：建议先手动试点，不立即自动发布

已有的本地试点用真实 GitHub v3.0.0 小更新包验证了取件、SHA 错误拦截和魔搭匿名下载；约 1.99 GB 分片只验证了 GitHub Range，官方 CLI 上传是模拟调用，未证明 GitHub 托管 runner 能直接写魔搭对象存储。笔记本 CLI 登录不等于 Actions 有可用凭据。

1. 先在可信的默认分支做 `workflow_dispatch`，默认只读，受保护环境中手动批准写试点目录。分两轮：已知 52 KB 小包，再测 500 MB 以上与一个约 1.99 GB 的真实发行分片。观察 GitHub 下载、魔搭 API、最终存储域与重试；若任一站必须走代理，换经实测能原生直连两端的专用 runner，不沿用用户笔记本，也不接收 PR 工作负载。
2. GitHub 只读权限；魔搭另建低权限写凭据，能按仓库限权就只授目标 dataset，否则使用隔离账号/测试库。仅上传步骤注入凭据，不传命令行，不缓存凭据、签名 URL 或其目录。校验 GitHub 发布资产 ID、大小和 digest 与发布清单，不执行标签里的脚本。
3. 每个目标版本目录不可变：同哈希跳过、不同冲突停、不用 `--sync`。临时错误有限重试，不把鉴权错误当成网络抖动。同一目标库串行，排队任务不可互相覆盖；托管 runner 换机不能假定续传状态自动保留。输出固定 GitHub/魔搭提交、大小、SHA 与匿名读回结果，全部通过才标记成功。试点不修改发行清单或客户端默认源。
4. 试点通过后优先接在现有发布 job 后作为下游 job。使用 `GITHUB_TOKEN` 创建 Release 时，单独依赖 `release: published` 可能不触发；也可显式 dispatch。失败不影响 GitHub 原发行，重跑应只传缺失资产。

参考：[GitHub 工作流触发规则](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)、[Release 资产 API](https://docs.github.com/en/rest/releases/assets)、[并发控制](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)、[ModelScope 官方 CLI](https://github.com/modelscope/modelscope_hub)、[TiFA 权重说明](https://github.com/openvpi/TIFA/releases/tag/v1.0.0)、[GAME 权重说明](https://github.com/openvpi/GAME/issues/6)。
