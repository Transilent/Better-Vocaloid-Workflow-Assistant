using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using Microsoft.Win32;

namespace VwaOnlineInstaller
{
    internal static class UninstallEngine
    {
        private const int MOVEFILE_DELAY_UNTIL_REBOOT = 0x4;

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool MoveFileExW(string lpExistingFileName, string lpNewFileName, int dwFlags);

        public static int RunUninstall(string targetDir, bool quiet, bool removeModels, bool isWorker, int waitPid)
        {
            string selfExe = Assembly.GetExecutingAssembly().Location;
            if (string.IsNullOrWhiteSpace(targetDir))
            {
                string selfDir = Path.GetDirectoryName(selfExe) ?? "";
                if (File.Exists(Path.Combine(selfDir, "layout.json")) || File.Exists(Path.Combine(selfDir, "VWA.exe")))
                    targetDir = selfDir;
                else
                    targetDir = WindowsIntegration.DefaultInstallDir();
            }

            string cleanTarget = Path.GetFullPath(DiskPlanner.StripExtendedPrefix(targetDir)).TrimEnd('\\');
            SetupLog.Info("UNINSTALL", "target=" + cleanTarget + " quiet=" + quiet + " removeModels=" + removeModels + " worker=" + isWorker);

            // If we are executing from inside the target directory and not yet the detached maintenance copy,
            // copy & verify ourselves into %LOCALAPPDATA%\VWA\maintenance\<tx-id>\engine.exe and respawn!
            string targetPrefix = cleanTarget + "\\";
            bool runningInsideTarget = !string.IsNullOrEmpty(selfExe) &&
                Path.GetFullPath(selfExe).StartsWith(targetPrefix, StringComparison.OrdinalIgnoreCase);

            if (!isWorker && runningInsideTarget)
            {
                using (new TransactionJournal.InstallationLock(cleanTarget))
                    return SpawnDetachedMaintenanceCopy(selfExe, cleanTarget, quiet, removeModels);
            }

            if (waitPid > 0)
            {
                WaitForPid(waitPid, 20000);
            }

            using (new TransactionJournal.InstallationLock(cleanTarget))
            {
                TransactionJournal.RecoverPendingTransactions(cleanTarget);
                return ExecuteUninstallWorker(cleanTarget, quiet, removeModels, isWorker ? selfExe : "");
            }
        }

        private static int SpawnDetachedMaintenanceCopy(string selfExe, string cleanTarget, bool quiet, bool removeModels)
        {
            string txId = Guid.NewGuid().ToString("N").Substring(0, 12);
            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string maintDir = Path.Combine(localApp, "VWA", "maintenance", txId);
            Directory.CreateDirectory(maintDir);
            string engineCopy = Path.Combine(maintDir, "engine.exe");

            string selfSha = DownloadEngine.ComputeSha256(selfExe, CancellationToken.None);
            MigrationEngine.RetryIo(delegate { File.Copy(selfExe, engineCopy, true); });
            string copySha = DownloadEngine.ComputeSha256(engineCopy, CancellationToken.None);
            if (!string.Equals(selfSha, copySha, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("Maintenance engine copy SHA-256 verification failed.");

            int selfPid = Process.GetCurrentProcess().Id;
            var args = new StringBuilder();
            args.Append("--uninstall --uninstall-worker");
            args.Append(" --target-dir ").Append(QuoteArg(cleanTarget));
            args.Append(" --wait-pid ").Append(selfPid.ToString(CultureInfo.InvariantCulture));
            if (quiet) args.Append(" --quiet");
            if (removeModels) args.Append(" --remove-models");

            SetupLog.Info("UNINSTALL", "Spawning detached engine copy: " + engineCopy);
            var psi = new ProcessStartInfo(engineCopy, args.ToString())
            {
                WorkingDirectory = maintDir,
                UseShellExecute = false,
                CreateNoWindow = quiet
            };
            using (Process child = Process.Start(psi))
            {
                if (child == null)
                    throw new IOException("Failed to start detached uninstall worker.");
                if (quiet)
                {
                    // In quiet/automated mode, do NOT wait inside the child-holding process since the child waits on our PID!
                    // Simply return 0 immediately; caller or ARP sees the detached worker proceed.
                }
            }
            return 0;
        }

        private static int ExecuteUninstallWorker(string cleanTarget, bool quiet, bool removeModels, string selfTempExe)
        {
            if (!Directory.Exists(MigrationEngine.LongPath(cleanTarget)))
            {
                Console.WriteLine("UNINSTALL_OK dir=" + cleanTarget + " note=already_absent");
                return 0;
            }

            // Check Restart Manager locks and request graceful VWA exit if needed
            List<BlockingProcessInfo> blockers = RestartManager.InspectTargetDirectory(cleanTarget);
            if (blockers.Count > 0)
            {
                RestartManager.RequestGracefulVwaExit(blockers, 5000);
                blockers = RestartManager.InspectTargetDirectory(cleanTarget);
                if (blockers.Count > 0)
                {
                    string msg = "Uninstall blocked by running processes: " + RestartManager.FormatSummary(blockers);
                    SetupLog.Error("UNINSTALL", msg);
                    Console.Error.WriteLine("UNINSTALL_ERROR: " + msg);
                    return 1;
                }
            }

            LayoutInspection layout = InstallLayout.Inspect(cleanTarget);
            bool userInstall = layout.Kind == "split" && layout.Mode == "user";
            bool isSplit = File.Exists(MigrationEngine.LongPath(Path.Combine(cleanTarget, "layout.json")));

            // Remove ONLY registered application binaries & maintenance dirs; NEVER blindly wipe <InstallDir>, data/, or jobs/.
            if (isSplit)
            {
                string[] registeredDirs = { InstallLayout.AppSubdir, InstallLayout.MaintenanceSubdir };
                foreach (string rel in registeredDirs)
                {
                    string p = Path.Combine(cleanTarget, rel);
                    if (Directory.Exists(MigrationEngine.LongPath(p)) && !MigrationEngine.IsReparsePoint(p))
                        MigrationEngine.SafeDeleteTree(p);
                }
                if (removeModels)
                {
                    string compDir = Path.Combine(cleanTarget, InstallLayout.ComponentsSubdir);
                    if (Directory.Exists(MigrationEngine.LongPath(compDir)) && !MigrationEngine.IsReparsePoint(compDir))
                        MigrationEngine.SafeDeleteTree(compDir);
                }
                string[] registeredFiles = { InstallLayout.LauncherFile, "BVWA.exe", InstallLayout.SetupFile, "layout.json" };
                foreach (string rel in registeredFiles)
                {
                    string p = Path.Combine(cleanTarget, rel);
                    DeleteFileWithRetry(p);
                }
            }
            else
            {
                // Legacy flat layout: remove only known program files/dirs, preserving jobs/, config.json, user-presets/, cache/accounts/
                MigrationEngine.CleanupOldAppBody(cleanTarget);
                DeleteFileWithRetry(Path.Combine(cleanTarget, InstallLayout.SetupFile));
            }

            if (userInstall) RemoveShortcutsAndArp(cleanTarget);

            // Remove <InstallDir> ONLY if completely empty (i.e. no preserved data/, jobs/, or unknown user files)
            try
            {
                string targetLong = MigrationEngine.LongPath(cleanTarget);
                if (Directory.Exists(targetLong) && Directory.GetFileSystemEntries(targetLong).Length == 0)
                    Directory.Delete(targetLong, false);
            }
            catch (Exception) { }

            // Schedule best-effort self-deletion of temporary maintenance engine copy
            if (TransactionJournal.IsMaintenanceCopy(selfTempExe) && File.Exists(selfTempExe))
            {
                ScheduleSelfCleanup(selfTempExe);
            }

            SetupLog.Info("UNINSTALL", "Completed uninstall for " + cleanTarget + " preserved_data=true remove_models=" + removeModels);
            Console.WriteLine("UNINSTALL_OK dir=" + cleanTarget + " remove_models=" + (removeModels ? "true" : "false"));
            return 0;
        }

        private static void DeleteFileWithRetry(string path)
        {
            string lp = MigrationEngine.LongPath(path);
            if (!File.Exists(lp)) return;
            try
            {
                MigrationEngine.RetryIo(delegate
                {
                    FileAttributes attrs = File.GetAttributes(lp);
                    if ((attrs & FileAttributes.ReadOnly) != 0)
                        File.SetAttributes(lp, attrs & ~FileAttributes.ReadOnly);
                    File.Delete(lp);
                });
            }
            catch (Exception ex)
            {
                SetupLog.Warn("UNINSTALL", "Could not delete " + path + ": " + ex.Message);
            }
        }

        private static void RemoveShortcutsAndArp(string targetDir)
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(WindowsIntegration.UninstallKey))
                {
                    if (key == null) return;
                    string regLoc = key.GetValue("InstallLocation") as string;
                    if (string.IsNullOrWhiteSpace(regLoc) ||
                        !string.Equals(Path.GetFullPath(regLoc.Trim()).TrimEnd('\\'),
                            Path.GetFullPath(targetDir).TrimEnd('\\'), StringComparison.OrdinalIgnoreCase)) return;
                    Registry.CurrentUser.DeleteSubKeyTree(WindowsIntegration.UninstallKey, false);
                }
            }
            catch (Exception) { return; }
            if (Environment.GetEnvironmentVariable("VWA_TESTING") == "1") return;

            try
            {
                string startMenuDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "VWA");
                if (Directory.Exists(startMenuDir) && !MigrationEngine.IsReparsePoint(startMenuDir))
                {
                    foreach (string link in new[] { "VWA.lnk", "VWA Diagnostics.lnk" })
                        File.Delete(Path.Combine(startMenuDir, link));
                    if (Directory.GetFileSystemEntries(startMenuDir).Length == 0) Directory.Delete(startMenuDir);
                }
            }
            catch (Exception) { }

            try
            {
                string desktopLnk = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "VWA.lnk");
                if (File.Exists(desktopLnk)) File.Delete(desktopLnk);
            }
            catch (Exception) { }
        }

        private static void ScheduleSelfCleanup(string tempExe)
        {
            try
            {
                string dir = Path.GetDirectoryName(tempExe);
                MoveFileExW(tempExe, null, MOVEFILE_DELAY_UNTIL_REBOOT);
                if (!string.IsNullOrEmpty(dir)) MoveFileExW(dir, null, MOVEFILE_DELAY_UNTIL_REBOOT);
                var psi = new ProcessStartInfo("cmd.exe",
                    "/c ping 127.0.0.1 -n 3 >nul & del /f /q " + QuoteArg(tempExe) + " & rmdir /q " + QuoteArg(dir ?? ""))
                {
                    UseShellExecute = false,
                    CreateNoWindow = true,
                    WindowStyle = ProcessWindowStyle.Hidden
                };
                Process.Start(psi);
            }
            catch (Exception) { }
        }

        private static void WaitForPid(int pid, int timeoutMs)
        {
            try
            {
                using (Process proc = Process.GetProcessById(pid))
                {
                    if (!proc.HasExited) proc.WaitForExit(timeoutMs);
                }
            }
            catch (Exception) { }
        }

        private static string QuoteArg(string value)
        {
            return "\"" + (value ?? "").Replace("\"", "\\\"") + "\"";
        }
    }
}
