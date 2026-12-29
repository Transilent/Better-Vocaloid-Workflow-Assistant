using System;
using VwaMigration;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Web.Script.Serialization;

namespace VwaOnlineInstaller
{
    internal sealed class InstallProbe
    {
        public bool Exists;
        public bool HasLauncher;
        public bool HasConfigOrJobs;
        public string Version = "";
        public string Variant = "";
        public bool HasAllQwen;
    }

    internal sealed class CategoryStats
    {
        public string Key;
        public int FileCount;
        public long TotalBytes;
        public bool AlreadyInTarget;
    }

    internal sealed class ScanSummary
    {
        public InstallProbe SourceInfo = new InstallProbe();
        public InstallProbe TargetInfo = new InstallProbe();
        public Dictionary<string, CategoryStats> Categories = new Dictionary<string, CategoryStats>();
    }

    internal sealed class MigrationOptions
    {
        public string SourceDir = "";
        public string TargetDir = "";
        public bool MoveMode;
        public bool CleanupOldApp;
        public bool IncludeConfig = true;
        public bool IncludeJobs = true;
        public bool IncludePresets = true;
        public bool IncludeAccounts = true;
        public bool IncludePublish = true;
        public bool IncludeOptional = true;
        public bool IncludeBaseModels = true;
        public bool IncludeQwen = true;
    }

    internal sealed class MigrationProgress
    {
        public int DoneFiles;
        public int TotalFiles;
        public long DoneBytes;
        public long TotalBytes;
        public double Percent;
        public double SpeedBps;
        public string Message = "";
    }

    internal sealed class MigrationResult
    {
        public int FilesTransferred;
        public int FilesSkipped;
        public long BytesTransferred;
        public bool ConfigMerged;
        public int StateFilesMigrated;
        public int BaseModelFilesTransferred;
        public int QwenWeightsTransferred;
        public bool CleanedOldApp;
        public List<string> MissingV4DeltaModels = new List<string>();
        public string ReceiptPath = "";
    }

    internal static class MigrationEngine
    {
        public static readonly string[] QwenWeightFiles = MigrationRules.QwenWeightFiles;
        public static readonly string[] QwenRuntimeFiles = MigrationRules.QwenRuntimeFiles;
        public static readonly string[] BaseModelDirectories = MigrationRules.BaseModelDirectories;
        public static readonly string[] V4DeltaModelDirectories = MigrationRules.V4DeltaModelDirectories;
        public static readonly string[] UserStateJsonFiles = MigrationRules.UserStateJsonFiles;

        internal sealed class IncompleteRollbackException : IOException
        {
            public IncompleteRollbackException(string message, Exception inner) : base(message, inner) { }
        }

        private static readonly string[] V4ConfigSections = { "general", "hardware", "network_storage", "updates" };

        internal static bool IsPreV4Config(Dictionary<string, object> cfg)
        {
            if (cfg == null) return false;
            object rawSchema;
            if (cfg.TryGetValue("schema_version", out rawSchema) && rawSchema != null)
            {
                try
                {
                    int version = Convert.ToInt32(rawSchema, CultureInfo.InvariantCulture);
                    if (version >= 4) return false;
                    return true;
                }
                catch (Exception) { }
            }
            foreach (string section in V4ConfigSections)
            {
                object val;
                if (cfg.TryGetValue(section, out val) && val is Dictionary<string, object>)
                    return false;
            }
            return true;
        }

        public static string LongPath(string p)
        {
            if (string.IsNullOrEmpty(p)) return p;
            if (p.StartsWith("\\\\?\\", StringComparison.Ordinal)) return p;
            string full = Path.GetFullPath(p);
            if (full.StartsWith("\\\\?\\", StringComparison.Ordinal)) return full;
            if (full.Length < 240) return full;
            if (full.StartsWith("\\\\", StringComparison.Ordinal)) return "\\\\?\\UNC\\" + full.Substring(2);
            return "\\\\?\\" + full;
        }

        public static string ExtendedPath(string p)
        {
            if (string.IsNullOrEmpty(p)) return p;
            if (p.StartsWith("\\\\?\\", StringComparison.Ordinal)) return p;
            string full = Path.GetFullPath(p);
            if (full.StartsWith("\\\\?\\", StringComparison.Ordinal)) return full;
            if (full.StartsWith("\\\\", StringComparison.Ordinal)) return "\\\\?\\UNC\\" + full.Substring(2);
            return "\\\\?\\" + full;
        }

        /// <summary>
        /// Move a file or directory safely on .NET Framework 4.8 even when only one endpoint crosses the
        /// 240-char LongPath threshold (otherwise Directory.Move/File.Move throws "identical roots" when
        /// comparing \\?\D:\... against D:\...).
        /// </summary>
        public static void MovePath(string src, string dst, bool isDirectory)
        {
            string s = LongPath(src);
            string d = LongPath(dst);
            bool sExt = s.StartsWith("\\\\?\\", StringComparison.Ordinal);
            bool dExt = d.StartsWith("\\\\?\\", StringComparison.Ordinal);
            if (sExt != dExt)
            {
                s = ExtendedPath(s);
                d = ExtendedPath(d);
            }
            if (isDirectory) Directory.Move(s, d);
            else File.Move(s, d);
        }

        public static void ReplaceOrMoveFile(string src, string dst, string backup = null)
        {
            string s = LongPath(src);
            string d = LongPath(dst);
            string b = string.IsNullOrEmpty(backup) ? null : LongPath(backup);
            bool anyExt = s.StartsWith("\\\\?\\", StringComparison.Ordinal)
                || d.StartsWith("\\\\?\\", StringComparison.Ordinal)
                || (b != null && b.StartsWith("\\\\?\\", StringComparison.Ordinal));
            if (anyExt)
            {
                s = ExtendedPath(s);
                d = ExtendedPath(d);
                if (b != null) b = ExtendedPath(b);
            }
            if (File.Exists(d)) File.Replace(s, d, b);
            else File.Move(s, d);
        }

        public static string NormalizeInstallPath(string raw)
        {
            string value = (raw ?? "").Trim();
            // Explorer's Copy as path adds a matching pair of double quotes.
            if (value.Length >= 2 && value[0] == '"' && value[value.Length - 1] == '"')
                value = value.Substring(1, value.Length - 2);
            if (string.IsNullOrWhiteSpace(value) || value.IndexOf('"') >= 0)
                throw new ArgumentException("Invalid migration folder.");
            return Path.GetFullPath(value);
        }

        private static string ValidatedInstallPath(string raw, string error)
        {
            try { return NormalizeInstallPath(raw); }
            catch (ArgumentException ex) { throw new ArgumentException(I18n.T(error), ex); }
            catch (NotSupportedException ex) { throw new ArgumentException(I18n.T(error), ex); }
            catch (PathTooLongException ex) { throw new ArgumentException(I18n.T(error), ex); }
        }

        public static InstallProbe InspectInstall(string dir)
        {
            var probe = new InstallProbe();
            if (string.IsNullOrEmpty(dir)) return probe;
            try
            {
                string full = NormalizeInstallPath(dir);
                if (!Directory.Exists(full)) return probe;
                probe.Exists = true;
                probe.HasLauncher = File.Exists(Path.Combine(full, "VWA.exe")) || File.Exists(Path.Combine(full, "BVWA.exe"));
                probe.HasConfigOrJobs = File.Exists(Path.Combine(full, MigrationRules.ConfigFile))
                    || Directory.Exists(Path.Combine(full, MigrationRules.Jobs))
                    || Directory.Exists(Path.Combine(full, MigrationRules.Presets))
                    || Directory.Exists(Path.Combine(full, MigrationRules.Optional));

                string verPath = Path.Combine(full, MigrationRules.VersionFile);
                if (File.Exists(verPath))
                {
                    var ser = new JavaScriptSerializer();
                    var doc = ser.DeserializeObject(File.ReadAllText(verPath, Encoding.UTF8).TrimStart('\uFEFF')) as Dictionary<string, object>;
                    object v;
                    if (doc != null && doc.TryGetValue(MigrationRules.VersionKey, out v) && v != null)
                        probe.Version = Convert.ToString(v, CultureInfo.InvariantCulture) ?? "";
                }

                int qwenCount = 0;
                foreach (string rel in QwenWeightFiles)
                {
                    if (File.Exists(Path.Combine(full, rel))) qwenCount++;
                }
                probe.HasAllQwen = (qwenCount == QwenWeightFiles.Length);
                if (probe.HasLauncher || !string.IsNullOrEmpty(probe.Version))
                {
                    probe.Variant = MigrationRules.InstalledVariant(full);
                    if (string.IsNullOrEmpty(probe.Variant))
                        probe.Variant = probe.HasAllQwen ? "full" : "jpn";
                }
            }
            catch (Exception) { }
            return probe;
        }

        internal static bool IsRecognizedUpgradeRoot(string root)
        {
            if (string.IsNullOrWhiteSpace(root)) return false;
            try
            {
                string full = NormalizeInstallPath(root);
                InstallProbe probe = InspectInstall(full);
                return probe.Exists && (probe.HasLauncher || !string.IsNullOrWhiteSpace(probe.Version));
            }
            catch (Exception) { return false; }
        }

        internal static string FindNestedInstallHint(string root, int maxDepth = 2)
        {
            if (string.IsNullOrWhiteSpace(root) || maxDepth <= 0) return "";
            try
            {
                string full = NormalizeInstallPath(root);
                if (!Directory.Exists(LongPath(full)) || IsReparsePoint(full)) return "";
                return FindNestedInstallHintCore(full, maxDepth);
            }
            catch (Exception) { return ""; }
        }

        private static string FindNestedInstallHintCore(string dir, int depthRemaining)
        {
            if (depthRemaining <= 0) return "";
            string[] children;
            try { children = Directory.GetDirectories(LongPath(dir)); }
            catch (Exception) { return ""; }
            foreach (string childLong in children)
            {
                string child = childLong.StartsWith("\\\\?\\", StringComparison.Ordinal) ? childLong.Substring(4) : childLong;
                if (IsReparsePoint(child)) continue;
                if (IsRecognizedUpgradeRoot(child)) return child;
                if (depthRemaining > 1)
                {
                    string deeper = FindNestedInstallHintCore(child, depthRemaining - 1);
                    if (!string.IsNullOrEmpty(deeper)) return deeper;
                }
            }
            return "";
        }

        /// <summary>
        /// Non-empty folders may only be replaced in place when their own top level is a VWA root.
        /// A parent folder that merely contains an older install (or unrelated files) must never be
        /// treated as an upgrade target: the whole-root swap would move that folder into backup and
        /// leave its contents outside the fixed user-data whitelist.
        /// </summary>
        internal static void RequireRecognizedUpgradeRoot(string root)
        {
            string full = NormalizeInstallPath(root);
            if (!IsRecognizedUpgradeRoot(full))
            {
                string nested = FindNestedInstallHint(full, 2);
                string msg = I18n.T("err_not_vwa_root") + " [" + full + "]";
                if (!string.IsNullOrEmpty(nested))
                    msg += " " + I18n.F("err_not_vwa_root_nested_hint", nested);
                throw new IOException(msg);
            }
        }

        public static ScanSummary Scan(string sourceDir, string targetDir)
        {
            var summary = new ScanSummary();
            summary.SourceInfo = InspectInstall(sourceDir);
            summary.TargetInfo = InspectInstall(targetDir);

            string[] keys = { "config", "jobs", "presets", "accounts", "publish", "optional", "base_models", "qwen" };
            foreach (string k in keys) summary.Categories[k] = new CategoryStats { Key = k };

            if (!summary.SourceInfo.Exists) return summary;
            string srcRoot = ValidatedInstallPath(sourceDir, "mig_err_source_invalid");
            string dstRoot = summary.TargetInfo.Exists ? ValidatedInstallPath(targetDir, "mig_err_target_invalid") : "";

            // 1. Config & UI state JSONs
            var cfgStats = summary.Categories["config"];
            string oldCfg = Path.Combine(srcRoot, MigrationRules.ConfigFile);
            if (File.Exists(oldCfg))
            {
                cfgStats.FileCount++;
                cfgStats.TotalBytes += new FileInfo(oldCfg).Length;
            }
            foreach (string rel in UserStateJsonFiles)
            {
                string f = Path.Combine(srcRoot, rel);
                if (File.Exists(f))
                {
                    cfgStats.FileCount++;
                    cfgStats.TotalBytes += new FileInfo(f).Length;
                }
            }

            // 2. Directory trees
            ScanDirInto(Path.Combine(srcRoot, MigrationRules.Jobs), summary.Categories["jobs"]);
            ScanDirInto(Path.Combine(srcRoot, MigrationRules.Presets), summary.Categories["presets"]);
            ScanDirInto(Path.Combine(srcRoot, MigrationRules.Accounts), summary.Categories["accounts"]);
            ScanDirInto(Path.Combine(srcRoot, MigrationRules.Publish), summary.Categories["publish"]);
            ScanDirInto(Path.Combine(srcRoot, MigrationRules.Optional), summary.Categories["optional"]);

            // 3. Base model weights (Core-compatible: count only files missing in target)
            var mStats = summary.Categories["base_models"];
            int basePresentInSrc = 0;
            int baseMissingInDst = 0;
            foreach (string relDir in BaseModelDirectories)
            {
                ScanMissingDirInto(srcRoot, dstRoot, relDir, mStats, ref basePresentInSrc, ref baseMissingInDst);
            }
            if (basePresentInSrc > 0 && baseMissingInDst == 0 && !string.IsNullOrEmpty(dstRoot))
                mStats.AlreadyInTarget = true;

            // 4. Qwen3-ASR canonical weights
            var qStats = summary.Categories["qwen"];
            int presentInSrc = 0;
            int missingInDst = 0;
            foreach (string rel in QwenWeightFiles)
            {
                string sf = Path.Combine(srcRoot, rel);
                if (File.Exists(sf))
                {
                    presentInSrc++;
                    bool inDst = !string.IsNullOrEmpty(dstRoot) && File.Exists(Path.Combine(dstRoot, rel));
                    if (!inDst)
                    {
                        missingInDst++;
                        qStats.FileCount++;
                        qStats.TotalBytes += new FileInfo(sf).Length;
                    }
                }
            }
            if (presentInSrc > 0 && missingInDst == 0 && !string.IsNullOrEmpty(dstRoot))
                qStats.AlreadyInTarget = true;

            return summary;
        }

        private static void ScanDirInto(string dirPath, CategoryStats stats)
        {
            if (!Directory.Exists(dirPath)) return;
            var stack = new Stack<string>();
            stack.Push(dirPath);
            while (stack.Count > 0)
            {
                string cur = stack.Pop();
                try
                {
                    foreach (string file in Directory.GetFiles(LongPath(cur)))
                    {
                        try
                        {
                            stats.FileCount++;
                            stats.TotalBytes += new FileInfo(file).Length;
                        }
                        catch (Exception) { }
                    }
                    foreach (string sub in Directory.GetDirectories(LongPath(cur)))
                        stack.Push(sub);
                }
                catch (Exception) { }
            }
        }

        private static void ScanMissingDirInto(
            string srcRoot, string dstRoot, string relDir, CategoryStats stats,
            ref int presentInSrc, ref int missingInDst)
        {
            string srcBase = Path.Combine(srcRoot, relDir);
            if (!Directory.Exists(srcBase)) return;
            string dstBase = string.IsNullOrEmpty(dstRoot) ? "" : Path.Combine(dstRoot, relDir);
            var stack = new Stack<string>();
            stack.Push(srcBase);
            while (stack.Count > 0)
            {
                string cur = stack.Pop();
                string relSub = cur.Length > srcBase.Length ? cur.Substring(srcBase.Length).TrimStart('\\') : "";
                try
                {
                    foreach (string file in Directory.GetFiles(LongPath(cur)))
                    {
                        presentInSrc++;
                        string fname = Path.GetFileName(file);
                        bool inDst = !string.IsNullOrEmpty(dstBase) && File.Exists(LongPath(
                            string.IsNullOrEmpty(relSub) ? Path.Combine(dstBase, fname) : Path.Combine(dstBase, relSub, fname)));
                        if (!inDst)
                        {
                            missingInDst++;
                            try
                            {
                                stats.FileCount++;
                                stats.TotalBytes += new FileInfo(file).Length;
                            }
                            catch (Exception) { }
                        }
                    }
                    foreach (string sub in Directory.GetDirectories(LongPath(cur)))
                    {
                        string subName = Path.GetFileName(sub);
                        stack.Push(string.IsNullOrEmpty(relSub) ? Path.Combine(srcBase, subName) : Path.Combine(srcBase, relSub, subName));
                    }
                }
                catch (Exception) { }
            }
        }

        private static bool DirHasAnyFile(string dirPath)
        {
            if (!Directory.Exists(dirPath)) return false;
            var stack = new Stack<string>();
            stack.Push(dirPath);
            while (stack.Count > 0)
            {
                string cur = stack.Pop();
                try
                {
                    if (Directory.GetFiles(LongPath(cur)).Length > 0) return true;
                    foreach (string sub in Directory.GetDirectories(LongPath(cur))) stack.Push(sub);
                }
                catch (Exception) { }
            }
            return false;
        }

        public static void ValidatePaths(string sourceDir, string targetDir)
        {
            if (string.IsNullOrEmpty((sourceDir ?? "").Trim()) || string.IsNullOrEmpty((targetDir ?? "").Trim()))
                throw new ArgumentException(I18n.T("mig_err_select_both"));
            string sFull = ValidatedInstallPath(sourceDir, "mig_err_source_invalid").TrimEnd('\\');
            string tFull = ValidatedInstallPath(targetDir, "mig_err_target_invalid").TrimEnd('\\');
            if (!Directory.Exists(sFull))
                throw new DirectoryNotFoundException(I18n.T("mig_err_source_missing"));
            if (!Directory.Exists(tFull))
                throw new DirectoryNotFoundException(I18n.T("mig_err_target_missing"));
            if (string.Equals(sFull, tFull, StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException(I18n.T("mig_err_same_dir"));
            if (tFull.StartsWith(sFull + "\\", StringComparison.OrdinalIgnoreCase)
                || sFull.StartsWith(tFull + "\\", StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException(I18n.T("mig_err_nested_dir"));

            if (IsFolderLockedByVwa(sFull) || IsFolderLockedByVwa(tFull))
                throw new IOException(I18n.T("mig_err_vwa_running"));
        }

        private static bool IsFolderLockedByVwa(string root)
        {
            string[] lockNames = { "cache\\VWA.lock", "cache\\BVWA.lock" };
            foreach (string rel in lockNames)
            {
                string lockPath = Path.Combine(root, rel);
                // Probe directly: File.Exists also returns false on access denial.
                try
                {
                    using (var fs = new FileStream(LongPath(lockPath), FileMode.Open, FileAccess.Read, FileShare.None)) { }
                }
                catch (FileNotFoundException) { continue; }
                catch (DirectoryNotFoundException) { continue; }
                catch (IOException ex)
                {
                    if (SharingViolation(ex)) return true;
                    throw UpgradeError(lockPath, ex);
                }
                catch (UnauthorizedAccessException ex) { throw UpgradeError(lockPath, ex); }
            }
            return false;
        }

        private static bool SharingViolation(Exception ex)
        {
            int code = ex.HResult & 0xffff;
            return code == 32 || code == 33;
        }

        private const uint PROCESS_QUERY_LIMITED_INFORMATION = 0x1000;

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern IntPtr OpenProcess(uint dwDesiredAccess, bool bInheritHandle, int dwProcessId);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool QueryFullProcessImageName(IntPtr hProcess, int dwFlags, StringBuilder lpExeName, ref int lpdwSize);

        [DllImport("kernel32.dll", SetLastError = true)]
        private static extern bool CloseHandle(IntPtr hObject);

        private static string TryGetProcessImagePath(int pid)
        {
            IntPtr hProc = IntPtr.Zero;
            try
            {
                hProc = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid);
                if (hProc == IntPtr.Zero) return "";
                var sb = new StringBuilder(1024);
                int len = sb.Capacity;
                if (QueryFullProcessImageName(hProc, 0, sb, ref len) && len > 0)
                    return sb.ToString(0, len);
                return "";
            }
            catch (Exception) { return ""; }
            finally
            {
                if (hProc != IntPtr.Zero) CloseHandle(hProc);
            }
        }

        internal static List<string> FindProcessesInsideDirectory(string root)
        {
            var found = new List<string>();
            if (string.IsNullOrEmpty(root)) return found;
            string prefix;
            try { prefix = Path.GetFullPath(root).TrimEnd('\\') + "\\"; }
            catch (Exception) { return found; }
            int selfPid = Process.GetCurrentProcess().Id;
            try
            {
                foreach (Process proc in Process.GetProcesses())
                {
                    try
                    {
                        if (proc.Id == selfPid) continue;
                        string img = TryGetProcessImagePath(proc.Id);
                        if (!string.IsNullOrEmpty(img) && img.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                        {
                            found.Add(Path.GetFileName(img) + " (PID " + proc.Id + ")");
                            if (found.Count >= 5) break;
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

        private static IOException UpgradeError(string path, Exception ex)
        {
            string reason = SharingViolation(ex) ? I18n.T("err_dir_in_use") :
                (ex.HResult & 0xffff) == 5 ? I18n.T("err_upgrade_access") : ex.Message;
            string procNote = "";
            if (SharingViolation(ex) || (ex.HResult & 0xffff) == 5)
            {
                string checkDir = Directory.Exists(LongPath(path)) ? path : Path.GetDirectoryName(path);
                List<BlockingProcessInfo> rmBlockers = RestartManager.InspectTargetDirectory(checkDir);
                if (rmBlockers.Count > 0)
                    procNote = " | " + RestartManager.FormatSummary(rmBlockers);
                else
                {
                    List<string> procs = FindProcessesInsideDirectory(checkDir);
                    if (procs.Count > 0)
                        procNote = " | " + string.Join(", ", procs.ToArray());
                }
            }
            return new IOException(reason + " [" + path + ", 0x" + ex.HResult.ToString("X8") + procNote + "]", ex);
        }

        internal static void CheckUpgradeTarget(string root)
        {
            string prefix = Path.GetFullPath(root).TrimEnd('\\') + "\\";
            if (System.Reflection.Assembly.GetExecutingAssembly().Location.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                throw new IOException(I18n.T("err_setup_inside") + " [" + root + "]");
            // An inherited working directory can hold our own target open.
            if ((Environment.CurrentDirectory.TrimEnd('\\') + "\\").StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                Environment.CurrentDirectory = Path.GetDirectoryName(prefix.TrimEnd('\\'));
            if (IsFolderLockedByVwa(root))
                throw new IOException(I18n.T("err_dir_in_use") + " [" + root + "]");
            List<BlockingProcessInfo> rmBlockers = RestartManager.InspectTargetDirectory(root);
            if (rmBlockers.Count > 0)
            {
                RestartManager.RequestGracefulVwaExit(rmBlockers, 4000);
                rmBlockers = RestartManager.InspectTargetDirectory(root);
                if (rmBlockers.Count > 0)
                    throw new IOException(I18n.T("err_dir_in_use") + " [" + root + " | " + RestartManager.FormatSummary(rmBlockers) + "]");
            }
            List<string> runningInside = FindProcessesInsideDirectory(root);
            if (runningInside.Count > 0)
                throw new IOException(I18n.T("err_dir_in_use") + " [" + root + " | " + string.Join(", ", runningInside.ToArray()) + "]");
        }

        private static bool CanWriteInDirectory(string dir)
        {
            string probe = Path.Combine(dir, ".vwa-write-probe-" + Guid.NewGuid().ToString("N") + ".tmp");
            string probeLong = LongPath(probe);
            try
            {
                using (new FileStream(probeLong, FileMode.CreateNew, FileAccess.Write, FileShare.None)) { }
                File.Delete(probeLong);
                return true;
            }
            catch (Exception)
            {
                try { if (File.Exists(probeLong)) File.Delete(probeLong); } catch (Exception) { }
                return false;
            }
        }

        private static bool TryBackupForUpgrade(string root, string backup, CancellationToken ct)
        {
            for (int attempt = 0; ; attempt++)
            {
                ct.ThrowIfCancellationRequested();
                try
                {
                    MovePath(root, backup, true);
                    return true;
                }
                catch (Exception ex)
                {
                    if (!(ex is IOException || ex is UnauthorizedAccessException)) throw;
                    bool isAccessDenied = (ex.HResult & 0xffff) == 5;
                    bool isShareLock = SharingViolation(ex);
                    if (attempt >= 4)
                    {
                        // Windows returns ERROR_SHARING_VIOLATION (32) or ERROR_ACCESS_DENIED (5)
                        // when Explorer/CMD holds an open handle to the folder root. Only fall back
                        // on code 5 when a write probe confirms NTFS write permissions are intact.
                        if (isShareLock || (isAccessDenied && CanWriteInDirectory(root)))
                            return false;
                        throw UpgradeError(root, ex);
                    }
                    if (!isShareLock && !isAccessDenied)
                        throw UpgradeError(root, ex);
                    ct.WaitHandle.WaitOne(100 << attempt);
                }
            }
        }

        internal static void RetryIo(Action action)
        {
            for (int attempt = 0; ; attempt++)
            {
                try
                {
                    action();
                    return;
                }
                catch (Exception ex)
                {
                    if (!(ex is IOException || ex is UnauthorizedAccessException)) throw;
                    int code = ex.HResult & 0xffff;
                    if (attempt >= 5 || (!SharingViolation(ex) && code != 5))
                        throw;
                    Thread.Sleep(50 << attempt);
                }
            }
        }

        internal sealed class MoveRecord
        {
            public string SourcePath;
            public string TargetPath;
            public bool IsDirectory;
        }

        internal sealed class UpgradeMoveJournal
        {
            public readonly List<MoveRecord> Records = new List<MoveRecord>();

            public void Record(string src, string dst, bool isDirectory)
            {
                Records.Add(new MoveRecord { SourcePath = src, TargetPath = dst, IsDirectory = isDirectory });
            }

            public bool Rollback()
            {
                bool complete = true;
                for (int i = Records.Count - 1; i >= 0; i--)
                {
                    MoveRecord rec = Records[i];
                    try
                    {
                        string srcLong = LongPath(rec.SourcePath);
                        string dstLong = LongPath(rec.TargetPath);
                        if (rec.IsDirectory)
                        {
                            if (Directory.Exists(dstLong) && !Directory.Exists(srcLong))
                            {
                                string parent = Path.GetDirectoryName(rec.SourcePath);
                                if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(LongPath(parent));
                                RetryIo(delegate { MovePath(dstLong, srcLong, true); });
                            }
                            else complete = false;
                        }
                        else
                        {
                            if (File.Exists(dstLong) && !File.Exists(srcLong))
                            {
                                string parent = Path.GetDirectoryName(rec.SourcePath);
                                if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(LongPath(parent));
                                RetryIo(delegate { MovePath(dstLong, srcLong, false); });
                            }
                            else complete = false;
                        }
                    }
                    catch (Exception) { complete = false; }
                }
                return complete;
            }
        }

        private static void MoveUpgradeEntry(string src, string dst, UpgradeMoveJournal journal)
        {
            string from = LongPath(src), to = LongPath(dst);
            try
            {
                FileAttributes attributes = File.GetAttributes(from);
                if ((attributes & FileAttributes.ReparsePoint) != 0)
                    throw new IOException(I18n.T("err_upgrade_access") + " [" + src + "]");
                bool directory = (attributes & FileAttributes.Directory) != 0;
                if (!directory && (attributes & FileAttributes.ReadOnly) != 0)
                {
                    try { File.SetAttributes(from, attributes & ~FileAttributes.ReadOnly); } catch (Exception) { }
                }
                RetryIo(delegate
                {
                    MovePath(from, to, directory);
                });
                journal.Record(src, dst, directory);
            }
            catch (IOException ex) { throw UpgradeError(src, ex); }
            catch (UnauthorizedAccessException ex) { throw UpgradeError(src, ex); }
        }

        private static bool IsObsoleteLegacyTopEntry(string name)
        {
            if (string.Equals(name, "BVWA.exe", StringComparison.OrdinalIgnoreCase)) return true;
            if (name.EndsWith(".py", StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        // A directory handle without FILE_SHARE_DELETE can prevent renaming the
        // root while all program entries are replaceable. Never force a file lock.
        private static string UpgradeInsideRoot(string root, string stage, string backup, CancellationToken ct,
            bool configMerged, int stateFilesMigrated)
        {
            CheckUpgradeTarget(root);
            if (IsReparsePoint(root) || !File.Exists(LongPath(Path.Combine(root, "VWA.exe"))) ||
                !File.Exists(LongPath(Path.Combine(stage, "VWA.exe"))))
                throw new IOException(I18n.T("err_dir_in_use") + " [" + root + "]");

            // Check cancellation once before entering the non-cancellable commit phase.
            ct.ThrowIfCancellationRequested();

            var files = new UpgradeMoveJournal();
            var data = new UpgradeMoveJournal();
            var stagedNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            Directory.CreateDirectory(LongPath(backup));
            MigrationResult migRes = null;
            Dictionary<string, int> migCounts = null;
            try
            {
                // Keep the launcher unavailable until the entire migration commits.
                MoveUpgradeEntry(Path.Combine(root, "VWA.exe"), Path.Combine(backup, "VWA.exe"), files);
                stagedNames.Add("VWA.exe");
                foreach (string entry in Directory.GetFileSystemEntries(LongPath(stage)))
                {
                    string name = Path.GetFileName(entry);
                    stagedNames.Add(name);
                    if (String.Equals(name, "VWA.exe", StringComparison.OrdinalIgnoreCase)) continue;
                    string dest = Path.Combine(root, name);
                    if (File.Exists(LongPath(dest)) || Directory.Exists(LongPath(dest)))
                        MoveUpgradeEntry(dest, Path.Combine(backup, name), files);
                    MoveUpgradeEntry(Path.Combine(stage, name), dest, files);
                }
                // Move obsolete legacy top-level app files (e.g. v3 BVWA.exe / root *.py) out of root.
                foreach (string existingEntry in Directory.GetFileSystemEntries(LongPath(root)))
                {
                    string name = Path.GetFileName(existingEntry);
                    if (stagedNames.Contains(name) || !IsObsoleteLegacyTopEntry(name)) continue;
                    string bakEntry = Path.Combine(backup, name);
                    if (!File.Exists(LongPath(bakEntry)) && !Directory.Exists(LongPath(bakEntry)))
                        MoveUpgradeEntry(Path.Combine(root, name), bakEntry, files);
                }
                // Only replaced trees (e.g. dependencies) need merging. Other
                // folders, including jobs absent from the package, stay in place.
                migRes = MoveUserDataForInPlaceUpgrade(backup, root, data, CancellationToken.None,
                    configMerged, stateFilesMigrated, false, out migCounts);
                MoveUpgradeEntry(Path.Combine(stage, "VWA.exe"), Path.Combine(root, "VWA.exe"), files);
            }
            catch (Exception ex)
            {
                // Attempt BOTH rollbacks without short-circuiting so VWA.exe is restored whenever possible.
                bool dataOk = data.Rollback();
                bool filesOk = files.Rollback();
                if (!dataOk || !filesOk)
                    throw new IncompleteRollbackException(I18n.T("err_restore_backup") + " [" + backup + "]", ex);
                try
                {
                    if (Directory.Exists(LongPath(backup)) && Directory.GetFileSystemEntries(LongPath(backup)).Length == 0)
                        Directory.Delete(LongPath(backup), false);
                }
                catch (Exception) { }
                throw;
            }
            if (migRes != null)
            {
                try { migRes.ReceiptPath = WriteReceipt(backup, root, "in_place_move", migRes, migCounts ?? new Dictionary<string, int>()); }
                catch (Exception) { }
            }
            // Clear stale bytecode cache from previous version before prewarm.
            string stalePycache = Path.Combine(root, "cache", "pycache");
            if (Directory.Exists(LongPath(stalePycache))) SafeDeleteTree(stalePycache);
            // The normal swap consumes staging. Here all entries moved separately.
            try { Directory.Delete(LongPath(stage), false); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            // This backup contains replaced program files and anything that could not be moved.
            // It is deliberately retained until the user confirms the upgraded installation is healthy.
            return backup;
        }

        public static bool IsReparsePoint(string path)
        {
            try
            {
                string longP = LongPath(path);
                if (!File.Exists(longP) && !Directory.Exists(longP)) return false;
                return (File.GetAttributes(longP) & FileAttributes.ReparsePoint) != 0;
            }
            catch (Exception) { return false; }
        }

        /// <summary>
        /// Safely delete a directory tree without descending into NTFS junctions/symlinks.
        /// </summary>
        public static void SafeDeleteTree(string dirPath)
        {
            try
            {
                string longDir = LongPath(dirPath);
                if (!Directory.Exists(longDir)) return;
                if (IsReparsePoint(dirPath))
                {
                    Directory.Delete(longDir, false);
                    return;
                }
                foreach (string file in Directory.GetFiles(longDir))
                {
                    try
                    {
                        FileAttributes attrs = File.GetAttributes(file);
                        if ((attrs & FileAttributes.ReadOnly) != 0)
                            File.SetAttributes(file, attrs & ~FileAttributes.ReadOnly);
                        File.Delete(file);
                    }
                    catch (Exception) { }
                }
                foreach (string sub in Directory.GetDirectories(longDir))
                {
                    SafeDeleteTree(sub);
                }
                Directory.Delete(longDir, false);
            }
            catch (Exception) { }
        }

        /// <summary>
        /// Step 1 of zero-copy in-place upgrade: verify no VWA lock and merge small config/state JSONs
        /// into stagingRoot while oldRoot remains 100% untouched.
        /// </summary>
        public static bool PrepareConfigAndStateForUpgrade(string oldRoot, string stagingRoot, string finalRoot,
            out int stateFilesMigrated)
        {
            oldRoot = Path.GetFullPath(oldRoot);
            stagingRoot = Path.GetFullPath(stagingRoot);
            finalRoot = Path.GetFullPath(finalRoot);

            CheckUpgradeTarget(oldRoot);

            bool configMerged = MergeConfigJson(oldRoot, stagingRoot, finalRoot, createBackup: false);
            stateFilesMigrated = MigrateStateFilesForTarget(oldRoot, stagingRoot, finalRoot);
            return configMerged;
        }

        /// <summary>
        /// Step 2 of zero-copy in-place upgrade: O(1) same-drive move of user data and models from
        /// backupRoot into targetRoot with a full rollback journal (0 bytes copied on same drive).
        /// </summary>
        public static MigrationResult MoveUserDataForInPlaceUpgrade(
            string backupRoot, string targetRoot, UpgradeMoveJournal journal, CancellationToken ct)
        {
            Dictionary<string, int> unusedCounts;
            return MoveUserDataForInPlaceUpgrade(backupRoot, targetRoot, journal, ct,
                false, 0, true, out unusedCounts);
        }

        private static MigrationResult MoveUserDataForInPlaceUpgrade(
            string backupRoot, string targetRoot, UpgradeMoveJournal journal, CancellationToken ct,
            bool configMerged, int stateFilesMigrated, bool writeReceipt, out Dictionary<string, int> dirCounts)
        {
            backupRoot = Path.GetFullPath(backupRoot);
            targetRoot = Path.GetFullPath(targetRoot);

            var res = new MigrationResult
            {
                ConfigMerged = configMerged,
                StateFilesMigrated = stateFilesMigrated
            };
            dirCounts = new Dictionary<string, int>();

            foreach (string rel in MigrationRules.UserDataDirectories)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(backupRoot, rel);
                if (!Directory.Exists(LongPath(src))) continue;
                bool skipRetiredOptional = string.Equals(rel, MigrationRules.Optional, StringComparison.OrdinalIgnoreCase);
                int moved = MoveTreeMerge(src, Path.Combine(targetRoot, rel), journal, ct, skipRetiredOptional);
                res.FilesTransferred += moved;
                dirCounts[rel] = moved;
            }

            int baseMoved = 0;
            foreach (string rel in BaseModelDirectories)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(backupRoot, rel);
                if (!Directory.Exists(LongPath(src))) continue;
                baseMoved += MoveTreeMerge(src, Path.Combine(targetRoot, rel), journal, ct);
            }
            res.BaseModelFilesTransferred = baseMoved;
            res.FilesTransferred += baseMoved;
            if (baseMoved > 0) dirCounts["base_models"] = baseMoved;

            int qwenMoved = 0;
            foreach (string rel in QwenWeightFiles)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(backupRoot, rel);
                string dst = Path.Combine(targetRoot, rel);
                string srcLong = LongPath(src);
                string dstLong = LongPath(dst);
                if (File.Exists(srcLong) && !File.Exists(dstLong))
                {
                    string parent = Path.GetDirectoryName(dst);
                    if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(LongPath(parent));
                    RetryIo(delegate { MovePath(srcLong, dstLong, false); });
                    journal.Record(src, dst, false);
                    qwenMoved++;
                }
            }
            foreach (string rel in QwenRuntimeFiles)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(backupRoot, rel);
                string dst = Path.Combine(targetRoot, rel);
                string srcLong = LongPath(src);
                string dstLong = LongPath(dst);
                if (File.Exists(srcLong) && !File.Exists(dstLong))
                {
                    string parent = Path.GetDirectoryName(dst);
                    if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(LongPath(parent));
                    RetryIo(delegate { MovePath(srcLong, dstLong, false); });
                    journal.Record(src, dst, false);
                    qwenMoved++;
                }
            }
            res.QwenWeightsTransferred = qwenMoved;
            res.FilesTransferred += qwenMoved;
            if (qwenMoved > 0) dirCounts["qwen"] = qwenMoved;

            foreach (string relDir in V4DeltaModelDirectories)
            {
                if (!DirHasAnyFile(Path.Combine(targetRoot, relDir)))
                    res.MissingV4DeltaModels.Add(relDir);
            }

            if (writeReceipt)
            {
                try
                {
                    res.ReceiptPath = WriteReceipt(backupRoot, targetRoot, "in_place_move", res, dirCounts);
                }
                catch (Exception) { }
            }
            return res;
        }

        private static bool IsRetiredOptionalSubdir(string name)
        {
            return string.Equals(name, "pedalboard", StringComparison.OrdinalIgnoreCase);
        }

        private static int MoveTreeMerge(string srcDir, string dstDir, UpgradeMoveJournal journal, CancellationToken ct, bool skipRetiredTopSubdirs = false, TransactionJournal tx = null)
        {
            ct.ThrowIfCancellationRequested();
            string srcLong = LongPath(srcDir);
            string dstLong = LongPath(dstDir);
            if (!Directory.Exists(srcLong)) return 0;

            // Fast O(1) path: target directory does not exist in the new package at all
            // (always true for jobs/, user-presets/, publish-packages/, cache/accounts/, dependencies/optional/,
            // and model dirs missing in Core). When skipping retired GPL optional subdirs (e.g. pedalboard),
            // descend one level so only active optional components move O(1) while retired ones stay behind.
            if (!Directory.Exists(dstLong) && !skipRetiredTopSubdirs)
            {
                string parent = Path.GetDirectoryName(dstDir);
                if (!string.IsNullOrEmpty(parent)) RetryIo(delegate { Directory.CreateDirectory(LongPath(parent)); });
                WalOperation op = tx == null ? null : tx.RecordIntent("move", srcDir, dstDir, "", true);
                RetryIo(delegate { MovePath(srcLong, dstLong, true); });
                if (tx != null) tx.MarkOperationState(op, "completed");
                journal.Record(srcDir, dstDir, true);
                return 1;
            }

            // Do not descend into NTFS junctions/symlinks when merging into an existing directory
            if (IsReparsePoint(srcDir)) return 0;

            RetryIo(delegate { Directory.CreateDirectory(dstLong); });
            int moved = 0;
            foreach (string file in Directory.GetFiles(srcLong))
            {
                ct.ThrowIfCancellationRequested();
                string fname = Path.GetFileName(file);
                string srcFile = Path.Combine(srcDir, fname);
                string dstFile = Path.Combine(dstDir, fname);
                string dstFileLong = LongPath(dstFile);
                if (!File.Exists(dstFileLong))
                {
                    WalOperation op = tx == null ? null : tx.RecordIntent("move", srcFile, dstFile, "", false);
                    RetryIo(delegate { MovePath(srcFile, dstFile, false); });
                    if (tx != null) tx.MarkOperationState(op, "completed");
                    journal.Record(srcFile, dstFile, false);
                    moved++;
                }
            }
            foreach (string sub in Directory.GetDirectories(srcLong))
            {
                string subName = Path.GetFileName(sub);
                if (skipRetiredTopSubdirs && IsRetiredOptionalSubdir(subName)) continue;
                moved += MoveTreeMerge(Path.Combine(srcDir, subName), Path.Combine(dstDir, subName), journal, ct, false, tx);
            }
            return moved;
        }

        /// <summary>
        /// Migrate a legacy flat VWA installation into Split Layout v2 roots (data/, jobs/, components-data/).
        /// Uses Win32 volume identity (DiskPlanner.SameVolume) for instant zero-copy O(1) moves on same volume.
        /// </summary>
        public static MigrationResult MigrateFlatToSplit(
            string flatRoot, string splitRoot, TransactionJournal tx, CancellationToken ct, string stagedApp = null)
        {
            flatRoot = Path.GetFullPath(DiskPlanner.StripExtendedPrefix(flatRoot));
            splitRoot = Path.GetFullPath(DiskPlanner.StripExtendedPrefix(splitRoot));
            InstallLayout.EnsureSplitDirectories(splitRoot);

            bool sameVol = DiskPlanner.SameVolume(flatRoot, splitRoot);
            SetupLog.Info("MIGRATE", "MigrateFlatToSplit sameVolume=" + sameVol + " src=" + flatRoot + " dst=" + splitRoot);

            string dataRoot = Path.Combine(splitRoot, InstallLayout.DataSubdir);
            string jobsRoot = Path.Combine(splitRoot, InstallLayout.JobsSubdir);
            string compRoot = Path.Combine(splitRoot, InstallLayout.ComponentsSubdir);
            string appRoot = stagedApp ?? Path.Combine(splitRoot, InstallLayout.AppSubdir);

            var res = new MigrationResult();
            var journal = new UpgradeMoveJournal();

            // 1. Smart-merge config.json into data/config.json (using app/config.example.json if present)
            string appExample = Path.Combine(appRoot, MigrationRules.ConfigExampleFile);
            if (!File.Exists(LongPath(appExample))) appExample = Path.Combine(appRoot, MigrationRules.ConfigFile);
            string dataExample = Path.Combine(dataRoot, MigrationRules.ConfigExampleFile);
            bool copiedTempExample = false;
            try
            {
                if (File.Exists(LongPath(appExample)) && !File.Exists(LongPath(dataExample)))
                {
                    RetryIo(delegate { File.Copy(LongPath(appExample), LongPath(dataExample), false); });
                    copiedTempExample = true;
                }
                res.ConfigMerged = MergeConfigJson(stagedApp == null ? flatRoot : splitRoot, dataRoot, splitRoot, true, flatRoot);
            }
            finally
            {
                if (copiedTempExample)
                {
                    try { File.Delete(LongPath(dataExample)); } catch (Exception) { }
                }
            }

            // 2. Migrate user state JSONs into data/
            res.StateFilesMigrated = MigrateStateFilesForTarget(flatRoot, dataRoot, splitRoot);

            // 3. Jobs -> splitRoot/jobs/
            string srcJobs = Path.Combine(flatRoot, MigrationRules.Jobs);
            if (Directory.Exists(LongPath(srcJobs)) && !string.Equals(Path.GetFullPath(srcJobs), Path.GetFullPath(jobsRoot), StringComparison.OrdinalIgnoreCase))
            {
                res.FilesTransferred += TransferTreeForSplit(srcJobs, jobsRoot, sameVol, journal, tx, ct, false);
            }

            // 4. User data directories -> splitRoot/data/
            string[] dataRelDirs = { MigrationRules.Presets, MigrationRules.Publish, MigrationRules.Accounts, MigrationRules.TuningSessions };
            foreach (string rel in dataRelDirs)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(flatRoot, rel);
                if (!Directory.Exists(LongPath(src))) continue;
                res.FilesTransferred += TransferTreeForSplit(src, Path.Combine(dataRoot, rel), sameVol, journal, tx, ct, false);
            }

            // 5. Persistent AI models & optional components -> splitRoot/components-data/
            string[] compRelDirs = { MigrationRules.Optional, MigrationRules.Runtimes };
            foreach (string rel in compRelDirs)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(flatRoot, rel);
                if (!Directory.Exists(LongPath(src))) continue;
                bool skipRetired = string.Equals(rel, MigrationRules.Optional, StringComparison.OrdinalIgnoreCase);
                res.FilesTransferred += TransferTreeForSplit(src, Path.Combine(compRoot, rel), sameVol, journal, tx, ct, skipRetired);
            }
            foreach (string rel in BaseModelDirectories)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(flatRoot, rel);
                if (!Directory.Exists(LongPath(src))) continue;
                int moved = TransferTreeForSplit(src, Path.Combine(compRoot, rel), sameVol, journal, tx, ct, false);
                res.BaseModelFilesTransferred += moved;
                res.FilesTransferred += moved;
            }
            foreach (string rel in QwenWeightFiles)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(flatRoot, rel);
                string dst = Path.Combine(compRoot, rel);
                if (File.Exists(LongPath(src)) && !File.Exists(LongPath(dst)))
                {
                    TransferSingleFileForSplit(src, dst, sameVol, journal, tx);
                    res.QwenWeightsTransferred++;
                    res.FilesTransferred++;
                }
            }
            foreach (string rel in QwenRuntimeFiles)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(flatRoot, rel);
                string dst = Path.Combine(compRoot, rel);
                if (File.Exists(LongPath(src)) && !File.Exists(LongPath(dst)))
                {
                    TransferSingleFileForSplit(src, dst, sameVol, journal, tx);
                    res.QwenWeightsTransferred++;
                    res.FilesTransferred++;
                }
            }

            // 6. Clean up v3 BVWA.exe compatibility artifact in split root if present
            string legacyBvwa = Path.Combine(splitRoot, "BVWA.exe");
            if (File.Exists(LongPath(legacyBvwa)))
            {
                try { RetryIo(delegate { File.Delete(LongPath(legacyBvwa)); }); } catch (Exception) { }
            }

            return res;
        }

        internal static void PreserveUnclassified(string flatRoot, string targetDir, TransactionJournal tx)
        {
            var programDirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
                "src", "runtime", "assets", "dependencies", "components", "tools", "packaging",
                "docs", "vendor", "__pycache__", "cache"
            };
            var programFiles = new HashSet<string>(StringComparer.OrdinalIgnoreCase) {
                "VWA.exe", "BVWA.exe", "VWA-Setup.exe", "version.json", "release-inventory.json",
                "config.example.json", "launch.py", "LICENSE"
            };
            string saved = Path.Combine(targetDir, InstallLayout.DataSubdir, "migrated-unclassified");
            foreach (string path in Directory.GetFileSystemEntries(LongPath(flatRoot)))
            {
                string name = Path.GetFileName(path);
                bool dir = Directory.Exists(path);
                if (dir ? programDirs.Contains(name) : programFiles.Contains(name)) continue;
                if (!dir && name.Equals(MigrationRules.ConfigFile, StringComparison.OrdinalIgnoreCase)
                    && File.Exists(LongPath(Path.Combine(targetDir, InstallLayout.DataSubdir, name)))) continue;
                if (dir && name.Equals(MigrationRules.Jobs, StringComparison.OrdinalIgnoreCase)
                    && Directory.GetFileSystemEntries(path).Length == 0) continue;
                Directory.CreateDirectory(LongPath(saved));
                string src = DiskPlanner.StripExtendedPrefix(path);
                string dst = Path.Combine(saved, name);
                WalOperation op = tx.RecordIntent("move", src, dst, "", dir);
                RetryIo(delegate {
                    MovePath(path, dst, dir);
                });
                tx.MarkOperationState(op, "completed");
                tx.AppendEvent("preserved", dst, null);
                SetupLog.Info("MIGRATE", "Preserved " + dst);
            }
        }

        private static int TransferTreeForSplit(
            string srcDir, string dstDir, bool sameVol, UpgradeMoveJournal journal, TransactionJournal tx,
            CancellationToken ct, bool skipRetiredTopSubdirs)
        {
            if (sameVol)
                return MoveTreeMerge(srcDir, dstDir, journal, ct, skipRetiredTopSubdirs, tx);
            CopyTreeMerge(srcDir, dstDir, ct, skipRetiredTopSubdirs);
            return 1;
        }

        private static void TransferSingleFileForSplit(
            string srcFile, string dstFile, bool sameVol, UpgradeMoveJournal journal, TransactionJournal tx)
        {
            string parent = Path.GetDirectoryName(dstFile);
            if (!string.IsNullOrEmpty(parent)) RetryIo(delegate { Directory.CreateDirectory(LongPath(parent)); });
            string srcLong = LongPath(srcFile);
            string dstLong = LongPath(dstFile);
            if (sameVol)
            {
                WalOperation op = tx != null ? tx.RecordIntent("move", srcFile, dstFile, "", false) : null;
                RetryIo(delegate { MovePath(srcLong, dstLong, false); });
                if (tx != null) tx.MarkOperationState(op, "completed");
                journal.Record(srcFile, dstFile, false);
            }
            else
            {
                RetryIo(delegate { File.Copy(srcLong, dstLong, false); });
            }
        }

        /// <summary>
        /// Safely remove only known obsolete VWA application/runtime files from oldRoot after a Move migration,
        /// preserving any unmoved user data or unknown custom files, and removing oldRoot only if completely empty.
        /// </summary>
        public static bool CleanupOldAppBody(string oldRoot)
        {
            string root = Path.GetFullPath(oldRoot);
            if (!Directory.Exists(LongPath(root)) || IsFolderLockedByVwa(root)) return false;
            if (!IsRecognizedUpgradeRoot(root)) return false;

            string[] appDirs = {
                "src", "runtime", "assets", "components", "tools", "packaging", "docs", "vendor", "__pycache__",
                "dependencies\\vocal2midi\\python", "dependencies\\vocal2midi\\inference",
                "dependencies\\vocal2midi2\\src", "dependencies\\export", "dependencies\\ffmpeg",
                "dependencies\\optional\\pedalboard", "cache\\updates", "cache\\pycache"
            };
            foreach (string rel in appDirs)
            {
                string full = Path.Combine(root, rel);
                if (Directory.Exists(LongPath(full)) && !IsReparsePoint(full))
                    SafeDeleteTree(full);
            }

            string[] appFiles = {
                "VWA.exe", "BVWA.exe", "version.json", "release-inventory.json",
                "config.example.json", "dependencies\\manifest.json",
                "cache\\VWA.lock", "cache\\BVWA.lock", "launch.py"
            };
            foreach (string rel in appFiles)
            {
                string full = Path.Combine(root, rel);
                try { if (File.Exists(LongPath(full))) File.Delete(LongPath(full)); }
                catch (Exception) { }
            }
            // Remove obsolete v3 top-level *.py entry scripts left behind in flat v3 layouts.
            try
            {
                foreach (string entry in Directory.GetFiles(LongPath(root)))
                {
                    string name = Path.GetFileName(entry);
                    if (!IsObsoleteLegacyTopEntry(name)) continue;
                    try { File.Delete(entry); } catch (Exception) { }
                }
            }
            catch (Exception) { }

            // Prune now-empty directories left behind by Move mode (never deletes non-empty user folders)
            PruneEmptyDirectories(root);
            try
            {
                if (Directory.Exists(LongPath(root)) && Directory.GetFileSystemEntries(LongPath(root)).Length == 0)
                    Directory.Delete(LongPath(root), false);
            }
            catch (Exception) { }
            return true;
        }

        private static void PruneEmptyDirectories(string dirPath)
        {
            try
            {
                string longDir = LongPath(dirPath);
                if (!Directory.Exists(longDir) || IsReparsePoint(dirPath)) return;
                foreach (string sub in Directory.GetDirectories(longDir))
                {
                    if (IsReparsePoint(sub)) continue;
                    PruneEmptyDirectories(sub);
                    try
                    {
                        if (Directory.GetFileSystemEntries(sub).Length == 0)
                            Directory.Delete(sub, false);
                    }
                    catch (Exception) { }
                }
            }
            catch (Exception) { }
        }

        /// <summary>
        /// Unified upgrade entry point used by online in-place upgrades.
        /// When oldRoot == finalRoot on the same drive as stagingRoot, performs an O(1) zero-copy
        /// transactional swap + move with full LIFO rollback (0 bytes duplicate space for jobs/models).
        /// Otherwise falls back to non-destructive copy into stagingRoot.
        /// </summary>
        public static string MigrateForUpgrade(string oldRoot, string stagingRoot, string finalRoot, CancellationToken ct)
        {
            oldRoot = Path.GetFullPath(oldRoot);
            stagingRoot = Path.GetFullPath(stagingRoot);
            finalRoot = Path.GetFullPath(finalRoot);
            RequireRecognizedUpgradeRoot(oldRoot);

            if (string.Equals(oldRoot, finalRoot, StringComparison.OrdinalIgnoreCase)
                && WindowsIntegration.IsSameDrive(oldRoot, stagingRoot))
            {
                // 1. Validate no running lock & merge small config/state JSONs into stagingRoot while oldRoot is untouched.
                int stateFilesMigrated;
                bool configMerged = PrepareConfigAndStateForUpgrade(oldRoot, stagingRoot, finalRoot, out stateFilesMigrated);

                // 2. Atomically move existing oldRoot -> backupDir, then stagingRoot -> finalRoot (O(1) on same drive).
                string backupDir = oldRoot.TrimEnd('\\') + ".old-" + Process.GetCurrentProcess().Id;
                // A previous failed upgrade may still hold the only copy of user data.
                if (Directory.Exists(LongPath(backupDir)) || File.Exists(LongPath(backupDir)))
                    backupDir += "-" + Guid.NewGuid().ToString("N");
                if (!TryBackupForUpgrade(oldRoot, backupDir, ct))
                {
                    return UpgradeInsideRoot(oldRoot, stagingRoot, backupDir, ct, configMerged, stateFilesMigrated);
                }
                try
                {
                    MovePath(stagingRoot, finalRoot, true);
                }
                catch (Exception)
                {
                    try
                    {
                        if (!Directory.Exists(LongPath(oldRoot)) && Directory.Exists(LongPath(backupDir)))
                            MovePath(backupDir, oldRoot, true);
                    }
                    catch (Exception) { }
                    throw;
                }

                // 3. Zero-copy move user data & models from backupDir -> finalRoot with complete LIFO rollback on any failure.
                var journal = new UpgradeMoveJournal();
                Dictionary<string, int> ignoredCounts;
                try
                {
                    MoveUserDataForInPlaceUpgrade(backupDir, finalRoot, journal, ct,
                        configMerged, stateFilesMigrated, true, out ignoredCounts);
                }
                catch (Exception)
                {
                    journal.Rollback();
                    try
                    {
                        if (Directory.Exists(LongPath(finalRoot)) && !Directory.Exists(LongPath(stagingRoot)))
                            MovePath(finalRoot, stagingRoot, true);
                    }
                    catch (Exception) { }
                    try
                    {
                        if (!Directory.Exists(LongPath(oldRoot)) && Directory.Exists(LongPath(backupDir)))
                            MovePath(backupDir, oldRoot, true);
                    }
                    catch (Exception) { }
                    throw;
                }

                // 4. Keep the residual previous tree as an explicit safety backup. Migrated user data
                // now lives in finalRoot; this tree still holds the old program, unknown user files and
                // files skipped on conflict. Never recursively delete it here.
                return backupDir;
            }

            CheckUpgradeTarget(oldRoot);

            MergeConfigJson(oldRoot, stagingRoot, finalRoot, createBackup: false);

            foreach (string rel in MigrationRules.UserDataDirectories)
            {
                string src = Path.Combine(oldRoot, rel);
                if (Directory.Exists(LongPath(src)))
                {
                    bool skipRetired = string.Equals(rel, MigrationRules.Optional, StringComparison.OrdinalIgnoreCase);
                    CopyTreeMerge(src, Path.Combine(stagingRoot, rel), ct, skipRetired);
                }
            }

            MigrateStateFilesForTarget(oldRoot, stagingRoot, finalRoot);

            foreach (string rel in BaseModelDirectories)
            {
                string src = Path.Combine(oldRoot, rel);
                if (Directory.Exists(LongPath(src))) CopyTreeMerge(src, Path.Combine(stagingRoot, rel), ct);
            }

            foreach (string rel in QwenWeightFiles)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(oldRoot, rel);
                string dst = Path.Combine(stagingRoot, rel);
                if (File.Exists(LongPath(src)) && !File.Exists(LongPath(dst)))
                {
                    string d = Path.GetDirectoryName(dst);
                    if (!string.IsNullOrEmpty(d)) Directory.CreateDirectory(LongPath(d));
                    File.Copy(LongPath(src), LongPath(dst), false);
                }
            }
            foreach (string rel in QwenRuntimeFiles)
            {
                ct.ThrowIfCancellationRequested();
                string src = Path.Combine(oldRoot, rel);
                string dst = Path.Combine(stagingRoot, rel);
                if (File.Exists(LongPath(src)) && !File.Exists(LongPath(dst)))
                {
                    string d = Path.GetDirectoryName(dst);
                    if (!string.IsNullOrEmpty(d)) Directory.CreateDirectory(LongPath(d));
                    File.Copy(LongPath(src), LongPath(dst), false);
                }
            }
            return "";
        }

        private static int MigrateStateFilesForTarget(string oldRoot, string stagingRoot, string finalRoot)
        {
            if (string.Equals(stagingRoot, finalRoot, StringComparison.OrdinalIgnoreCase))
            {
                return MigrationRules.MigrateStateFiles(oldRoot, stagingRoot);
            }
            var serializer = new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024 };
            int migrated = 0;
            foreach (string relative in UserStateJsonFiles)
            {
                string source = Path.Combine(oldRoot, relative);
                string target = Path.Combine(stagingRoot, relative);
                string srcLong = LongPath(source);
                string dstLong = LongPath(target);
                if (!File.Exists(srcLong) || File.Exists(dstLong)) continue;
                string parent = Path.GetDirectoryName(target);
                if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(LongPath(parent));
                try
                {
                    string text = File.ReadAllText(srcLong, Encoding.UTF8).TrimStart('\uFEFF');
                    string rewritten = serializer.Serialize(MigrationRules.RewritePaths(serializer.DeserializeObject(text), oldRoot, finalRoot));
                    File.WriteAllText(dstLong, rewritten + "\n", new UTF8Encoding(false));
                    migrated++;
                }
                catch (Exception)
                {
                    if (!File.Exists(dstLong))
                    {
                        File.Copy(srcLong, dstLong, false);
                        migrated++;
                    }
                }
            }
            return migrated;
        }

        private static void CopyTreeMerge(string srcDir, string dstDir, CancellationToken ct, bool skipRetiredTopSubdirs = false)
        {
            Directory.CreateDirectory(LongPath(dstDir));
            foreach (string file in Directory.GetFiles(LongPath(srcDir)))
            {
                ct.ThrowIfCancellationRequested();
                string dst = Path.Combine(dstDir, Path.GetFileName(file));
                if (!File.Exists(LongPath(dst))) File.Copy(LongPath(file), LongPath(dst), false);
            }
            foreach (string sub in Directory.GetDirectories(LongPath(srcDir)))
            {
                string subName = Path.GetFileName(sub);
                if (skipRetiredTopSubdirs && IsRetiredOptionalSubdir(subName)) continue;
                CopyTreeMerge(sub, Path.Combine(dstDir, subName), ct, false);
            }
        }

        private sealed class TransferItem
        {
            public string Category;
            public string SourcePath;
            public string TargetPath;
            public string DisplayName;
            public long Bytes;
        }

        public static Task<MigrationResult> ExecuteAsync(
            MigrationOptions opts, Action<MigrationProgress> report, CancellationToken ct)
        {
            return Task.Run(delegate
            {
                ValidatePaths(opts.SourceDir, opts.TargetDir);
                string oldRoot = NormalizeInstallPath(opts.SourceDir);
                string newRoot = NormalizeInstallPath(opts.TargetDir);
                bool sameDriveMove = opts.MoveMode && WindowsIntegration.IsSameDrive(oldRoot, newRoot);

                var plan = new List<TransferItem>();
                long totalTransferBytes = 0;

                if (opts.IncludeJobs)
                {
                    CollectTree(oldRoot, newRoot, MigrationRules.Jobs, "jobs", plan);
                    CollectTree(oldRoot, newRoot, MigrationRules.TuningSessions, "jobs", plan);
                }
                if (opts.IncludePresets) CollectTree(oldRoot, newRoot, MigrationRules.Presets, "presets", plan);
                if (opts.IncludeAccounts) CollectTree(oldRoot, newRoot, MigrationRules.Accounts, "accounts", plan);
                if (opts.IncludePublish) CollectTree(oldRoot, newRoot, MigrationRules.Publish, "publish", plan);
                if (opts.IncludeOptional)
                {
                    CollectTree(oldRoot, newRoot, MigrationRules.Optional, "optional", plan);
                    CollectTree(oldRoot, newRoot, MigrationRules.Runtimes, "optional", plan);
                }
                if (opts.IncludeBaseModels)
                {
                    foreach (string relDir in BaseModelDirectories)
                        CollectMissingTree(oldRoot, newRoot, relDir, "base_models", plan);
                }
                if (opts.IncludeQwen)
                {
                    foreach (string rel in QwenWeightFiles)
                    {
                        string sf = Path.Combine(oldRoot, rel);
                        string df = Path.Combine(newRoot, rel);
                        if (File.Exists(LongPath(sf)) && !File.Exists(LongPath(df)))
                        {
                            plan.Add(new TransferItem
                            {
                                Category = "qwen",
                                SourcePath = sf,
                                TargetPath = df,
                                DisplayName = Path.GetFileName(sf),
                                Bytes = new FileInfo(LongPath(sf)).Length
                            });
                        }
                    }
                    foreach (string rel in QwenRuntimeFiles)
                    {
                        string sf = Path.Combine(oldRoot, rel);
                        string df = Path.Combine(newRoot, rel);
                        if (File.Exists(LongPath(sf)) && !File.Exists(LongPath(df)))
                        {
                            plan.Add(new TransferItem
                            {
                                Category = "qwen",
                                SourcePath = sf,
                                TargetPath = df,
                                DisplayName = Path.GetFileName(sf),
                                Bytes = new FileInfo(LongPath(sf)).Length
                            });
                        }
                    }
                }

                bool hasConfigWork = opts.IncludeConfig && (File.Exists(Path.Combine(oldRoot, MigrationRules.ConfigFile))
                    || AnyUserStatePresent(oldRoot));

                if (plan.Count == 0 && !hasConfigWork)
                    throw new InvalidOperationException(I18n.T("mig_err_nothing_selected"));

                foreach (var it in plan) totalTransferBytes += it.Bytes;

                // Preflight disk space check on target drive
                long freeBytes = WindowsIntegration.GetAvailableFreeSpace(newRoot);
                long needBytes = sameDriveMove ? (64L * 1024L * 1024L) : (totalTransferBytes + 128L * 1024L * 1024L);
                if (freeBytes >= 0 && freeBytes < needBytes)
                {
                    throw new IOException(I18n.F("mig_err_disk_space",
                        ReleaseCatalog.FormatBytes(freeBytes), ReleaseCatalog.FormatBytes(needBytes)));
                }

                var result = new MigrationResult();
                var dirCounts = new Dictionary<string, int>();

                // Step 1: Smart-merge config.json & user state JSONs (always copied non-destructively even in Move mode)
                if (hasConfigWork)
                {
                    ct.ThrowIfCancellationRequested();
                    report(new MigrationProgress
                    {
                        DoneFiles = 0, TotalFiles = Math.Max(1, plan.Count),
                        DoneBytes = 0, TotalBytes = Math.Max(1, totalTransferBytes),
                        Percent = 0, Message = I18n.T("mig_status_cfg")
                    });
                    result.ConfigMerged = MergeConfigJson(oldRoot, newRoot, newRoot, createBackup: true);
                    result.StateFilesMigrated = MigrationRules.MigrateStateFiles(oldRoot, newRoot);
                }

                // Step 2: Transfer all selected files with live byte progress & cancel support
                var sw = Stopwatch.StartNew();
                long doneBytes = 0;
                long speedBaseBytes = 0;
                double speedBaseSec = 0;
                double speedBps = 0;
                byte[] copyBuf = new byte[1024 * 1024];

                for (int i = 0; i < plan.Count; i++)
                {
                    ct.ThrowIfCancellationRequested();
                    var item = plan[i];
                    try
                    {
                        string dstLong = LongPath(item.TargetPath);
                        string srcLong = LongPath(item.SourcePath);

                        if (File.Exists(dstLong))
                        {
                            result.FilesSkipped++;
                            doneBytes += item.Bytes;
                            EmitProgress(report, i + 1, plan.Count, doneBytes, totalTransferBytes, speedBps, item.DisplayName);
                            continue;
                        }

                        string dstParent = Path.GetDirectoryName(item.TargetPath);
                        if (!string.IsNullOrEmpty(dstParent)) Directory.CreateDirectory(LongPath(dstParent));

                        if (sameDriveMove)
                        {
                            MovePath(srcLong, dstLong, false);
                            doneBytes += item.Bytes;
                        }
                        else
                        {
                            // A legal source filename may already occupy the entire 255-character component.
                            // Stage under an independent short name in the target directory for atomic rename.
                            string tmpDst = LongPath(Path.Combine(dstParent, ".vwa-" + Guid.NewGuid().ToString("N") + ".tmp"));
                            bool ownsTemp = false;
                            try
                            {
                                using (var inFs = new FileStream(srcLong, FileMode.Open, FileAccess.Read, FileShare.Read, 1024 * 1024))
                                using (var outFs = new FileStream(tmpDst, FileMode.Create, FileAccess.Write, FileShare.None, 1024 * 1024))
                                {
                                    ownsTemp = true;
                                    int n;
                                    while ((n = inFs.Read(copyBuf, 0, copyBuf.Length)) > 0)
                                    {
                                        ct.ThrowIfCancellationRequested();
                                        outFs.Write(copyBuf, 0, n);
                                        doneBytes += n;
                                        double nowSec = sw.Elapsed.TotalSeconds;
                                        if (nowSec - speedBaseSec >= 0.35)
                                        {
                                            speedBps = (doneBytes - speedBaseBytes) / (nowSec - speedBaseSec);
                                            speedBaseBytes = doneBytes;
                                            speedBaseSec = nowSec;
                                            EmitProgress(report, i, plan.Count, doneBytes, totalTransferBytes, speedBps, item.DisplayName);
                                        }
                                    }
                                }
                                try { File.SetLastWriteTimeUtc(tmpDst, File.GetLastWriteTimeUtc(srcLong)); } catch (Exception) { }
                                MovePath(tmpDst, dstLong, false);
                                if (opts.MoveMode)
                                {
                                    try { File.Delete(srcLong); } catch (Exception) { }
                                }
                            }
                            catch (Exception)
                            {
                                try { if (ownsTemp && File.Exists(tmpDst)) File.Delete(tmpDst); } catch (Exception) { }
                                throw;
                            }
                        }
                    }
                    catch (Exception ex)
                    {
                        if (!(ex is IOException || ex is ArgumentException ||
                            ex is UnauthorizedAccessException || ex is NotSupportedException)) throw;
                        throw new IOException(I18n.F("mig_err_transfer_item", item.DisplayName, ex.Message), ex);
                    }

                    result.FilesTransferred++;
                    result.BytesTransferred += item.Bytes;
                    if (item.Category == "base_models") result.BaseModelFilesTransferred++;
                    if (item.Category == "qwen") result.QwenWeightsTransferred++;
                    int curCount;
                    dirCounts.TryGetValue(item.Category, out curCount);
                    dirCounts[item.Category] = curCount + 1;

                    if ((i + 1) % 5 == 0 || i + 1 == plan.Count)
                        EmitProgress(report, i + 1, plan.Count, doneBytes, totalTransferBytes, speedBps, item.DisplayName);
                }

                foreach (string relDir in V4DeltaModelDirectories)
                {
                    if (!DirHasAnyFile(Path.Combine(newRoot, relDir)))
                        result.MissingV4DeltaModels.Add(relDir);
                }

                // Step 3: Write migration-receipt.json BEFORE CleanupOldAppBody deletes old version.json
                // so source_version is accurately recorded instead of "unknown".
                result.ReceiptPath = WriteReceipt(oldRoot, newRoot, opts.MoveMode ? "move" : "copy", result, dirCounts);

                // Optional post-move cleanup of obsolete old app body (preserves any unmoved user files)
                if (opts.MoveMode && opts.CleanupOldApp)
                {
                    result.CleanedOldApp = CleanupOldAppBody(oldRoot);
                }

                string doneMsg = I18n.F("mig_status_done", result.FilesTransferred, ReleaseCatalog.FormatBytes(result.BytesTransferred), result.FilesSkipped);
                if (result.MissingV4DeltaModels.Count > 0)
                    doneMsg += " " + I18n.F("mig_status_done_delta_hint", result.MissingV4DeltaModels.Count);

                report(new MigrationProgress
                {
                    DoneFiles = plan.Count, TotalFiles = Math.Max(1, plan.Count),
                    DoneBytes = Math.Max(1, totalTransferBytes), TotalBytes = Math.Max(1, totalTransferBytes),
                    Percent = 100.0, SpeedBps = 0,
                    Message = doneMsg
                });
                return result;
            }, ct);
        }

        private static void EmitProgress(
            Action<MigrationProgress> report, int doneFiles, int totalFiles, long doneBytes, long totalBytes, double speedBps, string name)
        {
            double pct = totalBytes > 0
                ? Math.Min(99.5, (doneBytes * 100.0) / totalBytes)
                : Math.Min(99.5, (doneFiles * 100.0) / Math.Max(1, totalFiles));
            report(new MigrationProgress
            {
                DoneFiles = doneFiles,
                TotalFiles = Math.Max(1, totalFiles),
                DoneBytes = doneBytes,
                TotalBytes = Math.Max(1, totalBytes),
                Percent = pct,
                SpeedBps = speedBps,
                Message = I18n.F("mig_status_copying", doneFiles, Math.Max(1, totalFiles), name)
            });
        }

        private static bool AnyUserStatePresent(string root)
        {
            foreach (string rel in UserStateJsonFiles)
                if (File.Exists(Path.Combine(root, rel))) return true;
            return false;
        }

        private static void CollectTree(string oldRoot, string newRoot, string relDir, string category, List<TransferItem> plan)
        {
            CollectTreeInternal(oldRoot, newRoot, relDir, category, plan, false);
        }

        private static void CollectMissingTree(string oldRoot, string newRoot, string relDir, string category, List<TransferItem> plan)
        {
            CollectTreeInternal(oldRoot, newRoot, relDir, category, plan, true);
        }

        private static void CollectTreeInternal(string oldRoot, string newRoot, string relDir, string category, List<TransferItem> plan, bool skipExistingInTarget)
        {
            string srcBase = Path.Combine(oldRoot, relDir);
            if (!Directory.Exists(srcBase)) return;
            string dstBase = Path.Combine(newRoot, relDir);
            var stack = new Stack<string>();
            stack.Push(srcBase);
            while (stack.Count > 0)
            {
                string cur = stack.Pop();
                string relSub = cur.Length > srcBase.Length ? cur.Substring(srcBase.Length).TrimStart('\\') : "";
                foreach (string file in Directory.GetFiles(LongPath(cur)))
                {
                    string fname = Path.GetFileName(file);
                    string srcFile = string.IsNullOrEmpty(relSub) ? Path.Combine(srcBase, fname) : Path.Combine(srcBase, relSub, fname);
                    string dstFile = string.IsNullOrEmpty(relSub) ? Path.Combine(dstBase, fname) : Path.Combine(dstBase, relSub, fname);
                    if (skipExistingInTarget && File.Exists(LongPath(dstFile))) continue;
                    long len = 0;
                    try { len = new FileInfo(LongPath(srcFile)).Length; } catch (Exception) { }
                    plan.Add(new TransferItem
                    {
                        Category = category,
                        SourcePath = srcFile,
                        TargetPath = dstFile,
                        DisplayName = relDir + "\\" + (string.IsNullOrEmpty(relSub) ? fname : (relSub + "\\" + fname)),
                        Bytes = len
                    });
                }
                foreach (string sub in Directory.GetDirectories(LongPath(cur)))
                {
                    string subName = Path.GetFileName(sub);
                    if (string.IsNullOrEmpty(relSub) && string.Equals(relDir, MigrationRules.Optional, StringComparison.OrdinalIgnoreCase) && IsRetiredOptionalSubdir(subName))
                        continue;
                    stack.Push(string.IsNullOrEmpty(relSub) ? Path.Combine(srcBase, subName) : Path.Combine(srcBase, relSub, subName));
                }
            }
        }

        private static bool MergeConfigJson(string oldRoot, string dstWriteRoot, string rewriteTargetRoot, bool createBackup, string configSource = null)
        {
            string oldCfgPath = Path.Combine(configSource ?? oldRoot, MigrationRules.ConfigFile);
            string oldCfgLong = LongPath(oldCfgPath);
            if (!File.Exists(oldCfgLong)) return false;

            string newCfgPath = Path.Combine(dstWriteRoot, MigrationRules.ConfigFile);
            string newCfgLong = LongPath(newCfgPath);
            string newExPath = Path.Combine(dstWriteRoot, MigrationRules.ConfigExampleFile);
            string newExLong = LongPath(newExPath);
            var ser = new JavaScriptSerializer { MaxJsonLength = 8 * 1024 * 1024 };

            Dictionary<string, object> oldCfg = null;
            try
            {
                oldCfg = ser.DeserializeObject(File.ReadAllText(oldCfgLong, Encoding.UTF8).TrimStart('\uFEFF')) as Dictionary<string, object>;
            }
            catch (Exception)
            {
                try
                {
                    string corruptBak = LongPath(Path.Combine(dstWriteRoot, "config.json.corrupt.bak"));
                    if (!File.Exists(corruptBak)) File.Copy(oldCfgLong, corruptBak, false);
                }
                catch (Exception) { }
                return false;
            }
            if (oldCfg == null) return false;

            string baseSrc = File.Exists(newExLong) ? newExLong : (File.Exists(newCfgLong) ? newCfgLong : null);
            var merged = baseSrc != null
                ? (ser.DeserializeObject(File.ReadAllText(baseSrc, Encoding.UTF8).TrimStart('\uFEFF')) as Dictionary<string, object> ?? new Dictionary<string, object>())
                : new Dictionary<string, object>();

            bool oldPreV4 = IsPreV4Config(oldCfg);
            if (oldPreV4)
            {
                // Preserve pre-v4 schema_version and omit v4 default sections so vwa_config.py +
                // legacy_reader.py migrate flat v3 keys + cache/workspace.json (output_directory)
                // and cache/appearance.json cleanly on first v4 launch.
                merged.Remove("schema_version");
                foreach (string section in V4ConfigSections) merged.Remove(section);
                foreach (var kv in oldCfg)
                {
                    if (!MigrationRules.ProtectedConfigKeys.Contains(kv.Key))
                        merged[kv.Key] = MigrationRules.RewritePaths(kv.Value, oldRoot, rewriteTargetRoot);
                }
            }
            else
            {
                foreach (var kv in oldCfg)
                {
                    if (MigrationRules.ProtectedConfigKeys.Contains(kv.Key)) continue;
                    object rewritten = MigrationRules.RewritePaths(kv.Value, oldRoot, rewriteTargetRoot);
                    var oldSection = rewritten as Dictionary<string, object>;
                    object existingBase;
                    var baseSection = (oldSection != null && merged.TryGetValue(kv.Key, out existingBase))
                        ? existingBase as Dictionary<string, object>
                        : null;
                    if (oldSection != null && baseSection != null)
                    {
                        var combined = new Dictionary<string, object>(baseSection);
                        foreach (var sub in oldSection) combined[sub.Key] = sub.Value;
                        merged[kv.Key] = combined;
                    }
                    else
                    {
                        merged[kv.Key] = rewritten;
                    }
                }
            }

            if (createBackup && File.Exists(newCfgLong))
            {
                string bak = LongPath(Path.Combine(dstWriteRoot, "config.json.before-migrate.bak"));
                if (!File.Exists(bak))
                    try { File.Copy(newCfgLong, bak, false); } catch (Exception) { }
            }

            string tmpLong = LongPath(newCfgPath + ".migrate.tmp");
            File.WriteAllText(tmpLong, FormatJsonPretty(ser.Serialize(merged)) + "\n", new UTF8Encoding(false));
            if (File.Exists(newCfgLong)) File.Delete(newCfgLong);
            MovePath(tmpLong, newCfgLong, false);
            return true;
        }

        private static string WriteReceipt(
            string oldRoot, string newRoot, string mode, MigrationResult res, Dictionary<string, int> dirCounts)
        {
            var srcInfo = InspectInstall(oldRoot);
            var dstInfo = InspectInstall(newRoot);
            bool backupRetained = string.Equals(mode, "in_place_move", StringComparison.OrdinalIgnoreCase);
            var receipt = new Dictionary<string, object>
            {
                { "schema_version", 1 },
                { "tool", "VWA-Setup" },
                { "mode", mode },
                { "migrated_at", DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture) },
                { "source_root", oldRoot },
                { "source_version", string.IsNullOrEmpty(srcInfo.Version) ? "unknown" : srcInfo.Version },
                { "backup_retained", backupRetained },
                { "backup_root", backupRetained ? oldRoot : "" },
                { "target_root", newRoot },
                { "target_version", string.IsNullOrEmpty(dstInfo.Version) ? "unknown" : dstInfo.Version },
                { "target_variant", dstInfo.Variant },
                { "migration_policy_target", MigrationRules.TargetVersion },
                { "summary", new Dictionary<string, object>
                    {
                        { "config_migrated", res.ConfigMerged },
                        { "state_files_migrated", res.StateFilesMigrated },
                        { "files_transferred", res.FilesTransferred },
                        { "files_skipped", res.FilesSkipped },
                        { "bytes_transferred", res.BytesTransferred },
                        { "base_model_files_migrated", res.BaseModelFilesTransferred },
                        { "qwen_weights_migrated", res.QwenWeightsTransferred },
                        { "missing_v4_delta_models", res.MissingV4DeltaModels.ToArray() },
                        { "categories", dirCounts }
                    }
                }
            };
            string receiptPath = Path.Combine(newRoot, "cache\\updates\\migration-receipt.json");
            Directory.CreateDirectory(LongPath(Path.GetDirectoryName(receiptPath)));
            var ser = new JavaScriptSerializer();
            File.WriteAllText(LongPath(receiptPath), FormatJsonPretty(ser.Serialize(receipt)) + "\n", new UTF8Encoding(false));
            return receiptPath;
        }

        private static string FormatJsonPretty(string json)
        {
            if (string.IsNullOrEmpty(json)) return "{}";
            var sb = new StringBuilder(json.Length + 128);
            bool inString = false;
            bool escaped = false;
            int indent = 0;
            for (int i = 0; i < json.Length; i++)
            {
                char ch = json[i];
                if (inString)
                {
                    sb.Append(ch);
                    if (escaped) escaped = false;
                    else if (ch == '\\') escaped = true;
                    else if (ch == '"') inString = false;
                    continue;
                }
                if (ch == '"') { inString = true; sb.Append(ch); }
                else if (ch == '{' || ch == '[')
                {
                    sb.Append(ch);
                    if (i + 1 < json.Length && (json[i + 1] == '}' || json[i + 1] == ']')) continue;
                    sb.Append('\n');
                    indent++;
                    sb.Append(' ', indent * 2);
                }
                else if (ch == '}' || ch == ']')
                {
                    if (i > 0 && (json[i - 1] == '{' || json[i - 1] == '[')) { sb.Append(ch); continue; }
                    sb.Append('\n');
                    indent = Math.Max(0, indent - 1);
                    sb.Append(' ', indent * 2);
                    sb.Append(ch);
                }
                else if (ch == ',')
                {
                    sb.Append(",\n");
                    sb.Append(' ', indent * 2);
                }
                else if (ch == ':') sb.Append(": ");
                else if (!char.IsWhiteSpace(ch)) sb.Append(ch);
            }
            return sb.ToString();
        }
    }
}
