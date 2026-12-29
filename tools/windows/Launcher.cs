using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

[assembly: AssemblyTitle("Vocaloid Workflow Assistant")]
[assembly: AssemblyDescription("Portable desktop launcher")]
[assembly: AssemblyVersion("__VWA_ASSEMBLY_VERSION__")]
[assembly: AssemblyFileVersion("__VWA_ASSEMBLY_VERSION__")]
[assembly: AssemblyInformationalVersion("__VWA_INFORMATIONAL_VERSION__")]

internal static class Launcher
{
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
    private static extern IntPtr CreateJobObject(IntPtr attributes, string name);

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
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        if (job == IntPtr.Zero)
            return IntPtr.Zero;
        var limits = new ExtendedJobLimits();
        // The updater and migrator must outlive the desktop process and launcher.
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

    [STAThread]
    private static int Main(string[] args)
    {
        string root = AppDomain.CurrentDomain.BaseDirectory;
        string data = null;
        bool diagnostic = Array.Exists(args, a => a == "--check" || a == "--smoke-test");
        try
        {
            // Only upgraded installs retain a hidden alias for existing shortcuts.
            if (String.Equals(Path.GetFileName(Application.ExecutablePath), "BVWA.exe", StringComparison.OrdinalIgnoreCase))
            {
                string canonical = Path.Combine(root, "VWA.exe");
                if (!File.Exists(canonical)) throw new FileNotFoundException("缺少 VWA.exe，请修复安装。", canonical);
                var forwarded = new StringBuilder();
                foreach (string arg in args) { forwarded.Append(Quote(arg)); forwarded.Append(' '); }
                Environment.SetEnvironmentVariable("VWA_COMPAT_LAUNCHER_PID", Process.GetCurrentProcess().Id.ToString());
                var redirect = new ProcessStartInfo(canonical, forwarded.ToString());
                redirect.WorkingDirectory = root; redirect.UseShellExecute = false; redirect.CreateNoWindow = true;
                using (var child = Process.Start(redirect))
                {
                    if (diagnostic) { child.WaitForExit(); return child.ExitCode; }
                }
                return 0;
            }
            var layout = InstallLayout.Read(root);
            string configured = Environment.GetEnvironmentVariable("VWA_DATA_DIR")
                ?? Environment.GetEnvironmentVariable("BVWA_DATA_DIR");
            data = String.IsNullOrWhiteSpace(configured)
                ? (layout == null ? root : Path.Combine(root, layout.Data)) : Path.GetFullPath(configured);
            if (layout != null) root = Path.Combine(root, layout.App);
            Directory.CreateDirectory(data);
            if (SplashSession.Preview(root, data, args)) return 0;
            string python = Path.Combine(root, "dependencies", "vocal2midi", "python", "pythonw.exe");
            if (!File.Exists(python))
                throw new FileNotFoundException("缺少运行库。请下载并解压完整便携包，保留 dependencies 文件夹。\n\nThe portable runtime is missing. Extract the complete package, including dependencies.");
            if (File.Exists(Path.Combine(data, "cache", "runtime-install-in-progress")))
                throw new InvalidOperationException("此目录的运行库不完整。请另行解压完整的 Qt Quick 便携包。\n\nThe runtime in this folder is incomplete. Extract a complete Qt Quick portable package to a separate folder.");
            var arguments = new StringBuilder(diagnostic ? "-B -u " : "-u ");
            string bytecodeCache = Path.Combine(data, "cache", "pycache");
            // The embeddable Python runtime can ignore environment variables.
            arguments.Append("-X ").Append(Quote("pycache_prefix=" + bytecodeCache)).Append(' ');
            arguments.Append(Quote(Path.Combine(root, "src", "launch.py")));
            arguments.Append(" --desktop");
            foreach (string arg in args) { arguments.Append(' '); arguments.Append(Quote(arg)); }
            var start = new ProcessStartInfo(python, arguments.ToString());
            start.WorkingDirectory = root;
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            // Inherit the process environment directly. Some hosts expose both
            // Path and PATH; Framework's case-insensitive environment dictionary
            // rejects that pair when EnvironmentVariables is first accessed.
            Environment.SetEnvironmentVariable("PYTHONUTF8", "1");
            Environment.SetEnvironmentVariable("PYTHONPYCACHEPREFIX", bytecodeCache);
            Environment.SetEnvironmentVariable("PYTHONNOUSERSITE", "1");
            if (!diagnostic) Environment.SetEnvironmentVariable("VWA_COMPAT_LAUNCHER_PID", null);
            Environment.SetEnvironmentVariable("VWA_LAUNCHER_PID", Process.GetCurrentProcess().Id.ToString());
            Environment.SetEnvironmentVariable("BVWA_LAUNCHER_PID", Process.GetCurrentProcess().Id.ToString());
            IntPtr job = CreateKillOnCloseJob();
            try
            {
                using (var splash = SplashSession.Start(root, data, args))
                using (var process = Process.Start(start))
                {
                    // An enclosing job on older Windows may disallow nested jobs.
                    if (job != IntPtr.Zero)
                    {
                        try { AssignProcessToJobObject(job, process.Handle); }
                        catch (InvalidOperationException) { if (!process.HasExited) throw; }
                    }
                    process.WaitForExit();
                    if (splash != null) splash.Finish();
                    // Exit code 2 means an existing instance was activated via local IPC.
                    if (process.ExitCode != 0 && process.ExitCode != 2 && !diagnostic)
                        MessageBox.Show("助手未能正常启动或已异常退出。请查看 launcher.log，或运行 tools\\Start-Diagnostics.bat。\n\nSee launcher.log for details.", "术力口工作流助手", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return process.ExitCode == 2 ? 0 : process.ExitCode;
                }
            }
            finally { if (job != IntPtr.Zero) CloseHandle(job); }
        }
        catch (Exception error)
        {
            try { File.AppendAllText(Path.Combine(data ?? root, "launcher.log"), error.ToString() + Environment.NewLine, Encoding.UTF8); }
            catch { }
            if (!diagnostic && !Array.Exists(args, a => a == "--splash-preview-capture"))
                MessageBox.Show(error.Message, "术力口工作流助手", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
