using VwaMigration;
using System;
using System.Globalization;
using System.Net.Http;
using System.Threading;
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
            string themeArg = "";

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
                else if (a == "--action" && i + 1 < args.Length) action = args[++i].ToLowerInvariant();
                else if (a == "--tab" && i + 1 < args.Length) initialTab = args[++i].ToLowerInvariant();
                else if (a == "--capture-png" && i + 1 < args.Length) capturePng = args[++i];
                else if (a == "--theme" && i + 1 < args.Length) themeArg = args[++i].ToLowerInvariant();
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
                else if (a == "--mode" && i + 1 < args.Length) migMode = args[++i].ToLowerInvariant();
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

            if (waitPid > 0) WaitForProcessExit(waitPid, 20000);

            bool isMigrateAction = (action == "migrate") || (string.IsNullOrEmpty(action) && !string.IsNullOrEmpty(migSource));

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
                if (!MigrationRules.KnownVariant(variant))
                {
                    Console.Error.WriteLine("Choose the core, jpn or full edition.");
                    return 2;
                }
                return RunHeadlessInstall(pinnedVersion, manifestBase, variant, explicitVariant, targetDir, route, proxyMode, proxyUrl,
                    workers, chunkBytes, parallelMin, !noShortcuts, !noLaunch);
            }

            if (string.IsNullOrEmpty(initialTab))
                initialTab = isMigrateAction ? "migrate" : "install";

            var app = new Application();
            var win = new InstallerWindow(pinnedVersion, manifestBase, initialTab, migSource, migTarget,
                explicitTargetDir ? targetDir : "");
            if (themeArg == "light") win.SetThemeDark(false);
            if (smokeUi || !string.IsNullOrEmpty(capturePng))
            {
                win.ContentRendered += delegate
                {
                    if (!string.IsNullOrEmpty(capturePng)) win.SaveScreenshot(capturePng);
                    Console.WriteLine("SMOKE_UI_LOADED title=" + win.Title + " tab=" + initialTab);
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
                Console.Error.WriteLine("HEADLESS_MIGRATE_ERROR: " + ex.Message);
                return 1;
            }
        }

        private static int RunHeadlessInstall(
            string pinnedVersion, string manifestBase, string variant, bool explicitVariant, string targetDir,
            string route, string proxyMode, string proxyUrl, int workers, int chunkBytes, long parallelMin,
            bool shortcuts, bool launch)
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
                        ManifestBaseOverride = manifestBase
                    };
                    DownloadEngine.ExecuteInstallAsync(client, plan, opts, delegate (InstallProgress p)
                    {
                        Console.WriteLine(string.Format(CultureInfo.InvariantCulture,
                            "[stage={0} {1:0.0}%] {2}", p.Stage, p.Percent, p.Message));
                    }, CancellationToken.None).GetAwaiter().GetResult();

                    if (launch) WindowsIntegration.LaunchVwa(targetDir);
                    Console.WriteLine("HEADLESS_INSTALL_OK version=" + rel.Version + " variant=" + variant + " dir=" + targetDir);
                    return 0;
                }
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("HEADLESS_INSTALL_ERROR: " + ex.Message);
                return 1;
            }
        }
    }
}
