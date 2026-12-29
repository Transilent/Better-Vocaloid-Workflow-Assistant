using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace VwaOnlineInstaller
{
    internal sealed class SetupIpcController
    {
        public const string AllowedOriginPrefix = "https://setup.vwa.invalid/";
        public const string AllowedOriginHost = "setup.vwa.invalid";

        private static readonly HashSet<string> AllowedMethods = new HashSet<string>(StringComparer.Ordinal)
        {
            "ui.ready", "ui.getState", "ui.setLanguage", "ui.setTheme",
            "target.pick", "target.validate",
            "release.resolve", "packs.list",
            "install.plan", "install.start", "install.pause", "install.resume", "install.cancel", "install.retry",
            "migration.inspect", "locks.inspect", "logs.open", "logs.get",
            "app.launch", "window.close", "window.minimize"
        };

        private readonly JavaScriptSerializer _json = new JavaScriptSerializer { MaxJsonLength = 8 * 1024 * 1024 };
        private readonly object _gate = new object();
        private readonly string _pinnedVersion;
        private readonly string _manifestBase;

        public readonly string SessionToken;
        private long _eventSeq;
        private Action<string> _pushEvent;
        private Action<string> _onWindowAction;
        private Func<string, string> _pickFolderCallback;
        private Action<bool> _onThemeChanged;

        private string _language;
        private string _theme = "dark";
        private string _installMode = "user";
        private string _targetDir;
        private string _route = "modelscope";
        private string _proxyMode = "system";
        private string _proxyUrl = "";
        private bool _createStartMenu = true;
        private bool _createDesktop = true;
        private bool _launchAfter = true;
        private List<string> _selectedPacks = new List<string> { "core", "pack_ai_base", "pack_ja_lyrics" };
        private ReleaseInfo _release;
        private bool _installing;
        private bool _paused;
        private bool _installed;
        private string _lastError = "";
        private double _highWaterPercent;
        private CancellationTokenSource _cts;
        private readonly ManualResetEventSlim _pauseGate = new ManualResetEventSlim(true);

        public SetupIpcController(
            string pinnedVersion,
            string manifestBase,
            string initialTargetDir,
            string initialTheme,
            string initialLang,
            List<string> initialPacks)
        {
            _pinnedVersion = pinnedVersion ?? "";
            _manifestBase = manifestBase ?? "";
            _targetDir = string.IsNullOrWhiteSpace(initialTargetDir) ? WindowsIntegration.DefaultInstallDir() : initialTargetDir;
            _theme = (initialTheme == "light") ? "light" : "dark";
            _language = string.IsNullOrWhiteSpace(initialLang) ? I18n.CurrentLanguage : initialLang;
            I18n.CurrentLanguage = _language;
            if (initialPacks != null && initialPacks.Count > 0)
                _selectedPacks = InstallLayout.NormalizeSelectedPacks(initialPacks);
            SessionToken = GenerateSessionToken();
            SetupLog.LineAppended += OnLogLine;
        }

        private static string GenerateSessionToken()
        {
            var bytes = new byte[16];
            using (var rng = RandomNumberGenerator.Create()) rng.GetBytes(bytes);
            var sb = new StringBuilder(32);
            for (int i = 0; i < bytes.Length; i++) sb.Append(bytes[i].ToString("x2", CultureInfo.InvariantCulture));
            return sb.ToString();
        }

        public static bool IsAllowedOrigin(string sourceUrl)
        {
            if (string.IsNullOrWhiteSpace(sourceUrl)) return false;
            Uri uri;
            if (!Uri.TryCreate(sourceUrl, UriKind.Absolute, out uri)) return false;
            if (!string.Equals(uri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase)) return false;
            if (!string.Equals(uri.Host, AllowedOriginHost, StringComparison.OrdinalIgnoreCase)) return false;
            if (uri.Port != 443 || !string.IsNullOrEmpty(uri.UserInfo)) return false;
            return true;
        }

        public static bool IsAllowedMethod(string method)
        {
            return !string.IsNullOrEmpty(method) && AllowedMethods.Contains(method);
        }

        public void BindHost(
            Action<string> pushEvent,
            Action<string> onWindowAction,
            Func<string, string> pickFolderCallback,
            Action<bool> onThemeChanged)
        {
            lock (_gate)
            {
                _pushEvent = pushEvent;
                _onWindowAction = onWindowAction;
                _pickFolderCallback = pickFolderCallback;
                _onThemeChanged = onThemeChanged;
            }
        }

        public string BuildInitialStateJson(int initialStep)
        {
            Dictionary<string, object> state = BuildStateSnapshot();
            state["initial_step"] = initialStep;
            return _json.Serialize(state);
        }

        private void OnLogLine(string line)
        {
            EmitNotification("install.log", new Dictionary<string, object> { { "line", line } });
        }

        private void EmitNotification(string method, Dictionary<string, object> parameters)
        {
            Action<string> push;
            long seq;
            lock (_gate)
            {
                push = _pushEvent;
                seq = ++_eventSeq;
            }
            if (push == null) return;
            if (parameters == null) parameters = new Dictionary<string, object>();
            parameters["seq"] = seq;
            parameters["session"] = SessionToken;
            var msg = new Dictionary<string, object>
            {
                { "jsonrpc", "2.0" },
                { "method", method },
                { "params", parameters }
            };
            try { push(_json.Serialize(msg)); } catch (Exception) { }
        }

        public string HandleRpc(string rawJson, string originUrl)
        {
            object id = null;
            try
            {
                if (!IsAllowedOrigin(originUrl))
                {
                    SetupLog.Warn("IPC", "Rejected RPC from disallowed origin: " + (originUrl ?? "<null>"));
                    return MakeError(null, -32002, "Disallowed IPC origin.");
                }

                var req = _json.DeserializeObject(rawJson) as Dictionary<string, object>;
                if (req == null) return MakeError(null, -32700, "Invalid JSON-RPC payload.");
                req.TryGetValue("id", out id);
                string version = ReleaseCatalog.GetString(req, "jsonrpc");
                string method = ReleaseCatalog.GetString(req, "method");
                string session = ReleaseCatalog.GetString(req, "session");
                object paramsObj;
                var p = (req.TryGetValue("params", out paramsObj) && paramsObj is Dictionary<string, object>)
                    ? (Dictionary<string, object>)paramsObj
                    : new Dictionary<string, object>();
                if (string.IsNullOrEmpty(session)) session = ReleaseCatalog.GetString(p, "session");

                if (version != "2.0") return MakeError(id, -32600, "Unsupported JSON-RPC version.");
                if (!string.Equals(session, SessionToken, StringComparison.Ordinal))
                    return MakeError(id, -32001, "Invalid session token.");
                if (!IsAllowedMethod(method))
                    return MakeError(id, -32601, "Method not allowed: " + method);

                object result = Dispatch(method, p);
                return _json.Serialize(new Dictionary<string, object>
                {
                    { "jsonrpc", "2.0" },
                    { "id", id },
                    { "result", result }
                });
            }
            catch (Exception ex)
            {
                SetupLog.Error("IPC", "RPC error: " + ex.Message);
                return MakeError(id, -32000, ex.Message);
            }
        }

        private string MakeError(object id, int code, string message)
        {
            return _json.Serialize(new Dictionary<string, object>
            {
                { "jsonrpc", "2.0" },
                { "id", id },
                { "error", new Dictionary<string, object> { { "code", code }, { "message", message } } }
            });
        }

        private object Dispatch(string method, Dictionary<string, object> p)
        {
            switch (method)
            {
                case "ui.ready":
                    SetupLog.Info("IPC", "WebView2 UI signalled ui.ready");
                    return BuildStateSnapshot();

                case "ui.getState":
                    return BuildStateSnapshot();

                case "ui.setLanguage":
                    string lang = ReleaseCatalog.GetString(p, "lang");
                    if (lang == "zh-CN" || lang == "en" || lang == "ja")
                    {
                        _language = lang;
                        I18n.CurrentLanguage = lang;
                    }
                    return new Dictionary<string, object> { { "lang", _language } };

                case "ui.setTheme":
                    string theme = ReleaseCatalog.GetString(p, "theme");
                    _theme = (theme == "light") ? "light" : "dark";
                    Action<bool> themeCb;
                    lock (_gate) { themeCb = _onThemeChanged; }
                    if (themeCb != null) themeCb(_theme == "dark");
                    return new Dictionary<string, object> { { "theme", _theme } };

                case "packs.list":
                    return BuildPacksPayload();

                case "target.pick":
                    Func<string, string> picker;
                    lock (_gate) { picker = _pickFolderCallback; }
                    string picked = picker != null ? picker(_targetDir) : "";
                    if (!string.IsNullOrEmpty(picked))
                    {
                        string leaf = Path.GetFileName(picked.TrimEnd('\\', '/'));
                        if (!string.Equals(leaf, "VWA", StringComparison.OrdinalIgnoreCase)
                            && !File.Exists(Path.Combine(picked, "layout.json"))
                            && !File.Exists(Path.Combine(picked, "version.json")))
                            picked = Path.Combine(picked, "VWA");
                        _targetDir = picked;
                    }
                    return ValidateTarget(_targetDir);

                case "target.validate":
                    string dir = ReleaseCatalog.GetString(p, "path");
                    if (!string.IsNullOrWhiteSpace(dir)) _targetDir = dir.Trim();
                    string modeArg = ReleaseCatalog.GetString(p, "mode");
                    if (modeArg == "user" || modeArg == "portable") _installMode = modeArg;
                    return ValidateTarget(_targetDir);

                case "release.resolve":
                    string routeArg = ReleaseCatalog.GetString(p, "route");
                    if (!string.IsNullOrEmpty(routeArg)) _route = routeArg;
                    string proxyModeArg = ReleaseCatalog.GetString(p, "proxy_mode");
                    if (!string.IsNullOrEmpty(proxyModeArg)) _proxyMode = proxyModeArg;
                    string proxyUrlArg = ReleaseCatalog.GetString(p, "proxy_url");
                    if (p.ContainsKey("proxy_url")) _proxyUrl = proxyUrlArg;
                    StartReleaseResolveAsync();
                    return new Dictionary<string, object> { { "started", true } };

                case "install.plan":
                    ApplyOptionsFromParams(p);
                    return ComputeInstallPlan();

                case "install.start":
                case "install.retry":
                    ApplyOptionsFromParams(p);
                    StartInstallBackground();
                    return new Dictionary<string, object> { { "started", true } };

                case "install.pause":
                    _paused = true;
                    _pauseGate.Reset();
                    EmitNotification("install.state", new Dictionary<string, object> { { "state", "paused" } });
                    return new Dictionary<string, object> { { "paused", true } };

                case "install.resume":
                    _paused = false;
                    _pauseGate.Set();
                    EmitNotification("install.state", new Dictionary<string, object> { { "state", "running" } });
                    return new Dictionary<string, object> { { "paused", false } };

                case "install.cancel":
                    _paused = false;
                    _pauseGate.Set();
                    lock (_gate) { if (_cts != null) _cts.Cancel(); }
                    return new Dictionary<string, object> { { "cancelling", true } };

                case "migration.inspect":
                    string inspectDir = ReleaseCatalog.GetString(p, "path");
                    if (string.IsNullOrWhiteSpace(inspectDir)) inspectDir = _targetDir;
                    return ValidateTarget(inspectDir);

                case "locks.inspect":
                    string lockDir = ReleaseCatalog.GetString(p, "path");
                    if (string.IsNullOrWhiteSpace(lockDir)) lockDir = _targetDir;
                    List<BlockingProcessInfo> blockers = RestartManager.InspectTargetDirectory(lockDir);
                    var items = new List<Dictionary<string, object>>();
                    foreach (BlockingProcessInfo b in blockers)
                    {
                        items.Add(new Dictionary<string, object>
                        {
                            { "pid", b.Pid }, { "name", b.Name }, { "description", b.Description },
                            { "is_vwa", b.IsVwaProcess }
                        });
                    }
                    return new Dictionary<string, object> { { "blockers", items.ToArray() } };

                case "logs.open":
                    string logFile = SetupLog.LogFilePath;
                    if (!string.IsNullOrEmpty(logFile) && File.Exists(logFile))
                    {
                        try { System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo("explorer.exe", "/select,\"" + logFile + "\"") { UseShellExecute = true }); }
                        catch (Exception) { }
                    }
                    return new Dictionary<string, object> { { "path", logFile } };

                case "logs.get":
                    return new Dictionary<string, object>
                    {
                        { "path", SetupLog.LogFilePath },
                        { "lines", SetupLog.GetRecentLines() }
                    };

                case "app.launch":
                    bool ok = WindowsIntegration.LaunchVwa(_targetDir);
                    if (ok) InvokeWindowAction("close");
                    return new Dictionary<string, object> { { "launched", ok } };

                case "window.close":
                    InvokeWindowAction("close");
                    return new Dictionary<string, object> { { "ok", true } };

                case "window.minimize":
                    InvokeWindowAction("minimize");
                    return new Dictionary<string, object> { { "ok", true } };
            }
            return new Dictionary<string, object> { { "ok", true } };
        }

        private void InvokeWindowAction(string act)
        {
            Action<string> cb;
            lock (_gate) { cb = _onWindowAction; }
            if (cb != null) cb(act);
        }

        private void ApplyOptionsFromParams(Dictionary<string, object> p)
        {
            string dir = ReleaseCatalog.GetString(p, "target_dir");
            if (!string.IsNullOrWhiteSpace(dir)) _targetDir = dir.Trim();
            string mode = ReleaseCatalog.GetString(p, "mode");
            if (mode == "user" || mode == "portable") _installMode = mode;
            string route = ReleaseCatalog.GetString(p, "route");
            if (!string.IsNullOrWhiteSpace(route)) _route = route;
            string proxyMode = ReleaseCatalog.GetString(p, "proxy_mode");
            if (!string.IsNullOrWhiteSpace(proxyMode)) _proxyMode = proxyMode;
            if (p.ContainsKey("proxy_url")) _proxyUrl = ReleaseCatalog.GetString(p, "proxy_url");
            object rawVal;
            if (p.TryGetValue("create_start_menu", out rawVal) && rawVal is bool) _createStartMenu = (bool)rawVal;
            if (p.TryGetValue("create_desktop", out rawVal) && rawVal is bool) _createDesktop = (bool)rawVal;
            if (p.TryGetValue("launch_after", out rawVal) && rawVal is bool) _launchAfter = (bool)rawVal;
            if (p.TryGetValue("packs", out rawVal) && rawVal is IEnumerable && !(rawVal is string))
            {
                var reqPacks = new List<string>();
                foreach (object o in (IEnumerable)rawVal)
                    if (o != null) reqPacks.Add(Convert.ToString(o, CultureInfo.InvariantCulture));
                _selectedPacks = InstallLayout.NormalizeSelectedPacks(reqPacks);
            }
        }

        private Dictionary<string, object> BuildStateSnapshot()
        {
            return new Dictionary<string, object>
            {
                { "lang", _language },
                { "theme", _theme },
                { "mode", _installMode },
                { "target_dir", _targetDir },
                { "route", _route },
                { "proxy_mode", _proxyMode },
                { "proxy_url", _proxyUrl },
                { "create_start_menu", _createStartMenu },
                { "create_desktop", _createDesktop },
                { "launch_after", _launchAfter },
                { "selected_packs", _selectedPacks.ToArray() },
                { "packs", BuildPacksPayload() },
                { "target", ValidateTarget(_targetDir) },
                { "release_version", _release != null ? _release.Version : _pinnedVersion },
                { "release_ready", _release != null },
                { "installing", _installing },
                { "paused", _paused },
                { "installed", _installed },
                { "last_error", _lastError },
                { "log_path", SetupLog.LogFilePath }
            };
        }

        private object[] BuildPacksPayload()
        {
            List<PackDescriptor> packs = InstallLayout.LoadPackPolicy();
            var rows = new List<Dictionary<string, object>>();
            foreach (PackDescriptor d in packs)
            {
                if (d.IndividualOnly) continue;
                rows.Add(new Dictionary<string, object>
                {
                    { "id", d.Id },
                    { "mandatory", d.Mandatory },
                    { "selected_by_default", d.SelectedByDefault },
                    { "selected", _selectedPacks.Contains(d.Id) },
                    { "components", d.Components.ToArray() },
                    { "download_bytes", d.EstimatedDownloadBytes },
                    { "disk_bytes", d.EstimatedDiskBytes }
                });
            }
            return rows.ToArray();
        }

        private Dictionary<string, object> ValidateTarget(string path)
        {
            bool unknown;
            long free = DiskPlanner.GetFreeBytes(path, out unknown);
            LayoutInspection insp = InstallLayout.Inspect(path);
            bool oneDrive = DiskPlanner.IsOneDrivePath(path);
            bool protectedPath = DiskPlanner.IsProtectedSystemPath(path);
            bool valid = !string.IsNullOrWhiteSpace(path)
                && !protectedPath
                && insp.Kind != "unrecognized_nonempty"
                && insp.Kind != "corrupt_layout";

            return new Dictionary<string, object>
            {
                { "path", DiskPlanner.StripExtendedPrefix(path) },
                { "valid", valid },
                { "layout_kind", insp.Kind },
                { "existing_version", insp.Version },
                { "nested_hint", insp.NestedHint },
                { "free_bytes", free },
                { "free_formatted", free >= 0 ? ReleaseCatalog.FormatBytes(free) : "" },
                { "space_unknown", unknown },
                { "is_onedrive", oneDrive },
                { "is_protected", protectedPath }
            };
        }

        private Dictionary<string, object> ComputeInstallPlan()
        {
            long dl = 0, disk = 0;
            foreach (PackDescriptor d in InstallLayout.LoadPackPolicy())
            {
                if (_selectedPacks.Contains(d.Id))
                {
                    dl += d.EstimatedDownloadBytes;
                    disk += d.EstimatedDiskBytes;
                }
            }
            VolumeBudget budget = DiskPlanner.EvaluateInstallVolume(_targetDir, _targetDir, dl, disk, 1, "");
            return new Dictionary<string, object>
            {
                { "download_bytes", dl },
                { "disk_bytes", disk },
                { "required_peak_bytes", budget.RequiredPeakBytes },
                { "free_bytes", budget.FreeBytes },
                { "space_unknown", budget.SpaceUnknown },
                { "space_sufficient", budget.Sufficient },
                { "packs", _selectedPacks.ToArray() },
                { "target", ValidateTarget(_targetDir) }
            };
        }

        private void StartReleaseResolveAsync()
        {
            Task.Run(async delegate
            {
                try
                {
                    using (HttpClient client = DownloadEngine.CreateHttpClient(_proxyMode, _proxyUrl))
                    {
                        ReleaseInfo rel = await ReleaseCatalog.FetchReleaseAsync(
                            client, _pinnedVersion, _route, _manifestBase, CancellationToken.None).ConfigureAwait(false);
                        _release = rel;
                        EmitNotification("release.updated", new Dictionary<string, object>
                        {
                            { "ready", true },
                            { "version", rel.Version },
                            { "release_url", rel.ReleaseUrl },
                            { "core_bytes", rel.CorePlan != null ? rel.CorePlan.TotalBytes : 0 }
                        });
                    }
                }
                catch (Exception ex)
                {
                    SetupLog.Warn("IPC", "release.resolve failed: " + ex.Message);
                    EmitNotification("release.updated", new Dictionary<string, object>
                    {
                        { "ready", false },
                        { "error", ex.Message }
                    });
                }
            });
        }

        private void StartInstallBackground()
        {
            lock (_gate)
            {
                if (_installing) return;
                _installing = true;
                _installed = false;
                _paused = false;
                _lastError = "";
                _highWaterPercent = 0;
                _pauseGate.Set();
                _cts = new CancellationTokenSource();
            }

            EmitNotification("install.state", new Dictionary<string, object> { { "state", "running" } });
            Task.Run(async delegate
            {
                CancellationToken ct = _cts.Token;
                try
                {
                    using (HttpClient client = DownloadEngine.CreateHttpClient(_proxyMode, _proxyUrl))
                    {
                        ReleaseInfo rel = _release;
                        if (rel == null)
                        {
                            rel = await ReleaseCatalog.FetchReleaseAsync(
                                client, _pinnedVersion, _route, _manifestBase, ct).ConfigureAwait(false);
                            _release = rel;
                        }
                        string effectiveVariant = _selectedPacks.Contains("pack_zh_lyrics") ? "full"
                            : (_selectedPacks.Contains("pack_ai_base") || _selectedPacks.Contains("pack_ja_lyrics")) ? "jpn" : "core";
                        PortableVariantPlan plan = rel.Plan(effectiveVariant) ?? rel.CorePlan ?? rel.JpnPlan ?? rel.FullPlan;
                        if (plan == null) throw new InvalidOperationException(I18n.T("err_no_release"));

                        var opts = new InstallOptions
                        {
                            Variant = plan.Variant,
                            TargetDir = _targetDir,
                            RouteSource = _route,
                            ProxyMode = _proxyMode,
                            ProxyUrl = _proxyUrl,
                            Workers = 4,
                            CreateStartMenu = _installMode == "user" && _createStartMenu,
                            CreateDesktop = _installMode == "user" && _createDesktop,
                            LaunchAfter = _launchAfter,
                            ManifestBaseOverride = _manifestBase,
                            SplitLayout = true,
                            InstallMode = _installMode,
                            SelectedPacks = new List<string>(_selectedPacks),
                            PackState = (id, status) => EmitNotification("pack.state", new Dictionary<string, object>
                            {
                                { "pack", id }, { "state", status }
                            }),
                            PauseGate = _pauseGate
                        };

                        await DownloadEngine.ExecuteInstallAsync(client, plan, opts, delegate (InstallProgress prog)
                        {
                            double overall = ComputeMonotonicOverall(prog);
                            EmitNotification("install.progress", new Dictionary<string, object>
                            {
                                { "stage", prog.Stage },
                                { "percent", overall },
                                { "done_bytes", prog.DoneBytes },
                                { "total_bytes", prog.TotalBytes },
                                { "speed_bps", prog.SpeedBps },
                                { "route", prog.ActiveRoute ?? "" },
                                { "workers", prog.Workers },
                                { "message", prog.Message ?? "" }
                            });
                        }, ct).ConfigureAwait(false);

                        lock (_gate) { _installing = false; _installed = true; }
                        EmitNotification("install.state", new Dictionary<string, object>
                        {
                            { "state", "completed" },
                            { "version", rel.Version },
                            { "target_dir", _targetDir }
                        });
                        if (_launchAfter && Environment.GetEnvironmentVariable("VWA_TESTING") != "1")
                            WindowsIntegration.LaunchVwa(_targetDir);
                    }
                }
                catch (OperationCanceledException)
                {
                    lock (_gate) { _installing = false; _lastError = I18n.T("status_cancelled"); }
                    EmitNotification("install.state", new Dictionary<string, object>
                    {
                        { "state", "cancelled" },
                        { "message", I18n.T("status_cancelled") }
                    });
                }
                catch (Exception ex)
                {
                    SetupLog.Error("INSTALL", ex.ToString());
                    bool coreReady = File.Exists(MigrationEngine.LongPath(Path.Combine(_targetDir, "layout.json")))
                        && File.Exists(MigrationEngine.LongPath(Path.Combine(_targetDir, InstallLayout.AppSubdir, "version.json")));
                    lock (_gate) { _installing = false; _installed = coreReady; _lastError = ex.Message; }
                    EmitNotification("install.state", new Dictionary<string, object>
                    {
                        { "state", "error" },
                        { "core_ready", coreReady },
                        { "message", ex.Message }
                    });
                }
            });
        }

        private double ComputeMonotonicOverall(InstallProgress p)
        {
            double mapped = 0;
            if (p.Stage <= 1) mapped = p.Percent * 0.62;
            else if (p.Stage == 2) mapped = 62.0 + p.Percent * 0.13;
            else if (p.Stage == 3) mapped = 75.0 + p.Percent * 0.15;
            else mapped = 90.0 + p.Percent * 0.10;
            if (mapped > _highWaterPercent) _highWaterPercent = mapped;
            return Math.Min(100.0, _highWaterPercent);
        }
    }
}
