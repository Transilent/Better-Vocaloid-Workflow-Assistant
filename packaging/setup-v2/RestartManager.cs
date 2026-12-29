using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

namespace VwaOnlineInstaller
{
    internal sealed class BlockingProcessInfo
    {
        public int Pid;
        public string Name = "";
        public string Description = "";
        public string ImagePath = "";
        public bool IsVwaProcess;
    }

    internal static class RestartManager
    {
        private const int ERROR_SUCCESS = 0;
        private const int ERROR_MORE_DATA = 234;
        private const int CCH_RM_MAX_APP_NAME = 255;
        private const int CCH_RM_MAX_SVC_NAME = 63;

        [StructLayout(LayoutKind.Sequential)]
        private struct RM_UNIQUE_PROCESS
        {
            public int dwProcessId;
            public System.Runtime.InteropServices.ComTypes.FILETIME ProcessStartTime;
        }

        private enum RM_APP_TYPE
        {
            RmUnknownApp = 0,
            RmMainWindow = 1,
            RmOtherWindow = 2,
            RmService = 3,
            RmExplorer = 4,
            RmConsole = 5,
            RmCritical = 1000
        }

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        private struct RM_PROCESS_INFO
        {
            public RM_UNIQUE_PROCESS Process;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = CCH_RM_MAX_APP_NAME + 1)]
            public string strAppName;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = CCH_RM_MAX_SVC_NAME + 1)]
            public string strServiceShortName;
            public RM_APP_TYPE ApplicationType;
            public uint AppStatus;
            public uint TSSessionId;
            [MarshalAs(UnmanagedType.Bool)]
            public bool bRestartable;
        }

        [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
        private static extern int RmStartSession(out uint pSessionHandle, int dwSessionFlags, string strSessionKey);

        [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
        private static extern int RmRegisterResources(
            uint pSessionHandle,
            uint nFiles,
            string[] rgsFilenames,
            uint nApplications,
            [In] RM_UNIQUE_PROCESS[] rgApplications,
            uint nServices,
            string[] rgsServiceNames);

        [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
        private static extern int RmGetList(
            uint dwSessionHandle,
            out uint pnProcInfoNeeded,
            ref uint pnProcInfo,
            [In, Out] RM_PROCESS_INFO[] rgAffectedApps,
            ref uint lpdwRebootReasons);

        [DllImport("rstrtmgr.dll")]
        private static extern int RmEndSession(uint pSessionHandle);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr OpenProcess(uint dwDesiredAccess, bool bInheritHandle, int dwProcessId);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool QueryFullProcessImageName(IntPtr hProcess, int dwFlags, StringBuilder lpExeName, ref int lpdwSize);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr hObject);

        private static string TryGetImagePath(int pid)
        {
            IntPtr h = IntPtr.Zero;
            try
            {
                h = OpenProcess(0x1000, false, pid);
                if (h == IntPtr.Zero) return "";
                var sb = new StringBuilder(1024);
                int cap = sb.Capacity;
                if (QueryFullProcessImageName(h, 0, sb, ref cap) && cap > 0)
                    return sb.ToString(0, cap);
            }
            catch (Exception) { }
            finally
            {
                if (h != IntPtr.Zero) CloseHandle(h);
            }
            return "";
        }

        private static bool IsVwaOwnedProcess(string name, string imagePath, string targetRoot)
        {
            string lowerName = (name ?? "").ToLowerInvariant();
            if (lowerName == "vwa" || lowerName == "vwa.exe" || lowerName == "bvwa" || lowerName == "bvwa.exe")
                return true;
            if (!string.IsNullOrEmpty(imagePath) && !string.IsNullOrEmpty(targetRoot))
            {
                try
                {
                    string prefix = Path.GetFullPath(DiskPlanner.StripExtendedPrefix(targetRoot)).TrimEnd('\\') + "\\";
                    if (imagePath.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                        return true;
                }
                catch (Exception) { }
            }
            return false;
        }

        public static List<BlockingProcessInfo> FindLockingProcesses(IEnumerable<string> filePaths, string targetRoot)
        {
            var result = new List<BlockingProcessInfo>();
            var files = new List<string>();
            if (filePaths != null)
            {
                foreach (string raw in filePaths)
                {
                    if (string.IsNullOrWhiteSpace(raw)) continue;
                    string clean = DiskPlanner.StripExtendedPrefix(raw);
                    if (File.Exists(clean)) files.Add(clean);
                    if (files.Count >= 64) break;
                }
            }
            if (files.Count == 0) return result;

            int selfPid = Process.GetCurrentProcess().Id;
            uint session = 0;
            string key = Guid.NewGuid().ToString("N");
            int startRc = 0;
            try
            {
                startRc = RmStartSession(out session, 0, key);
                if (startRc != ERROR_SUCCESS)
                {
                    SetupLog.Warn("RM", "RmStartSession failed rc=" + startRc);
                    return result;
                }
                int regRc = RmRegisterResources(session, (uint)files.Count, files.ToArray(), 0, null, 0, null);
                if (regRc != ERROR_SUCCESS)
                {
                    SetupLog.Warn("RM", "RmRegisterResources failed rc=" + regRc);
                    return result;
                }

                uint needed = 0;
                uint count = 0;
                uint reasons = 0;
                int rc = RmGetList(session, out needed, ref count, null, ref reasons);
                RM_PROCESS_INFO[] infos = null;
                int attempts = 0;
                while (rc == ERROR_MORE_DATA && attempts < 4)
                {
                    attempts++;
                    count = needed + 4;
                    infos = new RM_PROCESS_INFO[count];
                    rc = RmGetList(session, out needed, ref count, infos, ref reasons);
                }

                if (rc == ERROR_SUCCESS && infos != null && count > 0)
                {
                    var seenPids = new HashSet<int>();
                    for (int i = 0; i < count; i++)
                    {
                        int pid = infos[i].Process.dwProcessId;
                        if (pid <= 0 || pid == selfPid || !seenPids.Add(pid)) continue;
                        string img = TryGetImagePath(pid);
                        string procName = !string.IsNullOrEmpty(img) ? Path.GetFileName(img) : (infos[i].strAppName ?? ("PID " + pid));
                        result.Add(new BlockingProcessInfo
                        {
                            Pid = pid,
                            Name = procName,
                            Description = infos[i].strAppName ?? procName,
                            ImagePath = img,
                            IsVwaProcess = IsVwaOwnedProcess(procName, img, targetRoot)
                        });
                    }
                }
            }
            catch (Exception ex)
            {
                SetupLog.Warn("RM", "RestartManager query failed: " + ex.Message);
            }
            finally
            {
                if (startRc == ERROR_SUCCESS)
                {
                    try { RmEndSession(session); } catch (Exception) { }
                }
            }
            return result;
        }

        public static List<BlockingProcessInfo> InspectTargetDirectory(string targetDir)
        {
            var found = new List<BlockingProcessInfo>();
            if (string.IsNullOrWhiteSpace(targetDir)) return found;
            string clean = DiskPlanner.StripExtendedPrefix(targetDir);
            if (!Directory.Exists(clean)) return found;

            var sampleFiles = new List<string>();
            string[] priorityRel =
            {
                "VWA.exe", "BVWA.exe", "VWA-Setup.exe", "layout.json", "version.json",
                "cache\\VWA.lock", "cache\\BVWA.lock",
                "data\\cache\\VWA.lock", "data\\cache\\BVWA.lock",
                "app\\version.json", "app\\dependencies\\vocal2midi\\python\\python.exe",
                "dependencies\\vocal2midi\\python\\python.exe"
            };
            foreach (string rel in priorityRel)
            {
                string p = Path.Combine(clean, rel);
                if (File.Exists(p)) sampleFiles.Add(p);
            }

            // Also include up to 32 top-level and immediate child files so locks on custom test files are caught.
            try
            {
                foreach (string f in Directory.GetFiles(clean))
                {
                    if (!sampleFiles.Contains(f)) sampleFiles.Add(f);
                    if (sampleFiles.Count >= 48) break;
                }
                if (sampleFiles.Count < 48)
                {
                    foreach (string sub in Directory.GetDirectories(clean))
                    {
                        string subName = Path.GetFileName(sub);
                        if (string.Equals(subName, "jobs", StringComparison.OrdinalIgnoreCase)) continue;
                        try
                        {
                            foreach (string f in Directory.GetFiles(sub))
                            {
                                if (!sampleFiles.Contains(f)) sampleFiles.Add(f);
                                if (sampleFiles.Count >= 60) break;
                            }
                        }
                        catch (Exception) { }
                        if (sampleFiles.Count >= 60) break;
                    }
                }
            }
            catch (Exception) { }

            found.AddRange(FindLockingProcesses(sampleFiles, clean));
            var seen = new HashSet<int>();
            foreach (BlockingProcessInfo info in found) seen.Add(info.Pid);

            // Complement with processes executing out of targetDir
            int selfPid = Process.GetCurrentProcess().Id;
            string prefix = Path.GetFullPath(clean).TrimEnd('\\') + "\\";
            try
            {
                foreach (Process proc in Process.GetProcesses())
                {
                    try
                    {
                        if (proc.Id == selfPid || seen.Contains(proc.Id)) continue;
                        string img = TryGetImagePath(proc.Id);
                        if (!string.IsNullOrEmpty(img) && img.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                        {
                            seen.Add(proc.Id);
                            found.Add(new BlockingProcessInfo
                            {
                                Pid = proc.Id,
                                Name = Path.GetFileName(img),
                                Description = proc.ProcessName,
                                ImagePath = img,
                                IsVwaProcess = true
                            });
                        }
                    }
                    catch (Exception) { }
                    finally
                    {
                        try { proc.Dispose(); } catch (Exception) { }
                    }
                }
            }
            catch (Exception) { }

            return found;
        }

        /// <summary>
        /// Requests graceful window close ONLY for VWA-owned processes. Never kills Explorer, AV, or DAWs.
        /// </summary>
        public static bool RequestGracefulVwaExit(IEnumerable<BlockingProcessInfo> blockers, int waitMs)
        {
            if (blockers == null) return true;
            var vwaProcs = new List<Process>();
            foreach (BlockingProcessInfo b in blockers)
            {
                if (!b.IsVwaProcess) continue;
                try
                {
                    Process p = Process.GetProcessById(b.Pid);
                    if (!p.HasExited)
                    {
                        SetupLog.Info("RM", "Requesting graceful exit for VWA process " + b.Name + " (PID " + b.Pid + ")");
                        p.CloseMainWindow();
                        vwaProcs.Add(p);
                    }
                    else p.Dispose();
                }
                catch (Exception) { }
            }

            if (vwaProcs.Count == 0) return true;
            var sw = Stopwatch.StartNew();
            bool allExited = false;
            try
            {
                while (sw.ElapsedMilliseconds < waitMs)
                {
                    allExited = true;
                    foreach (Process p in vwaProcs)
                    {
                        try
                        {
                            if (!p.HasExited) allExited = false;
                        }
                        catch (Exception) { }
                    }
                    if (allExited) break;
                    System.Threading.Thread.Sleep(150);
                }
            }
            finally
            {
                foreach (Process p in vwaProcs)
                {
                    try { p.Dispose(); } catch (Exception) { }
                }
            }
            return allExited;
        }

        public static string FormatSummary(List<BlockingProcessInfo> blockers)
        {
            if (blockers == null || blockers.Count == 0) return "";
            var parts = new List<string>();
            for (int i = 0; i < blockers.Count && i < 6; i++)
            {
                BlockingProcessInfo b = blockers[i];
                parts.Add(b.Name + " (PID " + b.Pid + ")");
            }
            return string.Join(", ", parts.ToArray());
        }
    }
}
