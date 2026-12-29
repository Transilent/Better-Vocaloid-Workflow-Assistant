using VwaMigration;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Net.Http;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows;

namespace VwaOnlineInstaller
{
    internal static class Program
    {
        [STAThread]
        public static int Main(string[] args)
        {
            try
            {
                AppContext.SetSwitch("Switch.System.IO.UseLegacyPathHandling", false);
                AppContext.SetSwitch("Switch.System.IO.BlockLongPaths", false);
            }
            catch (Exception) { }

            SetupLog.Initialize();

            string pinnedVersion = "";
            string manifestBase = "";
            string variant = "core";
            bool explicitVariant = false;
            string targetDir = WindowsIntegration.DefaultInstallDir();
            bool explicitTargetDir = false;
            string route = "auto";
            string proxyMode = "system";
            string proxyUrl = "";
            int workers = 4;
            int chunkBytes = 16 * 1024 * 1024;
            long parallelMin = 8 * 1024 * 1024;
            int waitPid = 0;
            bool headless = false;
            bool noShortcuts = false;
            bool noLaunch = false;
            bool smokeUi = false;
            string capturePng = "";
            string themeArg = "dark";
            string uiBackend = "auto";
            int initialStep = 1;

            // Wave 2 Split Layout v2 / Maintenance CLI options
            string layoutArg = "";
            string installMode = "user";
            bool explicitInstallMode = false;
            string packsCsv = "";
            bool doUninstall = false;
            bool uninstallWorker = false;
            bool quiet = false;
            bool removeModels = false;
            bool doRecover = false;
            bool doApplyUpdate = false;
            bool updateWorker = false;
            int waitParentPid = 0;
            string transactionId = "";
            bool doInspectLocks = false;

            // Unified migration / tab CLI options
            string action = "";
            string initialTab = "";
            string migSource = "";
            string migTarget = "";
            string migMode = "copy";
            var migOpts = new MigrationOptions();

            for (int i = 0; i < args.Length; i++)
            {
                string a = args[i];
                if (a == "--headless") headless = true;
                else if (a == "--no-shortcuts") noShortcuts = true;
                else if (a == "--no-launch") noLaunch = true;
                else if (a == "--smoke-ui") smokeUi = true;
                else if (a == "--migrate") action = "migrate";
                else if (a == "--uninstall") doUninstall = true;
                else if (a == "--uninstall-worker") uninstallWorker = true;
                else if (a == "--quiet") quiet = true;
                else if (a == "--remove-models") removeModels = true;
                else if (a == "--recover") doRecover = true;
                else if (a == "--apply-update") doApplyUpdate = true;
                else if (a == "--update-worker") updateWorker = true;
                else if (a == "--wait-parent-pid" && i + 1 < args.Length) int.TryParse(args[++i], out waitParentPid);
                else if (a == "--inspect-locks") doInspectLocks = true;
                else if (a == "--transaction" && i + 1 < args.Length) transactionId = args[++i];
                else if (a == "--action" && i + 1 < args.Length) action = args[++i].ToLowerInvariant();
                else if (a == "--tab" && i + 1 < args.Length) initialTab = args[++i].ToLowerInvariant();
                else if (a == "--capture-png" && i + 1 < args.Length) capturePng = args[++i];
                else if (a == "--ui-backend" && i + 1 < args.Length) uiBackend = args[++i].ToLowerInvariant();
                else if (a == "--step" && i + 1 < args.Length) int.TryParse(args[++i], out initialStep);
                else if (a == "--theme" && i + 1 < args.Length) themeArg = args[++i].ToLowerInvariant();
                else if (a == "--layout" && i + 1 < args.Length) layoutArg = args[++i].ToLowerInvariant();
                else if (a == "--install-mode" && i + 1 < args.Length) { installMode = args[++i].ToLowerInvariant(); explicitInstallMode = true; }
                else if (a == "--packs" && i + 1 < args.Length) packsCsv = args[++i];
                else if (a == "--version" && i + 1 < args.Length) pinnedVersion = args[++i];
                else if (a == "--manifest-base" && i + 1 < args.Length) manifestBase = args[++i];
                else if (a == "--variant" && i + 1 < args.Length) { variant = args[++i].ToLowerInvariant(); explicitVariant = true; }
                else if (a == "--target-dir" && i + 1 < args.Length) { targetDir = args[++i]; explicitTargetDir = true; }
                else if (a == "--wait-pid" && i + 1 < args.Length) int.TryParse(args[++i], out waitPid);
                else if (a == "--route" && i + 1 < args.Length) route = args[++i].ToLowerInvariant();
                else if (a == "--proxy-mode" && i + 1 < args.Length) proxyMode = args[++i].ToLowerInvariant();
                else if (a == "--proxy-url" && i + 1 < args.Length) proxyUrl = args[++i];
                else if (a == "--workers" && i + 1 < args.Length) int.TryParse(args[++i], out workers);
                else if (a == "--chunk-bytes" && i + 1 < args.Length) int.TryParse(args[++i], out chunkBytes);
                else if (a == "--parallel-min" && i + 1 < args.Length) long.TryParse(args[++i], out parallelMin);
                else if (a == "--lang" && i + 1 < args.Length) I18n.CurrentLanguage = args[++i];
                else if (a == "--source" && i + 1 < args.Length) migSource = args[++i];
                else if (a == "--target" && i + 1 < args.Length) migTarget = args[++i];
                else if (a == "--mode" && i + 1 < args.Length)
                {
                    string m = args[++i].ToLowerInvariant();
                    if (m == "user" || m == "portable") { installMode = m; explicitInstallMode = true; }
                    else migMode = m;
                }
                else if (a == "--cleanup-old-app") migOpts.CleanupOldApp = true;
                else if (a == "--skip-config") migOpts.IncludeConfig = false;
                else if (a == "--skip-jobs") migOpts.IncludeJobs = false;
                else if (a == "--skip-presets") migOpts.IncludePresets = false;
                else if (a == "--skip-accounts") migOpts.IncludeAccounts = false;
                else if (a == "--skip-publish") migOpts.IncludePublish = false;
                else if (a == "--skip-optional") migOpts.IncludeOptional = false;
                else if (a == "--skip-models") migOpts.IncludeBaseModels = false;
                else if (a == "--skip-qwen") migOpts.IncludeQwen = false;
            }

            if (waitPid > 0 && !uninstallWorker && !doApplyUpdate) WaitForProcessExit(waitPid, 20000);

            if (doUninstall || uninstallWorker)
            {
                try { Console.OutputEncoding = new System.Text.UTF8Encoding(false); } catch (Exception) { }
                try
                {
                    return UninstallEngine.RunUninstall(explicitTargetDir ? targetDir : "", quiet || headless, removeModels, uninstallWorker, waitPid);
                }
                catch (Exception ex)
                {
                    SetupLog.Error("UNINSTALL", ex.ToString());
                    Console.Error.WriteLine("UNINSTALL_ERROR: " + ex.Message);
                    return 1;
                }
            }

            if (doRecover)
            {
                try { Console.OutputEncoding = new System.Text.UTF8Encoding(false); } catch (Exception) { }
                try
                {
                    RecoverySummary rec = TransactionJournal.RecoverPendingTransactions(targetDir);
                    var ser = new JavaScriptSerializer();
                    Console.WriteLine(ser.Serialize(new Dictionary<string, object>
                    {
                        { "ok", true },
                        { "scanned", rec.TransactionsScanned },
                        { "recovered", rec.TransactionsRecovered },
                        { "ops_rolled_back", rec.OperationsRolledBack },
                        { "recovered_ids", rec.RecoveredIds.ToArray() },
                        { "warnings", rec.Warnings.ToArray() }
                    }));
                    return 0;
                }
                catch (Exception ex)
                {
                    SetupLog.Error("RECOVER", ex.ToString());
                    Console.Error.WriteLine("RECOVER_ERROR: " + ex.Message);
                    return 1;
                }
            }

            if (doApplyUpdate)
            {
                try { Console.OutputEncoding = new System.Text.UTF8Encoding(false); } catch (Exception) { }
                try
                {
                    int rc = UpdateEngine.RunApplyUpdate(
                        explicitTargetDir ? targetDir : "",
                        transactionId,
                        waitPid,
                        waitParentPid,
                        updateWorker,
                        noLaunch);
                    Console.WriteLine("APPLY_UPDATE_OK tx=" + transactionId + " dir=" + (explicitTargetDir ? targetDir : ""));
                    return rc;
                }
                catch (Exception ex)
                {
                    SetupLog.Error("APPLY_UPDATE", ex.ToString());
                    Console.Error.WriteLine("APPLY_UPDATE_ERROR: " + ex.Message);
                    return 1;
                }
            }

            if (doInspectLocks)
            {
                try { Console.OutputEncoding = new System.Text.UTF8Encoding(false); } catch (Exception) { }
                List<BlockingProcessInfo> blockers = RestartManager.InspectTargetDirectory(targetDir);
                var rows = new List<Dictionary<string, object>>();
                foreach (BlockingProcessInfo b in blockers)
                {
                    rows.Add(new Dictionary<string, object>
                    {
                        { "pid", b.Pid }, { "name", b.Name }, { "description", b.Description }, { "is_vwa", b.IsVwaProcess }
                    });
                }
                var ser = new JavaScriptSerializer();
                Console.WriteLine(ser.Serialize(new Dictionary<string, object>
                {
                    { "target_dir", targetDir },
                    { "blockers", rows.ToArray() }
                }));
                return 0;
            }

            bool isMigrateAction = (action == "migrate") || (string.IsNullOrEmpty(action) && !string.IsNullOrEmpty(migSource));

            var selectedPacks = new List<string>();
            if (!string.IsNullOrWhiteSpace(packsCsv))
            {
                foreach (string raw in packsCsv.Split(','))
                    if (!string.IsNullOrWhiteSpace(raw)) selectedPacks.Add(raw.Trim().ToLowerInvariant());
                selectedPacks = InstallLayout.NormalizeSelectedPacks(selectedPacks);
            }

            bool splitLayout = string.Equals(layoutArg, "split", StringComparison.OrdinalIgnoreCase)
                || (!string.Equals(layoutArg, "flat", StringComparison.OrdinalIgnoreCase)
                    && (selectedPacks.Count > 0 || explicitInstallMode));

            if (headless)
            {
                try { Console.OutputEncoding = new System.Text.UTF8Encoding(false); } catch (Exception) { }
                if (isMigrateAction)
                {
                    migOpts.SourceDir = migSource;
                    migOpts.TargetDir = migTarget;
                    migOpts.MoveMode = (migMode == "move");
                    return RunHeadlessMigration(migOpts, !noLaunch);
                }
                if (selectedPacks.Count > 0 && !explicitVariant)
                {
                    variant = selectedPacks.Contains("pack_zh_lyrics") ? "full"
                        : ((selectedPacks.Contains("pack_ai_base") || selectedPacks.Contains("pack_ja_lyrics")) ? "jpn" : "core");
                }
                if (!MigrationRules.KnownVariant(variant))
                {
                    Console.Error.WriteLine("Choose the core, jpn or full edition.");
                    return 2;
                }
                return RunHeadlessInstall(pinnedVersion, manifestBase, variant, explicitVariant, targetDir, route, proxyMode, proxyUrl,
                    workers, chunkBytes, parallelMin, !noShortcuts, !noLaunch, splitLayout, installMode, selectedPacks, layoutArg);
            }

            if (string.IsNullOrEmpty(initialTab))
                initialTab = isMigrateAction ? "migrate" : "install";

            bool useLightTheme = themeArg == "light";
            string effectiveTheme = useLightTheme ? "light" : "dark";

            // UI-1: Official WebView2 Prism Frost Liquid Glass 3-step wizard (unless migration tab or --ui-backend wpf)
            bool wantWebView2 = (initialTab != "migrate") && (uiBackend == "auto" || uiBackend == "webview2");
            if (wantWebView2)
            {
                var ipc = new SetupIpcController(
                    pinnedVersion,
                    manifestBase,
                    explicitTargetDir ? targetDir : WindowsIntegration.DefaultInstallDir(),
                    effectiveTheme,
                    I18n.CurrentLanguage,
                    selectedPacks);

                string wv2Err;
                bool ran = WebViewBootstrap.TryRunWebViewWizard(
                    ipc,
                    capturePng,
                    Math.Max(1, Math.Min(3, initialStep)),
                    effectiveTheme,
                    I18n.CurrentLanguage,
                    out wv2Err);
                if (ran) return 0;

                if (uiBackend == "webview2")
                {
                    Console.Error.WriteLine("WEBVIEW2_UNAVAILABLE: " + wv2Err);
                    return 1;
                }
                SetupLog.Warn("UI", "Falling back to native WPF wizard: " + wv2Err);
            }

            // Native WPF Prism Frost Obsidian Dark fallback (also used for --ui-backend wpf & migration tab)
            var app = new Application();
            SetupLog.AttachWpfDispatcher(app);
            var win = new InstallerWindow(pinnedVersion, manifestBase, initialTab, migSource, migTarget,
                explicitTargetDir ? targetDir : "");
            if (useLightTheme) win.SetThemeDark(false);
            if (smokeUi || !string.IsNullOrEmpty(capturePng))
            {
                win.ContentRendered += delegate
                {
                    if (initialStep >= 1 && initialStep <= 3) win.SetPreviewStep(initialStep);
                    if (!string.IsNullOrEmpty(capturePng)) win.SaveScreenshot(capturePng);
                    Console.WriteLine("SMOKE_UI_LOADED title=" + win.Title + " tab=" + initialTab + " backend=wpf");
                    win.Close();
                };
            }
            app.Run(win);
            return 0;
        }

        private static void WaitForProcessExit(int pid, int timeoutMs)
        {
            try
            {
                using (var proc = System.Diagnostics.Process.GetProcessById(pid))
                {
                    if (!proc.HasExited) proc.WaitForExit(timeoutMs);
                }
            }
            catch (Exception) { }
        }

        private static int RunHeadlessMigration(MigrationOptions opts, bool launch)
        {
            try
            {
                var res = MigrationEngine.ExecuteAsync(opts, delegate (MigrationProgress p)
                {
                    Console.WriteLine(string.Format(CultureInfo.InvariantCulture, "[{0:0.0}%] {1}", p.Percent, p.Message));
                }, CancellationToken.None).GetAwaiter().GetResult();
                if (launch) WindowsIntegration.LaunchVwa(MigrationEngine.NormalizeInstallPath(opts.TargetDir));
                Console.WriteLine(string.Format(CultureInfo.InvariantCulture,
                    "HEADLESS_MIGRATE_OK files={0} skipped={1} bytes={2} config={3} state={4} qwen={5} models={6} missing_delta={7}",
                    res.FilesTransferred, res.FilesSkipped, res.BytesTransferred,
                    res.ConfigMerged, res.StateFilesMigrated, res.QwenWeightsTransferred,
                    res.BaseModelFilesTransferred, res.MissingV4DeltaModels.Count));
                return 0;
            }
            catch (Exception ex)
            {
                SetupLog.Error("MIGRATE", ex.ToString());
                Console.Error.WriteLine("HEADLESS_MIGRATE_ERROR: " + ex.Message);
                return 1;
            }
        }

        private static int RunHeadlessInstall(
            string pinnedVersion, string manifestBase, string variant, bool explicitVariant, string targetDir,
            string route, string proxyMode, string proxyUrl, int workers, int chunkBytes, long parallelMin,
            bool shortcuts, bool launch, bool splitLayout, string installMode, List<string> selectedPacks, string layoutArg)
        {
            try
            {
                using (HttpClient client = DownloadEngine.CreateHttpClient(proxyMode, proxyUrl))
                {
                    ReleaseInfo rel = ReleaseCatalog.FetchReleaseAsync(
                        client, pinnedVersion, route, manifestBase, CancellationToken.None).GetAwaiter().GetResult();
                    PortableVariantPlan plan = rel.Plan(variant);
                    if (plan == null && !explicitVariant)
                    {
                        foreach (string fallback in new[] { "core", "full", "jpn" })
                        {
                            plan = rel.Plan(fallback);
                            if (plan != null) { variant = fallback; break; }
                        }
                    }
                    if (plan == null)
                        throw new InvalidOperationException("Variant '" + variant + "' is not available in v" + rel.Version);

                    splitLayout = !string.Equals(layoutArg, "flat", StringComparison.OrdinalIgnoreCase)
                        && (splitLayout || ReleaseCatalog.UsesSplitLayout(plan));
                    var opts = new InstallOptions
                    {
                        Variant = variant,
                        TargetDir = targetDir,
                        RouteSource = route,
                        ProxyMode = proxyMode,
                        ProxyUrl = proxyUrl,
                        Workers = Math.Max(1, Math.Min(8, workers)),
                        ChunkBytes = chunkBytes,
                        ParallelMinBytes = parallelMin,
                        CreateStartMenu = shortcuts,
                        CreateDesktop = shortcuts,
                        LaunchAfter = launch,
                        ManifestBaseOverride = manifestBase,
                        SplitLayout = splitLayout,
                        InstallMode = installMode,
                        SelectedPacks = selectedPacks != null ? selectedPacks : new List<string>()
                    };
                    DownloadEngine.ExecuteInstallAsync(client, plan, opts, delegate (InstallProgress p)
                    {
                        Console.WriteLine(string.Format(CultureInfo.InvariantCulture,
                            "[stage={0} {1:0.0}%] {2}", p.Stage, p.Percent, p.Message));
                    }, CancellationToken.None).GetAwaiter().GetResult();

                    if (launch) WindowsIntegration.LaunchVwa(targetDir);
                    Console.WriteLine("HEADLESS_INSTALL_OK version=" + rel.Version + " variant=" + variant
                        + " layout=" + (splitLayout ? "split" : "flat") + " dir=" + targetDir);
                    return 0;
                }
            }
            catch (Exception ex)
            {
                SetupLog.Error("INSTALL", ex.ToString());
                Console.Error.WriteLine("HEADLESS_INSTALL_ERROR: " + ex.Message);
                return 1;
            }
        }
    }
}
