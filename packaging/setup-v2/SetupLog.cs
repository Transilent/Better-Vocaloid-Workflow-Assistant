using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading.Tasks;

namespace VwaOnlineInstaller
{
    internal static class SetupLog
    {
        private static readonly object Gate = new object();
        private static readonly Queue<string> Ring = new Queue<string>(420);
        private const int MaxRingLines = 400;
        private const int MaxRetainedLogs = 10;
        private static string _logPath = "";
        private static bool _initialized;

        public static event Action<string> LineAppended;

        public static string LogFilePath
        {
            get { lock (Gate) { return _logPath; } }
        }

        public static void Initialize()
        {
            lock (Gate)
            {
                if (_initialized) return;
                _initialized = true;
                try
                {
                    string baseDir = Environment.GetEnvironmentVariable("VWA_SETUP_LOG_DIR");
                    if (string.IsNullOrWhiteSpace(baseDir))
                    {
                        string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                        baseDir = Path.Combine(localApp, "VWA", "logs");
                    }
                    Directory.CreateDirectory(baseDir);
                    PruneOldLogs(baseDir);
                    string stamp = DateTime.Now.ToString("yyyyMMdd-HHmmss", CultureInfo.InvariantCulture);
                    int pid = System.Diagnostics.Process.GetCurrentProcess().Id;
                    _logPath = Path.Combine(baseDir, "setup-" + stamp + "-" + pid + ".log");
                }
                catch (Exception)
                {
                    _logPath = "";
                }
            }

            try
            {
                AppDomain.CurrentDomain.UnhandledException += delegate (object sender, UnhandledExceptionEventArgs e)
                {
                    Exception ex = e.ExceptionObject as Exception;
                    Error("UNHANDLED_EXCEPTION", ex != null ? ex.ToString() : Convert.ToString(e.ExceptionObject));
                };
                TaskScheduler.UnobservedTaskException += delegate (object sender, UnobservedTaskExceptionEventArgs e)
                {
                    Warn("UNOBSERVED_TASK", e.Exception != null ? e.Exception.ToString() : "unknown");
                    e.SetObserved();
                };
            }
            catch (Exception) { }

            Info("INIT", "VWA-Setup started; pid=" + System.Diagnostics.Process.GetCurrentProcess().Id
                + " os=" + Environment.OSVersion.VersionString);
        }

        public static void AttachWpfDispatcher(System.Windows.Application app)
        {
            if (app == null) return;
            app.DispatcherUnhandledException += delegate (object sender, System.Windows.Threading.DispatcherUnhandledExceptionEventArgs e)
            {
                Error("WPF_DISPATCHER_EXCEPTION", e.Exception != null ? e.Exception.ToString() : "unknown");
            };
        }

        private static void PruneOldLogs(string dir)
        {
            try
            {
                string[] files = Directory.GetFiles(dir, "setup-*.log");
                if (files.Length < MaxRetainedLogs) return;
                Array.Sort(files, delegate (string a, string b)
                {
                    return DateTime.Compare(File.GetLastWriteTimeUtc(b), File.GetLastWriteTimeUtc(a));
                });
                for (int i = MaxRetainedLogs - 1; i < files.Length; i++)
                {
                    try { File.Delete(files[i]); } catch (Exception) { }
                }
            }
            catch (Exception) { }
        }

        public static void Info(string area, string message) { Write("INFO", area, message); }
        public static void Warn(string area, string message) { Write("WARN", area, message); }
        public static void Error(string area, string message) { Write("ERROR", area, message); }

        public static void HttpRouteFailure(string route, int statusCode, string detail)
        {
            Warn("HTTP", "route=" + (route ?? "") + " status=" + statusCode + " detail=" + (detail ?? ""));
        }

        private static void Write(string level, string area, string message)
        {
            string line = string.Format(
                CultureInfo.InvariantCulture,
                "[{0}] [{1}] [{2}] {3}",
                DateTime.Now.ToString("HH:mm:ss.fff", CultureInfo.InvariantCulture),
                level,
                area ?? "SETUP",
                (message ?? "").Replace("\r\n", " | ").Replace("\n", " | "));

            Action<string> handler = null;
            lock (Gate)
            {
                if (Ring.Count >= MaxRingLines) Ring.Dequeue();
                Ring.Enqueue(line);
                if (!string.IsNullOrEmpty(_logPath))
                {
                    try
                    {
                        File.AppendAllText(_logPath, line + "\n", new UTF8Encoding(false));
                    }
                    catch (Exception) { }
                }
                handler = LineAppended;
            }
            if (handler != null)
            {
                try { handler(line); } catch (Exception) { }
            }
        }

        public static string[] GetRecentLines()
        {
            lock (Gate)
            {
                return Ring.ToArray();
            }
        }

        public static string GetRecentText()
        {
            return string.Join("\n", GetRecentLines());
        }
    }
}
