# VWA Feedback & Support / 反馈与支持体系

VWA 4.x supports in-app reports in Setup, Core and Full installations. **Feedback V2** solves a proof-of-work (PoW) challenge when you submit a report. Check progress in the app. Keep `feedback-tickets.json` private because it contains tracking credentials.

Under **Admin-first Plan A**, maintainers review reports privately and may promote selected, redacted summaries to GitHub Issues. Attachments and contact details stay private. A report filed directly on GitHub is public.

## 1. 渠道分级（选哪一个最方便？）

| 渠道 | 入口 | 适用场景 | 隐私边界 |
| :--- | :--- | :--- | :--- |
| **Feedback V2** | In-app feedback or the [web form](https://vwa.transilent.dev/feedback) | Bugs, compatibility, performance and suggestions without a GitHub account | Review diagnostic files before attaching them. Use the web form if direct submission is unavailable. |
| **GitHub Issues** | [New issue](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose) | 开发者公开追踪、关联 PR、检索历史问题或 `vwa-mcp` 跨平台问题 | **正文与附件完全公开可见**；提交前请自行检查脱敏 |
| **官方交流 QQ 群** | **490619616** | 实时答疑、交流调音经验与快速确认是否已知问题 | 群消息与群文件对全体群成员可见；重要 Bug 仍请通过在线反馈留档编号 |

> **官网主页**：[vwa.transilent.dev](https://vwa.transilent.dev) · **使用指南**：[UserGuide.zh-CN.md](../docs/UserGuide.zh-CN.md)

---

## 2. 如何导出脱敏诊断包（最快定位方式）

在 VWA 桌面端遇到报错、卡住或闪退时，推荐使用内置一键脱敏导出（不会自动联网上传任何文件）：

1. 打开 **设置 → 关于与更新 → 打开本机诊断与导出**（任务报错时也可直接点击底部状态条的 **「本机诊断」**，或按 `Ctrl+K` 搜索「查看诊断信息」）。
2. 点击 **「导出反馈压缩包（.zip）」**，保存脱敏诊断包；导出完成后可点 **「定位压缩包」** 直接在资源管理器中选中文件。
3. Submit from the feedback dialog or use the web form. Attach the reviewed ZIP only if needed. Exporting a bundle alone keeps it on your device.
4. 如你使用 Codex / Claude Code / Cursor / Antigravity 等本地 AI 工具，也可点 **「复制 AI 排障提示词」** 做本机只读初筛。

### 脱敏诊断包包含什么（`schema: 2`）

| 文件 | 用途 | 脱敏保证 |
| :--- | :--- | :--- |
| `manifest.json` | 机器可读索引（版本、安装方式、系统版本、后端、最近失败操作 ID 与错误码、包含文件清单） | 仅结构化枚举与版本号，零用户路径 |
| `summary.txt` | 本机环境摘要与近期事件时间线 | 自动剥离用户目录与安装根路径 |
| `operations.jsonl` | 结构化操作事件流（按短操作编号索引） | 严格白名单字段，不含歌名、歌词或本地路径 |
| `last-failed-job/status.json` & `failure-trace.txt` | 最新失败任务的步骤状态与脱敏报错堆栈（如 `exports.log` / `midi_*.log` / `pipeline.log`） | 仅保留技术里程碑与 Python Traceback，丢弃原始歌词与路径 |
| `launcher-tail.txt` / `crash-traceback.txt` / `crash-dumps.json` | 启动器尾部与崩溃堆栈 | 自动脱敏本地路径 |
| `config-snapshot.json` / `update-state.json` / `dependency-quick-check.json` | 脱敏配置快照、更新回执与依赖体检 | 不含账号、Cookie、令牌或路径 |

---

## 3. 禁止提交的隐私内容

无论使用哪一渠道，请**不要**上传以下内容：
- `cache/accounts`、B 站 Cookie、浏览器资料、登录令牌或 API Key；
- 未经允许公开的原始歌曲音频、分轨、商业工程、模型权重或声库文件；
- 未脱敏的本地绝对路径（如含 Windows 用户名或私人歌名）。

如某工程解析问题确需复现样本，建议优先制作最小合成测试工程，或在 Issue / 在线反馈中先与维护者确认最小共享范围。

---

## 4. 跨端协议与贡献指南

- 桌面端、网页反馈门户与 GitHub Issues 共享统一的分类、模块与诊断包规范，详见 [docs/feedback-system-spec.md](../docs/feedback-system-spec.md)。
- 代码与文档贡献请基于独立分支向 `main` 提交 PR，参阅 [CONTRIBUTING.md](../CONTRIBUTING.md) / [CONTRIBUTING.zh-CN.md](../CONTRIBUTING.zh-CN.md)。
