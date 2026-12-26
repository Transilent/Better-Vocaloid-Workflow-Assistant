# VWA 统一反馈与诊断体系规范（App · Web · GitHub 三端长效协议）

## Feedback V2 on VWA 4.x

Setup, Core and Full installations use the same [desktop client](../src/vwa/app/feedback_client.py). On explicit submission the client requests a challenge, solves a proof of work (PoW) and uploads the report with any chosen attachment. The browser form remains available if direct submission is disabled or rate limited. URL prefill uses `schema=1` and exported diagnostic manifests use `schema=2`.

The app stores up to 50 tickets in `feedback-tickets.json` under the data root. It posts ticket IDs and status tokens to `/api/vwa/feedback/status` in batches of up to 20. Keep this file and tracking links private. The token belongs in the tracking URL fragment. Open states are `open`, `in_progress` and `need_info`. Final states are `resolved` and `wontfix`.

**Admin-first Plan A** sends desktop and web reports to private triage. Maintainers decide which redacted summaries to promote to public GitHub Issues. Contact details, tracking credentials and attachments remain private. See [client tests](../tests/test_feedback_v2_client.py).

---

## 1. 架构总览与三层隐私边界

```mermaid
flowchart LR
    App["VWA 桌面端 (Qt 6 / Python)<br/>设置 / 诊断弹窗 / 报错浮岛 / Ctrl+K"]
    Bundle["本地脱敏诊断包 .zip<br/>(manifest.json v2 + summary + trace)"]
    Web["vwa.transilent.dev/feedback<br/>(Turnstile + 频控 + 自动预填)"]
    Admin["transilent.dev/admin<br/>(SQLite 留档 + 附件私密预览/下载 + 聚合分诊)"]
    GH["GitHub Issues<br/>(公开追踪 + 标签自动路由)"]
    QQ["QQ 群 490619616<br/>(轻量答疑)"]

    App -- "系统浏览器 GET (schema=1, 零 PII)" --> Web
    App -- "本地保存 + 一键定位文件" --> Bundle
    Bundle -. "用户手动拖拽上传 (<= 5 MB)" .-> Web
    Web -- "正文 + 附件 + 联系方式" --> Admin
    App -- "Feedback V2 + PoW" --> Admin
    Admin -- "Selected redacted summaries" --> GH
    GH -. "免账号/私密日志分流 (source=github)" .-> Web
    App -. "实时交流" .-> QQ
```

### 铁律（三端共同遵守）
1. Direct submission requires user action. Exporting diagnostics alone never triggers upload.
2. **URL Query 零隐私**：`title` 等参数必须由结构化枚举（`kind/phase/code/exit_code`）生成并过脱敏清洗，**严禁**出现 Windows 用户名、本地绝对路径、歌名、歌词、邮箱或令牌（防止泄漏到浏览器历史与服务器访问日志）。
3. Admins review reports before any selective publication. Direct GitHub submissions are public.

---

## 2. 统一分类与模块枚举（三端严格对齐）

### 2.1 问题类别 `category`

| 枚举值 | 中文含义 | GitHub Issue 标题前缀 | GitHub 自动标签建议 |
| :--- | :--- | :--- | :--- |
| `bug`（默认） | 程序报错 / 崩溃 / 功能异常 | `[Bug]: ` | `bug` |
| `compat` | 宿主工程 / 格式读写 / 音高参数兼容 | `[Compat]: ` | `bug`, `compatibility` |
| `perf` | 卡顿 / 显存内存 / GPU 算力异常 | `[Perf]: ` | `bug`, `performance` |
| `feature` | 功能建议 / 交互改进 | `[Feature]: ` | `enhancement` |
| `help` | 使用求助 / 环境与配置疑问 | `[Question]: ` | `question` |

### 2.2 功能模块 `area`

| 枚举值 | 对应 VWA 4.2+ 工作区 / 模块 | 建议 GitHub 标签（可选） |
| :--- | :--- | :--- |
| `startup_update` | 启动、安装、在线更新、组件管理或数据迁移 | `area:startup-update` |
| `preparation` | 分离与扒谱 / 已有工程注入原唱 | `area:preparation` |
| `tuning` | 校对与快速调教 / 风格卡 / 成品质检 | `area:tuning` |
| `chorus` | 真人人声修音 | `area:chorus` |
| `mixdown` | 混音与试听 | `area:mixdown` |
| `delivery` | 导出视频 / 字幕 / JIZURA | `area:delivery` |
| `convert` | 格式互转 | `area:convert` |
| `history` | 历史工程与存储清理 | `area:history` |
| `mcp` | `vwa-mcp` / AI Agent 集成 | `area:mcp` |
| `ui_settings` | 界面、设置、多语言或其他 | `area:ui` |

---

## 3. URL 自动预填协议（`schema=1`）

入口 URL：`https://vwa.transilent.dev/feedback`（302 至规范路径时必须完整保留全部 Query 参数）。

| 参数名 | 必填 | 最大长度 | 允许取值 / 规范 | 说明与网页处理建议 |
| :--- | :--- | :--- | :--- | :--- |
| `schema` | 否 | 8 | `1` | 协议版本号；网页未知更高版本时按已知字段兼容忽略多余参数 |
| `source` | 否 | 24 | `app_settings` \| `app_diagnostics` \| `app_error_bar` \| `app_command` \| `github` \| `web` | 来源埋点，**存入 SQLite 供 `/admin` 统计入口转化**，不在前台暴露给用户编辑 |
| `category` | 否 | 16 | `bug` \| `compat` \| `perf` \| `feature` \| `help` | 预选表单类型；非法值回退 `bug` |
| `area` | 否 | 24 | 见 §2.2 10 个枚举 | 预选「发生模块」下拉框 |
| `version`（兼容 `v`） | 否 | 32 | `v4.2.1` | 预填版本号；未传时自动拉取 `/api/vwa/release` 填最新稳定版 |
| `install` | 否 | 24 | `velopack` \| `portable` \| `flat` \| `source` \| `mcp` | 安装形态（`LAYOUT.mode`）；预选「安装来源」或随环境字段入库 |
| `os` | 否 | 32 | 如 `Win11-26200` / `Win10-19045` | 紧凑系统版本（零 PII）；可展示为只读/可改环境徽章并入库 |
| `backend` | 否 | 16 | `cuda` \| `directml` \| `webgpu` \| `cpu` \| `mcp` | 兼容现有模糊匹配规则 |
| `host` | 否 | 64 | `Synthesizer V` / `Synthesizer V 2` / `ACE Studio` / `OpenUtau` / `TuneLab` / `VOCALOID` 等 | 预填涉及宿主 |
| `lang` | 否 | 8 | `zh-CN` \| `en` \| `ja` | 桌面端界面语言提示；网页可按此切换多语言或记录到工单 |
| `op` | 否 | 24 | 12 位短操作编号（如 `3edcf82a9ae6`） | 与 `.zip` 内 `operations.jsonl` 一一对应，存入 SQLite 并在 `/admin` 展示 |
| `code` | 否 | 32 | 机器错误码（如 `child_exit`, `device`, `memory`, `invalid_input`, `asr_timeout`） | 存入 SQLite 供 `/admin` 按 `(version, area, code)` 聚类去重 |
| `title` | 否 | 140 | 结构化脱敏短摘要（如 `[preparation/exports] child_exit (exit_code=1)`） | 预填问题标题 |

**完整 URL 示例**：
```text
https://vwa.transilent.dev/feedback?schema=1&source=app_diagnostics&category=bug&area=preparation&version=v4.2.1&install=velopack&os=Win11-26200&backend=cuda&host=Synthesizer+V+2&lang=zh-CN&op=3edcf82a9ae6&code=child_exit&title=%5Bpreparation%2Fexports%5D+child_exit+%28exit_code%3D1%29
```

---

## 4. 脱敏诊断包规范（`vwa-diagnostics-*.zip`，`schema=2`）

VWA 桌面端通过 [operation_diagnostics.py](../src/vwa/app/operation_diagnostics.py) 导出单文件 `.zip`（一般 30–300 KB，远小于 5 MB 上限），内部包含：

- **`manifest.json`（新增，核心索引）**：
  ```json
  {
    "schema": 2,
    "generated_at_utc": "2026-12-26T09:30:00Z",
    "app_version": "4.2.1",
    "install_mode": "velopack",
    "os": "Win11-26200",
    "backend": "cuda",
    "host": "Synthesizer V 2",
    "ui_language": "zh-CN",
    "latest_failure": {
      "id": "3edcf82a9ae6",
      "kind": "preparation",
      "area": "preparation",
      "phase": "exports",
      "code": "child_exit",
      "exit_code": 1
    },
    "has_failed_job_trace": true,
    "files": [
      "manifest.json",
      "summary.txt",
      "operations.jsonl",
      "launcher-tail.txt",
      "update-state.json",
      "dependency-quick-check.json",
      "config-snapshot.json",
      "crash-dumps.json",
      "last-failed-job/status.json",
      "last-failed-job/failure-trace.txt"
    ]
  }
  ```
- **`summary.txt`**：人类可读的环境摘要 + 近期操作时间线。
- **`last-failed-job/status.json` & `last-failed-job/failure-trace.txt`**：最新失败任务的阶段状态与脱敏 Traceback（`exports.log` / `midi_*.log` / `pipeline.log`）。
- **`operations.jsonl` / `launcher-tail.txt` / `config-snapshot.json` / `update-state.json` / `dependency-quick-check.json` / `crash-dumps.json`**。

---

## 5. 网页开发 Session 改造清单（可直接交接执行）

### 5.1 后端 API（`POST /api/vwa/feedback` + SQLite）
1. **放开 `.zip` 附件上传（关键）**：
   - 白名单扩展为：`.zip` / `.log` / `.txt` / `.json` / `.png` / `.jpg` / `.jpeg` / `.webp`，单文件上限保持 **5 MB**（或放宽至 10 MB）。
   - **安全校验（必须）**：对 `.zip` 校验魔数 `PK\x03\x04`、只允许**内存只读**解析目录，**禁止落盘解压**；限制条目数 `<= 32`、总解压体积 `<= 16 MB`、拒绝含 `..` 或绝对路径的恶意条目（防 Zip Bomb / Zip Slip）。
2. **解析并结构化入库**：
   - SQLite 反馈表补充可选列（均可空、向后兼容）：`schema_version`, `source`, `area`, `install_mode`, `os_tag`, `ui_lang`, `op_id`, `error_code`, `zip_manifest_json`。
   - 若用户上传了合法 VWA `.zip` 且表单未传 `version/backend/area/op/code`，后端可从 `.zip` 内 `manifest.json` 自动回填缺失的结构化字段！
3. **Optional GitHub Issue promotion**：
   - 支持 5 类 `category`（新增 `help` → `[Question]: ` + `question` 标签；`compat` / `perf` 保持或补充对应标签）。
   - 同步到 GitHub Issue 的正文采用统一 Markdown 环境卡片（版本 / 安装来源 / 系统 / 后端 / 模块 / 宿主 / 错误码 / 短操作 ID），并在末尾附一句：`（含私密诊断附件，站内工单 #<id>）`——**绝不把附件内容或联系方式写入 GitHub**。

### 5.2 前端 `VwaFeedbackPage`
1. 支持解析 §3 全部新 Query 参数：`schema`, `source`, `area`, `install`, `os`, `lang`, `op`, `code`，并支持 `category=help`。
2. 表单新增「涉及模块（`area`）」下拉框（可选，按 §2.2 展示），环境芯片栏紧凑展示预填的 `version · install · os · backend · host`（可折叠或行内微调，不增加普通用户填表负担）。
3. 附件上传区文案明确提示：**「支持直接拖入 VWA 导出的脱敏诊断包（`.zip`）或日志/截图（≤ 5 MB），附件仅作者私密可见，不会公开到 GitHub」**，前端 `accept` 属性补上 `.zip`。
4. 若检测到 `?op=...` 或 `?code=...`，在表单上方展示一条轻量提示条（例如「已自动带入来自 VWA 的报错上下文：`preparation/exports · child_exit`」），让用户直观感知已预填且未夹带隐私。

### 5.3 后台 `/admin` 分诊提效（高回报）
1. **`.zip` 诊断包免下载在线预览**：
   - 在工单详情页对 `.zip` 附件提供只读内存预览 Tab：**`摘要 (manifest + summary.txt)` | `报错堆栈 (failure-trace.txt)` | `启动器日志 (launcher-tail.txt)` | `原始文件列表 & 下载 .zip`**。
   - 若 `has_failed_job_trace === true`，默认把 `last-failed-job/failure-trace.txt` 高亮置顶，一眼定位崩溃堆栈。
2. **按版本 / 模块 / 错误码聚类筛选**：
   - 列表页支持按 `version`、`category`、`area`、`code`、`source` 筛选，方便版本发版后第一时间发现高频回归（如 `v4.2.0 + preparation + child_exit`）。

---

## 6. 桌面端与 GitHub 仓库已落盘清单

- 桌面端契约与构造器：[src/vwa/app/support_info.py](../src/vwa/app/support_info.py)
- 诊断包 `manifest.json`（`schema=2`）：[src/vwa/app/operation_diagnostics.py](../src/vwa/app/operation_diagnostics.py)
- 桌面端入口与导出后一键定位 `.zip`：[src/vwa/ui/quick_support.py](../src/vwa/ui/quick_support.py)、[DiagnosticsDialog.qml](../src/quick_ui/DiagnosticsDialog.qml)、[SettingsPage.qml](../src/quick_ui/SettingsPage.qml)、[Main.qml](../src/quick_ui/Main.qml)
- GitHub Issue 表单与支持指南：[.github/ISSUE_TEMPLATE/config.yml](../.github/ISSUE_TEMPLATE/config.yml)、[.github/ISSUE_TEMPLATE/01-bug-report.yml](../.github/ISSUE_TEMPLATE/01-bug-report.yml)、[.github/ISSUE_TEMPLATE/02-feature-request.yml](../.github/ISSUE_TEMPLATE/02-feature-request.yml)、[.github/ISSUE_TEMPLATE/03-help.yml](../.github/ISSUE_TEMPLATE/03-help.yml)、[.github/SUPPORT.md](../.github/SUPPORT.md)
- 自动化校验：[tests/test_feedback_channel.py](../tests/test_feedback_channel.py)、[tests/test_operation_diagnostics.py](../tests/test_operation_diagnostics.py)
