# 更新兼容性

[English](UpdateProtocol.en.md) | [简体中文](UpdateProtocol.zh-CN.md) | [验证说明](Verification.zh-CN.md) | [README](../README.zh-CN.md)

本文记录开发源码中的更新与命名兼容规则，不表示新版本或全部所述附件已经发布。

## 规范名称

`VWA.exe` 是规范应用启动器，`VWA-Updater.exe` 是规范的一次性兼容更新工具。新的完整便携包只提供 `VWA.exe`，不包含 `BVWA.exe` 启动器。

更新符合条件且已有旧启动器的安装时，更新器可以保留隐藏的 `BVWA.exe` 快捷入口别名。该别名使用与 `VWA.exe` 相同的启动器文件内容，使已有快捷方式继续打开升级后的应用。它不会加入新的便携包，也不是第二个应用。

VWA 是产品和包名变更，远程仓库及其 Release 地址仍为 `Transilent/Better-Vocaloid-Workflow-Assistant`。已发布客户端读取的更新标识继续由兼容层提供。

## 便携包与元数据

当前 VWA 包由发行目录中的 `portable_downloads.full` 与 `portable_downloads.jpn` 标识，分别对应 `VWA-Windows-x64.zip` 和 `VWA-Windows-x64-JPN.zip`。

分卷包使用各自的元数据：全量包使用 `portable-metadata-full.json`，JPN 包使用 `portable-metadata-jpn.json`。请使用该包附带的合并工具，核对与包型相符的分卷和元数据。

顶层 `release-assets.json` 的 `archive` 与 `parts` 字段保留为 BVWA 根目录旧版兼容全量包的元数据，固定的 `tools/Install-Runtime.ps1` 路径仍读取该兼容入口。请勿使用这些字段识别当前 VWA 全量包或 JPN 包分卷。

## 更新清单与状态

`release-assets.json` 继续用已安装 `dependencies/manifest.json` 的 SHA-256 标识基础运行库。版本号不能单独代表运行库。`updates` 数组按来源运行库提供入口，并记录第一个引导包、运行库与程序增量、大小及 SHA-256。

准备暂存和实际安装前都会按大小与 SHA-256 核对复用文件。已安装版本会阻止旧计划降级或重复安装目标版本；只有匹配的 `upgrade_pending` 标记可作为同版本例外，让已校验的第一个引导包完成流程。

已发布客户端写入的私有状态格式仍可读取。兼容标识继续保留在安装客户端读取的位置，因此界面名称变更不要求清空设置、任务或登录信息。未变化的模型文件继续原地复用。

## 4.3.0+ Split Layout v2、Pure Core 底座与 Protocol v2 签名更新

自 VWA 4.3.0 起，官方发行全面升级为 **Split Layout v2 + Pure Core + Protocol v2 签名差量体系**（正式退役旧版 Velopack 与 `VWA-Windows-x64.zip.001`～`.003` 多卷全量包）：

- **三区分离布局（`layout.json`）**：程序二进制（`app/`）、用户可变数据（`data/`：配置、任务、预设、缓存、工单）与可复用 AI 模型组件（`components-data/`）物理分离；组件路径反遮蔽（anti-shadowing）保证局部组件修复不会遮蔽同级代码或权重。
- **纯净核心底座 + 向导可选模型包**：发行包提供单一 **`VWA-Core-<version>-x64.zip`**（Pure Core，解压约 689 MB，声明式边界由 `packaging/pack-policy.json` 与 `pack-manifest.json` 定义）与统一安装/维护引擎 **`VWA-Setup-<version>-x64.exe`**（内置官方 WebView2 Prism Frost 向导 + 无依赖 WPF 兜底 + WAL 原子事务与崩溃恢复）；用户可在安装第 3 步按需勾选下载 `pack_ai_base` / `pack_ja_lyrics` / `pack_zh_lyrics`。
- **Protocol v2 跨语言 RSA-SHA256 签名与差量热更**：`release-assets.json` 配对 `release-assets.json.sig`（由纯 Python 标准库与 `.NET 4.8` `ManifestVerifier.cs` 双端离线验签，公钥固定于 `packaging/release-signing-keys.json`，验签失败严格以 `signature_invalid` 拒止）；`v4.3.0+` 客户端应用内更新优先拉取基于 `app-manifest.json`（`schema: 2`）生成的文件级差量包 `VWA-Delta-<from>-to-<to>.zip`（或 `VWA-Program-Update.zip`），退出后由独立的 `VWA-Setup.exe --apply-update --transaction <uuid>` WAL 引擎原子提交并支持自动回滚，已下载模型不受影响。
- **`v4.0–v4.2.4` 旧版切口迁移（`cutover` 模式）**：v4.3.0 顶层维持 `channels.json` `schema: 1` 与 `full_package_required: true`，引导 `v4.0–v4.2.4` 旧版用户下载 `VWA-Setup-<version>-x64.exe` 指向原扁平根目录执行无损原地迁移（保留所有工程、设置、预设、工单、账号与模型，未归类文件安全留存于 `data/migrated-unclassified/`）。
- **两阶段魔搭镜像与不可变修订锁定**：`tools/release_orchestrator.py` 先上传二进制附件至 `Transilent/vwa-release-mirror/<tag>/` 锁 40 位 `rev_payload` 并做匿名 SHA-256 / Range 206 核验，再上传元数据与签名锁 `rev_meta` 并将 `channels.json` 指向 `rev_meta`。

## 历史：4.0–4.2.4 扁平包型与同运行库热更

VWA 4.0–4.2.4 曾采用 `VWA-Windows-x64-Core.zip` 与 `VWA-Windows-x64.zip.001`～`.003` 双包型以及同运行库 `VWA-Program-Update.zip`（由 `tools/update_apply.py` 执行安装后 `verify_installed_health()` 健康校验与 `_rollback_files()` 回滚，错误码映射位于 `src/vwa/app/updater_errors.py`）。相关冻结兼容素材保存在 `tests/fixtures/legacy-update-clients/` 中持续回归。

## 历史：3.0.0 二跳全量迁移器与在线引导安装器

当主版本包含基础运行库升级（例如 3.0.0 升级便携版 Python 安全依赖，`dependencies/manifest.json` 摘要变化）时，VWA 3.0.0 采用 **二跳全量迁移 + 在线引导安装器** 双轨方案：

1. **一跳兼容桥接（按冻结客户端协议分流）**：
   - `v2.0.0` / `v2.1.0`（Quick）：读取 `release-assets.json` 的 `program_update`（`VWA-Program-Update.zip`）。
   - `v1.0.0` / `v1.1.0`（Widgets）：读取 `updates` 分流路由，先验证窄三文件引导包 `VWA-App-Update-v3.0.0.zip`（`app.py`、`version.json`、`tools/update_apply.py`），再安装桥接负载 `VWA-Runtime-Upgrade-v3.0.0.zip`。
   - `v0.4.0`：跳过不匹配的 `program_update`，回退至顶层 `update`（`BVWA-App-Update.zip`）。
2. **二跳零依赖本地 Web UI 迁移器（`full_package_migrator_ui.py`）**：
   - 重启后在便携内嵌 Python（无 `tkinter` 依赖）中启动仅绑定 `127.0.0.1`、带随机 CSRF Token 与空闲标签页关闭自动退出看门狗的本地 Web UI。
   - 自动探测原安装变体（Full / JPN），竞速下载官方分卷包并逐卷校验 SHA-256，解压至新目录后自动迁移 `config.json`（改写旧路径并保留新版内部键）、`jobs/`、`user-presets/`、`cache/accounts/`、`publish-packages/`、`dependencies/optional/` 与已下载的 Qwen3-ASR 权重，最后启动新版本（原目录保持只读不变）。
3. **在线引导安装器（`VWA-Online-Installer-3.0.0-x64.exe`）**：
   - 面向新用户及无法通过应用内桥接的极早版本（`v0.3.x` / `v0.4.1`）；零依赖单文件支持 Full / JPN 自选、目标盘临时分片缓存与断点续传，覆盖旧目录时同样执行无损数据迁移。

## 固定三文件第一跳与旧版别名

兼容第一跳固定包含且只包含三个文件：`app.py`、`version.json` 和 `tools/update_apply.py`。`version.json` 将该小包绑定到目标版本，替换后的 `app.py` 在新界面模块安装前启动迁移窗口。第一跳先校验自身，再准备匹配的运行库与程序增量，并在一次重启前完成其余事务。

规范引导包也可以通过可选的 BVWA 名称别名发布；别名文件与规范归档的字节、大小和 SHA-256 完全相同。别名仅供无法读取新文件名的旧客户端使用。旧版顶层固定更新字段继续使用 BVWA 名称：

| 已安装客户端 | 兼容入口 |
| --- | --- |
| 当前 VWA 客户端 | 从 `updates` 按运行库哈希选择路径 |
| 已发布 0.4.1 客户端 | `update`：`BVWA-App-Update.zip`，随后进入迁移窗口 |
| 已发布 0.4.0 客户端 | `program_update`：`BVWA-Program-Update.zip`，随后进入迁移窗口 |
| 0.3.0 / 0.3.1 | 官方发行提供时使用一次性 `VWA-Updater.exe` |

上述 BVWA 文件名是有意保留的旧协议名称，不是新安装或当前 VWA 包的启动器名称。

## 双重锁与安装安全

应用和兼容路径使用双重锁。启动或准备更新时会同时取得 `cache/BVWA.lock` 与 `cache/VWA.lock`；任一锁已被占用时，程序会释放已经取得的锁并停止操作。该互锁防止规范启动器与升级后快捷入口别名同时运行两个实例。

安装还会检查任务、发布浏览器、组件安装和下载的活动锁。文件先暂存并校验再替换，事务期间保留备份，替换失败时恢复原文件。更新器不会强制关闭用户正在运行的任务。

## 兼容更新工具

只从提供该工具的官方发行页下载 `VWA-Updater.exe`。关闭助手及其处理、上传窗口后，将工具放在已安装的 `VWA.exe` 旁运行，或按提示选择原应用目录。升级后的安装也可通过保留的 `BVWA.exe` 别名找到。

选择 GitHub 直连、GitProxy 加速或自动切换，检查版本并下载。文件全部校验后，点击“安装并启动助手”。工具不发布内容，也不进行定时后台检查。错误记录位于 `cache/updates/compatibility.log`，安装结果位于 `cache/updates/last-result.json`。

## 维护约束

1. 保持 `tests/fixtures/legacy-update-clients/` 中冻结的 `v4.0.0–v4.2.4` 切口兼容素材不变，并通过 `tests/test_protocol_v2_and_signing.py` 与 `tests/test_updater_velopack_and_hotfix.py` 持续验证。Protocol v2 采用 RSA-SHA256 签名的 `release-assets.json` + `release-assets.json.sig`（公钥位于 `packaging/release-signing-keys.json`）、`app-manifest.json`（`schema: 2`）、文件级差量包 `VWA-Delta-*.zip` 与 `VWA-Setup.exe --apply-update --transaction <uuid>` 原子事务引擎。
2. `channels.json` 严格维持 `schema: 1` 与原镜像白名单字段（`id`、`base_url`、`priority`、`region`）；v4.3.x 的 `release-assets.json` 顶层维持 `full_package_required: true`，引导 `v4.0–v4.2.4` 旧客户端下载新版 `VWA-Setup-<ver>-x64.exe`，同时 v2 客户端验签后读取 `"v2"` 对象。
3. 严禁将 RSA 私钥提交入仓；任何签名校验失败均须以 `signature_invalid` 严格拒止，严禁静默回退未签名 v1 清单。
