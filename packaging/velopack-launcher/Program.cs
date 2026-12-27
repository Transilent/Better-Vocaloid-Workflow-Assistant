using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Windows.Forms;
using Velopack;

namespace VwaLauncher;

internal static class Program
{
    private static readonly JsonSerializerOptions JsonOpts = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        WriteIndented = false,
    };

    [StructLayout(LayoutKind.Sequential)]
    private struct JobLimits
    {
        public long PerProcessUserTimeLimit, PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct ExtendedJobLimits
    {
        public JobLimits BasicLimitInformation;
        public ulong ReadOperationCount, WriteOperationCount, OtherOperationCount;
        public ulong ReadTransferCount, WriteTransferCount, OtherTransferCount;
        public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateJobObject(IntPtr attributes, string? name);

    [DllImport("kernel32.dll")]
    private static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref ExtendedJobLimits limits, uint size);

    [DllImport("kernel32.dll")]
    private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    [DllImport("kernel32.dll")]
    private static extern bool CloseHandle(IntPtr handle);

    private static IntPtr CreateKillOnCloseJob()
    {
        const int JobObjectExtendedLimitInformation = 9;
        const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000;
        const uint JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK = 0x1000;
        var job = CreateJobObject(IntPtr.Zero, null);
        if (job == IntPtr.Zero) return IntPtr.Zero;
        var limits = new ExtendedJobLimits();
        limits.BasicLimitInformation.LimitFlags =
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_SILENT_BREAKAWAY_OK;
        if (SetInformationJobObject(job, JobObjectExtendedLimitInformation, ref limits, (uint)Marshal.SizeOf(limits)))
            return job;
        CloseHandle(job);
        return IntPtr.Zero;
    }

    private static string Quote(string value)
    {
        var output = new StringBuilder("\"");
        int slashes = 0;
        foreach (char c in value)
        {
            if (c == '\\') { slashes++; continue; }
            if (c == '"') { output.Append('\\', slashes * 2 + 1); output.Append(c); }
            else { output.Append('\\', slashes); output.Append(c); }
            slashes = 0;
        }
        output.Append('\\', slashes * 2);
        output.Append('"');
        return output.ToString();
    }

    private static void WriteJsonLine(object payload)
    {
        Console.Out.WriteLine(JsonSerializer.Serialize(payload, JsonOpts));
        Console.Out.Flush();
    }

    [STAThread]
    private static int Main(string[] args)
    {
        // Mandatory Velopack hook: handles install/update/uninstall lifecycle synchronously.
        // Disable auto-apply during internal --vwa-update-* CLI calls so background queries
        // never race a running desktop session.
        bool isUpdaterCli = args.Length > 0 && args[0].StartsWith("--vwa-update-", StringComparison.Ordinal);
        VelopackApp.Build()
            .SetAutoApplyOnStartup(!isUpdaterCli)
            .Run();

        var layout = LauncherLayout.Resolve();

        if (isUpdaterCli)
        {
            return RunUpdaterCli(args, layout);
        }

        return LaunchPythonDesktop(args, layout);
    }

    private static int RunUpdaterCli(string[] args, LayoutPaths layout)
    {
        var cmd = args[0];
        var (cfgProxyMode, cfgProxyUrl, cfgSource, cfgChannel) = LauncherLayout.ReadUserNetworkConfig(layout);

        string channel = cfgChannel;
        string source = cfgSource;
        string proxyMode = cfgProxyMode;
        string proxyUrl = cfgProxyUrl;
        bool noRestart = false;
        bool requireImmutableModelScope = false;
        var feedBases = new List<string>();

        for (int i = 1; i < args.Length; i++)
        {
            var a = args[i];
            if (a == "--channel" && i + 1 < args.Length) channel = args[++i].Trim().ToLowerInvariant();
            else if (a == "--source" && i + 1 < args.Length) source = args[++i].Trim().ToLowerInvariant();
            else if (a == "--proxy-mode" && i + 1 < args.Length) proxyMode = args[++i].Trim().ToLowerInvariant();
            else if (a == "--proxy-url" && i + 1 < args.Length) proxyUrl = args[++i].Trim();
            else if (a == "--feed-base" && i + 1 < args.Length) feedBases.Add(args[++i].Trim());
            else if (a == "--no-restart") noRestart = true;
            else if (a == "--require-immutable-modelscope") requireImmutableModelScope = true;
        }
        channel = channel is "beta" or "prerelease" ? "beta" : "stable";

        try
        {
            if (cmd == "--vwa-update-info")
            {
                var probeMgr = new UpdateManager(
                    new ModelScopeMirrorUpdateSource(ModelScopeMirrorUpdateSource.DefaultFeedBases(channel, source), proxyMode, proxyUrl),
                    new UpdateOptions { ExplicitChannel = channel, AllowVersionDowngrade = false });
                WriteJsonLine(new
                {
                    ok = true,
                    isInstalled = probeMgr.IsInstalled,
                    isPortable = probeMgr.IsPortable,
                    appId = probeMgr.AppId ?? "VWA",
                    currentVersion = probeMgr.CurrentVersion?.ToString() ?? LauncherLayout.ReadBundledVersion(layout.AppRoot),
                    channel,
                    mode = layout.Mode,
                    appRoot = layout.AppRoot,
                    dataRoot = layout.DataRoot,
                    componentsRoot = layout.ComponentsRoot,
                    defaultJobsRoot = layout.DefaultJobsRoot,
                });
                return 0;
            }

            var bases = feedBases.Count > 0
                ? feedBases
                : ModelScopeMirrorUpdateSource.DefaultFeedBases(channel, source).ToList();

            using var mirror = new ModelScopeMirrorUpdateSource(
                bases,
                proxyMode,
                proxyUrl,
                allowLoopbackFeeds: feedBases.Count > 0,
                requireImmutableModelScopeAssets: requireImmutableModelScope);
            var mgr = new UpdateManager(mirror, new UpdateOptions
            {
                ExplicitChannel = channel,
                AllowVersionDowngrade = false,
            });

            if (!mgr.IsInstalled)
            {
                WriteJsonLine(new
                {
                    ok = false,
                    error = "not_velopack_installed",
                    message = "当前运行环境不是 Velopack 安装或便携版，请使用开发模式或完整安装包。",
                    mode = layout.Mode,
                });
                return 2;
            }

            if (cmd == "--vwa-update-check")
            {
                var info = mgr.CheckForUpdatesAsync().GetAwaiter().GetResult();
                var currentVer = mgr.CurrentVersion?.ToString() ?? LauncherLayout.ReadBundledVersion(layout.AppRoot);
                if (info is null)
                {
                    WriteJsonLine(new
                    {
                        ok = true,
                        available = false,
                        currentVersion = currentVer,
                        targetVersion = currentVer,
                        channel,
                        sourceBase = mirror.LastSuccessfulBase,
                        routeTrace = mirror.RouteTrace,
                    });
                    return 0;
                }

                var isDelta = info.DeltasToTarget.Length > 0;
                long downloadBytes = isDelta
                    ? info.DeltasToTarget.Sum(d => d.Size)
                    : info.TargetFullRelease.Size;

                WriteJsonLine(new
                {
                    ok = true,
                    available = true,
                    currentVersion = currentVer,
                    targetVersion = info.TargetFullRelease.Version.ToString(),
                    channel,
                    isDelta,
                    deltaCount = info.DeltasToTarget.Length,
                    downloadBytes,
                    fullBytes = info.TargetFullRelease.Size,
                    notes = info.TargetFullRelease.NotesMarkdown ?? string.Empty,
                    sourceBase = mirror.LastSuccessfulBase,
                    routeTrace = mirror.RouteTrace,
                });
                return 0;
            }

            if (cmd == "--vwa-update-download")
            {
                var info = mgr.CheckForUpdatesAsync().GetAwaiter().GetResult();
                if (info is null)
                {
                    WriteJsonLine(new { @event = "current", ok = true, message = "当前已是最新版本。" });
                    return 0;
                }

                var isDelta = info.DeltasToTarget.Length > 0;
                long expectedBytes = isDelta
                    ? info.DeltasToTarget.Sum(d => d.Size)
                    : info.TargetFullRelease.Size;
                int lastReported = -1;

                mgr.DownloadUpdatesAsync(info, pct =>
                {
                    if (pct != lastReported)
                    {
                        lastReported = pct;
                        WriteJsonLine(new
                        {
                            @event = "progress",
                            percent = pct,
                            done = expectedBytes > 0 ? (long)(expectedBytes * (pct / 100.0)) : 0L,
                            total = expectedBytes,
                        });
                    }
                }).GetAwaiter().GetResult();

                WriteJsonLine(new
                {
                    @event = "ready",
                    ok = true,
                    version = info.TargetFullRelease.Version.ToString(),
                    channel,
                    isDelta,
                    downloadedBytes = mirror.LastDownloadedBytes,
                    downloadedFile = mirror.LastDownloadedFile,
                    sourceBase = mirror.LastSuccessfulBase,
                    routeTrace = mirror.RouteTrace,
                });
                return 0;
            }

            if (cmd == "--vwa-update-apply")
            {
                var pending = mgr.UpdatePendingRestart;
                if (pending is null)
                {
                    var info = mgr.CheckForUpdatesAsync().GetAwaiter().GetResult();
                    if (info is null)
                    {
                        WriteJsonLine(new { ok = false, error = "no_pending_update", message = "没有待安装的更新。" });
                        return 3;
                    }
                    mgr.DownloadUpdatesAsync(info).GetAwaiter().GetResult();
                    pending = info.TargetFullRelease;
                }

                WriteJsonLine(new
                {
                    @event = "applying",
                    ok = true,
                    version = pending.Version.ToString(),
                    restart = !noRestart,
                });
                mgr.WaitExitThenApplyUpdates(pending, silent: true, restart: !noRestart);
                return 0;
            }

            WriteJsonLine(new { ok = false, error = "unknown_command", command = cmd });
            return 1;
        }
        catch (Exception ex)
        {
            WriteJsonLine(new
            {
                ok = false,
                error = ex.GetType().Name,
                message = ex.Message,
            });
            return 1;
        }
    }

    private static int LaunchPythonDesktop(string[] args, LayoutPaths layout)
    {
        string root = layout.AppRoot;
        bool diagnostic = Array.Exists(args, a => a is "--check" or "--smoke-test");

        try
        {
            // Support legacy BVWA.exe shortcut alias forwarding.
            if (string.Equals(Path.GetFileName(Environment.ProcessPath), "BVWA.exe", StringComparison.OrdinalIgnoreCase))
            {
                string canonical = Path.Combine(root, "VWA.exe");
                if (!File.Exists(canonical))
                    throw new FileNotFoundException("缺少 VWA.exe，请修复安装。", canonical);
                var forwarded = new StringBuilder();
                foreach (string arg in args) { forwarded.Append(Quote(arg)).Append(' '); }
                Environment.SetEnvironmentVariable("VWA_COMPAT_LAUNCHER_PID", Environment.ProcessId.ToString());
                var redirect = new ProcessStartInfo(canonical, forwarded.ToString())
                {
                    WorkingDirectory = root,
                    UseShellExecute = false,
                    CreateNoWindow = true,
                };
                using var child = Process.Start(redirect);
                if (diagnostic && child is not null)
                {
                    child.WaitForExit();
                    return child.ExitCode;
                }
                return 0;
            }

            if (SplashSession.Preview(root, layout.DataRoot, args)) return 0;
            string python = Path.Combine(root, "dependencies", "vocal2midi", "python", "pythonw.exe");
            if (!File.Exists(python))
            {
                string fallbackPython = Path.Combine(root, "dependencies", "vocal2midi", "python", "python.exe");
                if (File.Exists(fallbackPython))
                    python = fallbackPython;
                else
                    throw new FileNotFoundException(
                        "缺少运行库。请下载并解压完整便携包或重新运行安装程序，保留 dependencies 文件夹。\n\n" +
                        "The portable runtime is missing. Extract the complete package or re-run Setup.");
            }

            Directory.CreateDirectory(layout.DataRoot);
            string bytecodeCache = Path.Combine(layout.DataRoot, "cache", "pycache");
            Directory.CreateDirectory(bytecodeCache);

            var arguments = new StringBuilder(diagnostic ? "-B -u " : "-u ");
            arguments.Append("-X ").Append(Quote("pycache_prefix=" + bytecodeCache)).Append(' ');
            arguments.Append(Quote(Path.Combine(root, "src", "launch.py")));
            arguments.Append(" --desktop");
            foreach (string arg in args)
                arguments.Append(' ').Append(Quote(arg));

            var start = new ProcessStartInfo(python, arguments.ToString())
            {
                WorkingDirectory = root,
                UseShellExecute = false,
                CreateNoWindow = true,
            };

            Environment.SetEnvironmentVariable("PYTHONUTF8", "1");
            Environment.SetEnvironmentVariable("PYTHONPYCACHEPREFIX", bytecodeCache);
            Environment.SetEnvironmentVariable("PYTHONNOUSERSITE", "1");
            Environment.SetEnvironmentVariable("VWA_DATA_DIR", layout.DataRoot);
            Environment.SetEnvironmentVariable("VWA_COMPONENTS_DIR", layout.ComponentsRoot);
            Environment.SetEnvironmentVariable("VWA_JOBS_DIR", layout.DefaultJobsRoot);
            Environment.SetEnvironmentVariable("VWA_VELOPACK_MODE", layout.Mode);
            if (!diagnostic)
                Environment.SetEnvironmentVariable("VWA_COMPAT_LAUNCHER_PID", null);
            Environment.SetEnvironmentVariable("VWA_LAUNCHER_PID", Environment.ProcessId.ToString());
            Environment.SetEnvironmentVariable("BVWA_LAUNCHER_PID", Environment.ProcessId.ToString());

            IntPtr job = CreateKillOnCloseJob();
            try
            {
                using var splash = SplashSession.Start(root, layout.DataRoot, args);
                using var process = Process.Start(start)
                    ?? throw new InvalidOperationException("无法启动 Python 桌面进程。");
                if (job != IntPtr.Zero)
                {
                    try { AssignProcessToJobObject(job, process.Handle); }
                    catch (InvalidOperationException) { if (!process.HasExited) throw; }
                }
                process.WaitForExit();
                splash?.Finish();
                if (process.ExitCode != 0 && process.ExitCode != 2 && !diagnostic)
                {
                    MessageBox.Show(
                        $"助手未能正常启动或已异常退出。请查看 {Path.Combine(layout.DataRoot, "launcher.log")}，或运行 tools\\Start-Diagnostics.bat。\n\nSee launcher.log for details.",
                        "术力口工作流助手",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
                }
                return process.ExitCode == 2 ? 0 : process.ExitCode;
            }
            finally
            {
                if (job != IntPtr.Zero) CloseHandle(job);
            }
        }
        catch (Exception error)
        {
            try
            {
                Directory.CreateDirectory(layout.DataRoot);
                File.AppendAllText(
                    Path.Combine(layout.DataRoot, "launcher.log"),
                    $"[{DateTimeOffset.Now:O}] {error}{Environment.NewLine}",
                    Encoding.UTF8);
            }
            catch { }

            if (!diagnostic && !Array.Exists(args, a => a == "--splash-preview-capture"))
                MessageBox.Show(error.Message, "术力口工作流助手", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
