(function () {
  "use strict";

  var boot = window.__VWA_SETUP_BOOT__ || {};
  var sessionToken = boot.session || "";
  var rpcSeq = 1;
  var pendingRpc = {};

  var STRINGS = {
    "zh-CN": {
      app_title: "VWA 安装向导",
      app_subtitle: "Split Layout v2 · 原生事务引擎",
      step1_short: "组件",
      step2_short: "目录",
      step3_short: "安装",
      step1_title: "选择需要安装的组件层",
      step1_desc: "Pure Core 即可启动完整工作台；推荐勾选基础 AI 引擎与日语识别，中文大型模型可随时按需补装。",
      step2_title: "目标目录与运行模式",
      step2_desc: "程序与模型分层存放（app / components-data / data / jobs），升级零重下模型。",
      step3_title: "正在执行事务安装…",
      step3_ready: "正在准备下载路线、WAL 事务与校验环境。",
      step3_done: "安装完成！VWA 已准备就绪。",
      step3_error: "安装遇到问题",
      est_download: "预计下载",
      est_disk: "预计空间",
      route_default_hint: "默认路线",
      mode_label: "安装模式",
      mode_user: "标准安装 (User)",
      mode_portable: "便携模式 (Portable)",
      mode_user_hint: "注册系统卸载项与快捷方式；数据、工程与模型独立分层存放。",
      mode_portable_hint: "完全便携免写注册表与快捷方式，可随目录任意移动盘符。",
      dir_label: "安装目录",
      onedrive_warn: "OneDrive 同步目录",
      btn_browse: "浏览…",
      opt_startmenu: "开始菜单快捷方式",
      opt_desktop: "桌面快捷方式",
      opt_launch: "完成后启动 VWA",
      net_drawer_title: "网络、镜像与代理设置",
      route_label: "下载路线",
      route_ms: "魔搭 ModelScope（国内优先）",
      route_auto: "自动竞速",
      route_direct: "GitHub 官方直连",
      route_mirror: "通用加速镜像",
      proxy_label: "代理模式",
      proxy_system: "跟随系统代理",
      proxy_direct: "不使用代理",
      proxy_custom: "自定义代理",
      log_drawer_title: "实时事务日志",
      footer_note: "MIT 开源 · WAL 事务保护",
      btn_back: "上一步",
      btn_next: "下一步",
      btn_install: "开始安装",
      btn_pause: "暂停",
      btn_resume: "继续",
      btn_cancel: "取消",
      btn_retry: "重试（断点续传）",
      btn_locks: "检查占用进程",
      btn_copy_log: "复制日志",
      btn_open_log: "打开日志文件",
      btn_launch: "立即启动 VWA",
      pack_core_name: "核心程序与引擎",
      pack_core_badge: "必选锁定",
      pack_core_desc: "Python 3.12 + Qt6 + 混音台 + 工程互转 + 调音台，开箱即用。",
      pack_ai_base_name: "基础分离与扒谱引擎",
      pack_ai_base_badge: "推荐默认",
      pack_ai_base_desc: "Duality+KARA2 三轨分离 + GAME 扒谱 + RMVPE 音高 + TiFA 对齐。",
      pack_ja_lyrics_name: "日语歌词识别与读音",
      pack_ja_lyrics_badge: "推荐默认",
      pack_ja_lyrics_desc: "RomajiASR 日语听词 + kashi-g2p 汉字转假名与罗马音。",
      pack_zh_lyrics_name: "中文 / 粤语 / 英文识别",
      pack_zh_lyrics_badge: "按需可选",
      pack_zh_lyrics_desc: "Qwen3-ASR 1.7B 权重与推理库（约 4.4 GiB），最后流式续传。",
      upgrade_flat: "检测到旧版 v{0} · 将自动原地升级并迁移模型",
      upgrade_split: "检测到 Split v{0} · 保留全部模型与数据无损升级",
      err_container: "所选文件夹非空且不是有效的 VWA 目录，请选择空目录或真实旧版根目录。",
      err_protected: "不建议安装到系统受保护目录，请选择用户目录或数据盘。",
      free_fmt: "可用 {0}",
      state_queued: "等待中",
      state_active: "处理中",
      state_done: "已完成",
      state_error: "失败"
    },
    "en": {
      app_title: "VWA Setup Wizard",
      app_subtitle: "Split Layout v2 · Native Transaction Engine",
      step1_short: "Packs",
      step2_short: "Target",
      step3_short: "Install",
      step1_title: "Choose Component Layers",
      step1_desc: "Pure Core launches the full studio; AI Base & Japanese ASR are selected by default, while large Qwen3-ASR is optional.",
      step2_title: "Destination & Mode",
      step2_desc: "Immutable app/ is separated from persistent components-data/, data/, and jobs/ for zero-redownload upgrades.",
      step3_title: "Installing VWA…",
      step3_ready: "Preparing mirrors, WAL transaction journal, and integrity verification.",
      step3_done: "Installation complete! VWA is ready.",
      step3_error: "Installation paused with an error",
      est_download: "Download",
      est_disk: "Disk Space",
      route_default_hint: "Mirror Route",
      mode_label: "Install Mode",
      mode_user: "Standard (User)",
      mode_portable: "Portable",
      mode_user_hint: "Registers Windows Uninstall entry & shortcuts; keeps data and models isolated.",
      mode_portable_hint: "Zero registry or shortcut writes; move the entire folder across drives freely.",
      dir_label: "Install Folder",
      onedrive_warn: "OneDrive Synced Folder",
      btn_browse: "Browse…",
      opt_startmenu: "Start Menu shortcut",
      opt_desktop: "Desktop shortcut",
      opt_launch: "Launch VWA when finished",
      net_drawer_title: "Network, Mirror & Proxy",
      route_label: "Download Route",
      route_ms: "ModelScope (Recommended CN)",
      route_auto: "Auto Race",
      route_direct: "GitHub Direct",
      route_mirror: "Mirror Priority",
      proxy_label: "Proxy Mode",
      proxy_system: "System Proxy",
      proxy_direct: "No Proxy (Direct)",
      proxy_custom: "Custom Proxy",
      log_drawer_title: "Live Transaction Log",
      footer_note: "MIT Open Source · WAL Crash-Safe",
      btn_back: "Back",
      btn_next: "Next",
      btn_install: "Install Now",
      btn_pause: "Pause",
      btn_resume: "Resume",
      btn_cancel: "Cancel",
      btn_retry: "Retry (Resume)",
      btn_locks: "Inspect Locks",
      btn_copy_log: "Copy Log",
      btn_open_log: "Open Log File",
      btn_launch: "Launch VWA",
      pack_core_name: "Core Application & Runtime",
      pack_core_badge: "Required",
      pack_core_desc: "Python 3.12 + Qt6 + Mixdown + Format Converter + Tuning Studio.",
      pack_ai_base_name: "AI Base Separation & Pitch",
      pack_ai_base_badge: "Recommended",
      pack_ai_base_desc: "Duality+KARA2 3-stem + GAME transcription + RMVPE + TiFA alignment.",
      pack_ja_lyrics_name: "Japanese Lyrics & Kanji G2P",
      pack_ja_lyrics_badge: "Recommended",
      pack_ja_lyrics_desc: "RomajiASR Japanese recognition + kashi-g2p kana/romaji conversion.",
      pack_zh_lyrics_name: "Chinese / Cantonese / English",
      pack_zh_lyrics_badge: "Optional",
      pack_zh_lyrics_desc: "Qwen3-ASR 1.7B weights & runtime (~4.4 GiB), streamed last.",
      upgrade_flat: "Existing v{0} detected · Auto flat-to-split upgrade",
      upgrade_split: "Split v{0} detected · Zero-redownload upgrade",
      err_container: "Target folder is non-empty and not a recognized VWA root. Pick an empty folder or an existing VWA root.",
      err_protected: "System-protected directory is not recommended. Choose a user or data folder.",
      free_fmt: "{0} free",
      state_queued: "Queued",
      state_active: "Active",
      state_done: "Done",
      state_error: "Failed"
    },
    "ja": {
      app_title: "VWA セットアップ",
      app_subtitle: "Split Layout v2 · ネイティブトランザクション",
      step1_short: "構成",
      step2_short: "保存先",
      step3_short: "導入",
      step1_title: "インストールするコンポーネントを選択",
      step1_desc: "Pure Core で基本機能が動作します。AI 基盤と日本語認識を推奨、中国語モデルは後から追加可能です。",
      step2_title: "インストール先とモード",
      step2_desc: "アプリ本体と AI モデル・データを分離保存し、更新時の再ダウンロードを省きます。",
      step3_title: "インストールを実行中…",
      step3_ready: "ミラー回線・WAL トランザクション・検証環境を準備しています。",
      step3_done: "インストール完了！VWA の準備が整いました。",
      step3_error: "エラーが発生しました",
      est_download: "ダウンロード",
      est_disk: "必要容量",
      route_default_hint: "既定ルート",
      mode_label: "動作モード",
      mode_user: "標準 (User)",
      mode_portable: "ポータブル",
      mode_user_hint: "アンインストール情報とショートカットを登録します。",
      mode_portable_hint: "レジストリやショートカットを作成せず、フォルダごと移動できます。",
      dir_label: "インストール先",
      onedrive_warn: "OneDrive 同期フォルダ",
      btn_browse: "参照…",
      opt_startmenu: "スタートメニューに追加",
      opt_desktop: "デスクトップに追加",
      opt_launch: "完了後に VWA を起動",
      net_drawer_title: "ネットワーク・ミラー・プロキシ設定",
      route_label: "ダウンロード回線",
      route_ms: "ModelScope（高速ミラー）",
      route_auto: "自動選択",
      route_direct: "GitHub 直結",
      route_mirror: "ミラー優先",
      proxy_label: "プロキシ",
      proxy_system: "システムプロキシ",
      proxy_direct: "プロキシなし",
      proxy_custom: "カスタム",
      log_drawer_title: "リアルタイムログ",
      footer_note: "MIT オープンソース · WAL 保護",
      btn_back: "戻る",
      btn_next: "次へ",
      btn_install: "インストール開始",
      btn_pause: "一時停止",
      btn_resume: "再開",
      btn_cancel: "キャンセル",
      btn_retry: "再試行",
      btn_locks: "ロック確認",
      btn_copy_log: "ログをコピー",
      btn_open_log: "ログを開く",
      btn_launch: "VWA を起動",
      pack_core_name: "コア本体とランタイム",
      pack_core_badge: "必須",
      pack_core_desc: "Python 3.12 + Qt6 + ミックス・形式変換・調声スタジオ。",
      pack_ai_base_name: "AI 分離・採譜エンジン",
      pack_ai_base_badge: "推奨",
      pack_ai_base_desc: "Duality+KARA2 分離 + GAME 採譜 + RMVPE + TiFA アライメント。",
      pack_ja_lyrics_name: "日本語歌詞認識・読み",
      pack_ja_lyrics_badge: "推奨",
      pack_ja_lyrics_desc: "RomajiASR 日本語認識 + kashi-g2p 漢字かな変換。",
      pack_zh_lyrics_name: "中国語・広東語・英語認識",
      pack_zh_lyrics_badge: "任意",
      pack_zh_lyrics_desc: "Qwen3-ASR 1.7B 重みと実行環境（約 4.4 GiB）。",
      upgrade_flat: "既存 v{0} を検出 · 自動分割レイアウト移行",
      upgrade_split: "Split v{0} を検出 · モデル保持アップグレード",
      err_container: "空ではない認識不能フォルダです。空フォルダまたは既存 VWA ルートを指定してください。",
      err_protected: "システム保護フォルダは非推奨です。別のフォルダを選んでください。",
      free_fmt: "空き {0}",
      state_queued: "待機",
      state_active: "進行中",
      state_done: "完了",
      state_error: "失敗"
    }
  };

  var state = Object.assign({
    lang: boot.lang || "zh-CN",
    theme: boot.theme || "dark",
    mode: "user",
    target_dir: "C:\\Users\\VWA",
    route: "modelscope",
    proxy_mode: "system",
    proxy_url: "",
    create_start_menu: true,
    create_desktop: true,
    launch_after: true,
    selected_packs: ["core", "pack_ai_base", "pack_ja_lyrics"],
    packs: [],
    target: { valid: true, layout_kind: "none", existing_version: "", free_formatted: "", is_onedrive: false, is_protected: false },
    release_version: "",
    packStates: {},
    installing: false,
    paused: false,
    installed: false,
    last_error: ""
  }, boot.initialState || {});

  var currentStep = boot.captureStep && boot.captureStep >= 1 && boot.captureStep <= 3 ? boot.captureStep : 1;
  var logLines = [];
  var highWaterPct = 0;

  function t(key) {
    var dict = STRINGS[state.lang] || STRINGS["zh-CN"];
    return dict[key] || STRINGS["zh-CN"][key] || key;
  }

  function fmtBytes(bytes) {
    if (!bytes || bytes <= 0) return "0 B";
    var units = ["B", "KB", "MB", "GB", "TB"];
    var v = bytes;
    var i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return (i >= 2 ? v.toFixed(2) : Math.round(v)) + " " + units[i];
  }

  function callRpc(method, params) {
    return new Promise(function (resolve, reject) {
      if (!window.chrome || !window.chrome.webview) {
        resolve({});
        return;
      }
      var id = rpcSeq++;
      pendingRpc[id] = { resolve: resolve, reject: reject };
      window.chrome.webview.postMessage({
        jsonrpc: "2.0",
        id: id,
        session: sessionToken,
        method: method,
        params: params || {}
      });
    });
  }

  if (window.chrome && window.chrome.webview) {
    window.chrome.webview.addEventListener("message", function (ev) {
      var msg = ev.data;
      if (typeof msg === "string") {
        try { msg = JSON.parse(msg); } catch (e) { return; }
      }
      if (!msg || typeof msg !== "object") return;
      if (msg.id && pendingRpc[msg.id]) {
        var entry = pendingRpc[msg.id];
        delete pendingRpc[msg.id];
        if (msg.error) entry.reject(new Error(msg.error.message || "RPC error"));
        else entry.resolve(msg.result);
        return;
      }
      if (msg.method) handleNotification(msg.method, msg.params || {});
    });
  }

  function handleNotification(method, p) {
    if (method === "release.updated") {
      if (p.version) {
        state.release_version = p.version;
        document.getElementById("versionPill").textContent = "v" + p.version;
      }
    } else if (method === "install.log") {
      if (p.line) {
        logLines.push(p.line);
        if (logLines.length > 250) logLines.shift();
        renderLogs();
      }
    } else if (method === "pack.state") {
      state.packStates[p.pack] = p.state;
      renderChecklist(4, false, false);
    } else if (method === "install.progress") {
      var pct = Math.max(highWaterPct, Number(p.percent || 0));
      highWaterPct = Math.min(100, pct);
      document.getElementById("progressPct").textContent = highWaterPct.toFixed(1) + "%";
      document.getElementById("progressFill").style.width = highWaterPct + "%";
      if (p.message) document.getElementById("progressStatus").textContent = p.message;
      if (p.speed_bps && p.speed_bps > 0) {
        document.getElementById("progressSpeed").textContent = fmtBytes(p.speed_bps) + "/s";
      }
      if (p.route) {
        document.getElementById("routeLivePill").textContent = p.route + " · " + (p.workers || 4) + "T";
      }
      renderChecklist(p.stage || 1, false, false);
    } else if (method === "install.state") {
      if (p.state === "running") {
        state.packStates = {};
        state.installing = true;
        state.paused = false;
        state.installed = false;
        document.getElementById("recoveryBar").classList.add("hidden");
        document.getElementById("progressFill").className = "progress-fill";
        document.getElementById("btnPause").textContent = t("btn_pause");
      } else if (p.state === "paused") {
        state.paused = true;
        document.getElementById("btnPause").textContent = t("btn_resume");
      } else if (p.state === "completed") {
        state.installing = false;
        state.installed = true;
        highWaterPct = 100;
        document.getElementById("progressPct").textContent = "100%";
        document.getElementById("progressFill").style.width = "100%";
        document.getElementById("progressFill").className = "progress-fill done";
        document.getElementById("progressHeading").textContent = t("step3_done");
        document.getElementById("progressSpeed").textContent = "";
        renderChecklist(4, true, false);
      } else if (p.state === "error" || p.state === "cancelled") {
        state.installing = false;
        state.installed = Boolean(p.core_ready);
        state.last_error = p.message || "";
        document.getElementById("progressFill").className = "progress-fill error";
        document.getElementById("progressHeading").textContent = t("step3_error");
        document.getElementById("errorText").textContent = state.last_error;
        document.getElementById("recoveryBar").classList.remove("hidden");
        renderChecklist(1, false, true);
      }
      updateFooterButtons();
    }
  }

  function applyTheme() {
    document.documentElement.setAttribute("data-theme", state.theme === "light" ? "light" : "dark");
    document.getElementById("btnTheme").textContent = state.theme === "light" ? "☾" : "☀";
  }

  function applyI18n() {
    document.documentElement.lang = state.lang;
    var nodes = document.querySelectorAll("[data-i18n]");
    for (var i = 0; i < nodes.length; i++) {
      var k = nodes[i].getAttribute("data-i18n");
      nodes[i].textContent = t(k);
    }
    document.getElementById("btnLang").textContent = state.lang === "zh-CN" ? "中" : (state.lang === "en" ? "EN" : "日");
    renderPacks();
    renderTargetState();
    renderModeState();
    renderNetworkSummary();
    updateFooterButtons();
    if (currentStep === 3 && boot.captureMode) {
      applyStep3Preview();
    }
  }

  function packKey(id, suffix) {
    return (id.indexOf("pack_") === 0 ? id : ("pack_" + id)) + "_" + suffix;
  }

  function renderPacks() {
    var grid = document.getElementById("packsGrid");
    var packs = (state.packs && state.packs.length) ? state.packs : [
      { id: "core", mandatory: true, download_bytes: 309329920, disk_bytes: 681574400 },
      { id: "pack_ai_base", mandatory: false, download_bytes: 934268798, disk_bytes: 1027604480 },
      { id: "pack_ja_lyrics", mandatory: false, download_bytes: 307682776, disk_bytes: 346030080 },
      { id: "pack_zh_lyrics", mandatory: false, download_bytes: 4733583702, disk_bytes: 5033164800 }
    ];
    grid.innerHTML = "";
    var totalDl = 0;
    var totalDisk = 0;

    for (var i = 0; i < packs.length; i++) {
      (function (pk) {
        var selected = pk.mandatory || state.selected_packs.indexOf(pk.id) >= 0;
        if (selected) {
          totalDl += pk.download_bytes || 0;
          totalDisk += pk.disk_bytes || 0;
        }
        var card = document.createElement("div");
        card.className = "pack-card" + (selected ? " selected" : "") + (pk.mandatory ? " locked" : "");
        card.innerHTML =
          '<div class="pack-top">' +
            '<div class="pack-title-row">' +
              '<span class="pack-check">' + (selected ? "✓" : "") + '</span>' +
              '<span class="pack-name">' + t(packKey(pk.id, "name")) + '</span>' +
            '</div>' +
            '<span class="pill ' + (pk.mandatory ? "pill-accent" : "pill-muted") + '">' + t(packKey(pk.id, "badge")) + '</span>' +
          '</div>' +
          '<div class="pack-desc">' + t(packKey(pk.id, "desc")) + '</div>' +
          '<div class="pack-foot">' +
            '<span class="pack-size">' + fmtBytes(pk.download_bytes) + '</span>' +
            '<span class="pack-tag">' + (pk.mandatory ? "Split Core" : "components-data/") + '</span>' +
          '</div>';
        if (!pk.mandatory) {
          card.addEventListener("click", function () {
            var idx = state.selected_packs.indexOf(pk.id);
            if (idx >= 0) state.selected_packs.splice(idx, 1);
            else state.selected_packs.push(pk.id);
            renderPacks();
          });
        }
        grid.appendChild(card);
      })(packs[i]);
    }
    document.getElementById("totalDownload").textContent = fmtBytes(totalDl);
    document.getElementById("totalDisk").textContent = fmtBytes(totalDisk);
  }

  function renderModeState() {
    var isPortable = state.mode === "portable";
    document.getElementById("modeUser").classList.toggle("active", !isPortable);
    document.getElementById("modePortable").classList.toggle("active", isPortable);
    document.getElementById("modeHint").textContent = t(isPortable ? "mode_portable_hint" : "mode_user_hint");
    document.getElementById("shortcutsRow").classList.toggle("disabled", isPortable);
  }

  function renderTargetState() {
    var tgt = state.target || {};
    var input = document.getElementById("txtTargetDir");
    if (document.activeElement !== input && state.target_dir) input.value = state.target_dir;

    var freeEl = document.getElementById("freeSpacePill");
    freeEl.textContent = tgt.free_formatted ? t("free_fmt").replace("{0}", tgt.free_formatted) : "—";

    var odEl = document.getElementById("oneDrivePill");
    odEl.classList.toggle("hidden", !tgt.is_onedrive);

    var badge = document.getElementById("upgradeBadge");
    var notice = document.getElementById("targetNotice");
    notice.className = "notice-banner hidden";
    badge.classList.add("hidden");

    if (tgt.layout_kind === "flat" && tgt.existing_version) {
      var msgFlat = t("upgrade_flat").replace("{0}", tgt.existing_version);
      badge.textContent = msgFlat;
      badge.classList.remove("hidden");
      notice.textContent = msgFlat;
      notice.classList.remove("hidden");
    } else if (tgt.layout_kind === "split" && tgt.existing_version) {
      var msgSplit = t("upgrade_split").replace("{0}", tgt.existing_version);
      badge.textContent = msgSplit;
      badge.classList.remove("hidden");
      notice.textContent = msgSplit;
      notice.classList.remove("hidden");
    } else if (tgt.layout_kind === "unrecognized_nonempty" || tgt.layout_kind === "corrupt_layout") {
      notice.textContent = t("err_container");
      notice.className = "notice-banner error";
    } else if (tgt.is_protected) {
      notice.textContent = t("err_protected");
      notice.className = "notice-banner error";
    }
  }

  function renderNetworkSummary() {
    var rMap = { modelscope: "ModelScope", auto: "Auto", direct: "GitHub", mirror: "Mirror" };
    var pMap = { system: "System", direct: "Direct", custom: "Custom" };
    var label = (rMap[state.route] || "ModelScope") + " · " + (pMap[state.proxy_mode] || "System");
    document.getElementById("netDrawerSummary").textContent = label;
    document.getElementById("routeSummary").textContent = (rMap[state.route] || "ModelScope") + " Auto";
    document.getElementById("proxyUrlRow").classList.toggle("hidden", state.proxy_mode !== "custom");
  }

  function renderChecklist(stage, allDone, failed) {
    var list = document.getElementById("packChecklist");
    list.innerHTML = "";
    var items = state.selected_packs.length ? state.selected_packs : ["core"];
    for (var i = 0; i < items.length; i++) {
      var id = items[i];
      var dotCls = "status-dot";
      var lbl = t("state_queued");
      var status = allDone ? "done" : state.packStates[id];
      if (!status && id === "core") status = failed ? "error" : "active";
      if (status) {
        dotCls += " " + status;
        lbl = t("state_" + status);
      }
      var row = document.createElement("div");
      row.className = "chk-row";
      row.innerHTML =
        '<div class="chk-left"><span class="' + dotCls + '"></span><span>' + t(packKey(id, "name")) + '</span></div>' +
        '<span class="chk-state">' + lbl + '</span>';
      list.appendChild(row);
    }
  }

  function renderLogs() {
    document.getElementById("logLineCount").textContent = String(logLines.length);
    var el = document.getElementById("logConsole");
    el.textContent = logLines.join("\n");
    el.scrollTop = el.scrollHeight;
  }

  function setStep(step) {
    currentStep = step;
    for (var s = 1; s <= 3; s++) {
      var view = document.getElementById("step" + s);
      view.classList.toggle("active", s === step);
      var dot = document.querySelector('[data-step-dot="' + s + '"]');
      if (dot) {
        dot.classList.toggle("active", s === step);
        dot.classList.toggle("done", s < step);
      }
    }
    if (step === 3) {
      renderChecklist(1, state.installed, false);
      if (boot.captureMode) applyStep3Preview();
    }
    updateFooterButtons();
  }

  function applyStep3Preview() {
    highWaterPct = 64.5;
    document.getElementById("progressPct").textContent = "64.5%";
    document.getElementById("progressFill").style.width = "64.5%";
    document.getElementById("progressSpeed").textContent = "42.8 MB/s · 00:18";
    document.getElementById("routeLivePill").textContent = "ModelScope · 4T";
    document.getElementById("progressStatus").textContent = state.lang === "en"
      ? "Downloading verified chunks & preparing Split Layout v2 transaction…"
      : (state.lang === "ja" ? "検証済みチャンクをダウンロード中…" : "正在高速分片下载并校验 SHA-256（Split Layout v2）…");
    logLines = [
      "[07:55:01.112] [INFO] [TX] Started WAL transaction split-install",
      "[07:55:01.204] [INFO] [DISK] Volume budget verified: sufficient headroom",
      "[07:55:02.480] [INFO] [HTTP] Active route ModelScope (4 workers, sparse I/O)"
    ];
    renderLogs();
    renderChecklist(2, false, false);
  }

  function updateFooterButtons() {
    var btnBack = document.getElementById("btnBack");
    var btnNext = document.getElementById("btnNext");
    var btnPause = document.getElementById("btnPause");
    var btnCancel = document.getElementById("btnCancel");
    var btnLaunch = document.getElementById("btnLaunch");

    btnBack.classList.toggle("hidden", currentStep !== 2 || state.installing);
    btnPause.classList.toggle("hidden", currentStep !== 3 || !state.installing);
    btnCancel.classList.toggle("hidden", currentStep !== 3 || !state.installing);
    btnLaunch.classList.toggle("hidden", !(currentStep === 3 && state.installed));
    btnNext.classList.toggle("hidden", currentStep === 3);

    if (currentStep === 1) {
      btnNext.textContent = t("btn_next");
      btnNext.disabled = false;
    } else if (currentStep === 2) {
      btnNext.textContent = t("btn_install");
      btnNext.disabled = !(state.target && state.target.valid !== false);
    }
  }

  function collectInstallParams() {
    return {
      target_dir: state.target_dir,
      mode: state.mode,
      route: state.route,
      proxy_mode: state.proxy_mode,
      proxy_url: state.proxy_url,
      packs: state.selected_packs,
      create_start_menu: document.getElementById("chkStartMenu").checked,
      create_desktop: document.getElementById("chkDesktop").checked,
      launch_after: document.getElementById("chkLaunch").checked
    };
  }

  function bindEvents() {
    document.getElementById("btnTheme").addEventListener("click", function () {
      state.theme = state.theme === "dark" ? "light" : "dark";
      applyTheme();
      callRpc("ui.setTheme", { theme: state.theme });
    });

    document.getElementById("btnLang").addEventListener("click", function () {
      state.lang = state.lang === "zh-CN" ? "en" : (state.lang === "en" ? "ja" : "zh-CN");
      applyI18n();
      callRpc("ui.setLanguage", { lang: state.lang });
    });

    document.getElementById("modeUser").addEventListener("click", function () {
      state.mode = "user";
      renderModeState();
      callRpc("target.validate", { path: state.target_dir, mode: state.mode });
    });
    document.getElementById("modePortable").addEventListener("click", function () {
      state.mode = "portable";
      renderModeState();
      callRpc("target.validate", { path: state.target_dir, mode: state.mode });
    });

    document.getElementById("btnBrowse").addEventListener("click", function () {
      callRpc("target.pick", {}).then(function (res) {
        if (res && res.path) {
          state.target_dir = res.path;
          state.target = res;
          renderTargetState();
          updateFooterButtons();
        }
      });
    });

    document.getElementById("txtTargetDir").addEventListener("change", function (ev) {
      state.target_dir = ev.target.value.trim();
      callRpc("target.validate", { path: state.target_dir, mode: state.mode }).then(function (res) {
        if (res && typeof res === "object") {
          state.target = res;
          renderTargetState();
          updateFooterButtons();
        }
      });
    });

    document.getElementById("btnNetDrawer").addEventListener("click", function () {
      var btn = document.getElementById("btnNetDrawer");
      var body = document.getElementById("netDrawerBody");
      var open = body.classList.toggle("hidden") === false;
      btn.setAttribute("aria-expanded", open ? "true" : "false");
    });

    document.getElementById("btnLogDrawer").addEventListener("click", function () {
      var btn = document.getElementById("btnLogDrawer");
      var body = document.getElementById("logDrawerBody");
      var open = body.classList.toggle("hidden") === false;
      btn.setAttribute("aria-expanded", open ? "true" : "false");
    });

    document.getElementById("selRoute").addEventListener("change", function (ev) {
      state.route = ev.target.value;
      renderNetworkSummary();
    });
    document.getElementById("selProxy").addEventListener("change", function (ev) {
      state.proxy_mode = ev.target.value;
      renderNetworkSummary();
    });
    document.getElementById("txtProxyUrl").addEventListener("change", function (ev) {
      state.proxy_url = ev.target.value.trim();
    });

    document.getElementById("btnBack").addEventListener("click", function () {
      if (currentStep === 2) setStep(1);
    });

    document.getElementById("btnNext").addEventListener("click", function () {
      if (currentStep === 1) {
        setStep(2);
      } else if (currentStep === 2) {
        highWaterPct = 0;
        setStep(3);
        callRpc("install.start", collectInstallParams());
      }
    });

    document.getElementById("btnPause").addEventListener("click", function () {
      callRpc(state.paused ? "install.resume" : "install.pause", {});
    });
    document.getElementById("btnCancel").addEventListener("click", function () {
      callRpc("install.cancel", {});
    });
    document.getElementById("btnRetry").addEventListener("click", function () {
      callRpc("install.retry", collectInstallParams());
    });
    document.getElementById("btnInspectLocks").addEventListener("click", function () {
      callRpc("locks.inspect", { path: state.target_dir }).then(function (res) {
        var list = (res && res.blockers) ? res.blockers : [];
        var line = list.length
          ? "Blocking processes: " + list.map(function (b) { return b.name + " (PID " + b.pid + ")"; }).join(", ")
          : "No blocking processes detected.";
        logLines.push("[RM] " + line);
        renderLogs();
        document.getElementById("logDrawerBody").classList.remove("hidden");
        document.getElementById("btnLogDrawer").setAttribute("aria-expanded", "true");
      });
    });
    document.getElementById("btnCopyLog").addEventListener("click", function () {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(logLines.join("\n"));
      }
    });
    document.getElementById("btnOpenLog").addEventListener("click", function () {
      callRpc("logs.open", {});
    });
    document.getElementById("btnLaunch").addEventListener("click", function () {
      callRpc("app.launch", {});
    });

    var dots = document.querySelectorAll("[data-step-dot]");
    for (var i = 0; i < dots.length; i++) {
      (function (btn) {
        btn.addEventListener("click", function () {
          if (state.installing) return;
          var targetStep = Number(btn.getAttribute("data-step-dot"));
          if (targetStep === 1 || targetStep === 2) setStep(targetStep);
        });
      })(dots[i]);
    }
  }

  function init() {
    document.getElementById("versionPill").textContent = state.release_version ? "v" + state.release_version : "";
    document.getElementById("selRoute").value = state.route || "modelscope";
    document.getElementById("selProxy").value = state.proxy_mode || "system";
    document.getElementById("txtProxyUrl").value = state.proxy_url || "";
    applyTheme();
    applyI18n();
    bindEvents();
    setStep(currentStep);

    callRpc("ui.ready", {}).then(function (snap) {
      if (snap && typeof snap === "object" && snap.target_dir) {
        state = Object.assign(state, snap);
        if (state.release_version) document.getElementById("versionPill").textContent = "v" + state.release_version;
        if (boot.theme) state.theme = boot.theme;
        if (boot.lang) state.lang = boot.lang;
        applyTheme();
        applyI18n();
        setStep(currentStep);
      }
      if (!boot.captureMode) {
        callRpc("release.resolve", { route: state.route, proxy_mode: state.proxy_mode, proxy_url: state.proxy_url });
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
