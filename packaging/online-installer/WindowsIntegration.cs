using System;
using VwaMigration;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Interop;
using Microsoft.Win32;

namespace VwaOnlineInstaller
{
    internal static class WindowsIntegration
    {
        private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
        private const int DWMWA_USE_IMMERSIVE_DARK_MODE_PRE20H1 = 19;
        private const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
        private const int DWMWA_CAPTION_COLOR = 35;
        private const int DWMWA_TEXT_COLOR = 36;
        private const int DWMWCP_ROUND = 2;

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        public static void ApplyTitlebarTheme(Window window, bool dark)
        {
            try
            {
                IntPtr hwnd = new WindowInteropHelper(window).Handle;
                if (hwnd == IntPtr.Zero) return;
                int darkVal = dark ? 1 : 0;
                if (DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ref darkVal, sizeof(int)) != 0)
                    DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_PRE20H1, ref darkVal, sizeof(int));
                int corner = DWMWCP_ROUND;
                DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ref corner, sizeof(int));
                int cap = dark ? 0x0015100E : 0x00FAF6F5; // BGR COLORREF (#0E1015 / #F5F6FA)
                int txt = dark ? 0x00F9F4F3 : 0x001F1816;
                DwmSetWindowAttribute(hwnd, DWMWA_CAPTION_COLOR, ref cap, sizeof(int));
                DwmSetWindowAttribute(hwnd, DWMWA_TEXT_COLOR, ref txt, sizeof(int));
            }
            catch (Exception) { }
        }

        public static string DefaultInstallDir()
        {
            try
            {
                using (RegistryKey key = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\VWA"))
                {
                    if (key != null)
                    {
                        string existing = key.GetValue("InstallLocation") as string;
                        if (!string.IsNullOrEmpty(existing))
                        {
                            string norm = DiskPlanner.StripExtendedPrefix(existing.Trim());
                            if (Directory.Exists(norm) && (File.Exists(Path.Combine(norm, "layout.json"))
                                || File.Exists(Path.Combine(norm, MigrationRules.VersionFile))
                                || File.Exists(Path.Combine(norm, "VWA.exe"))))
                                return norm;
                        }
                    }
                }
            }
            catch (Exception) { }
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            return Path.Combine(local, "Programs", "VWA");
        }

        public static long GetAvailableFreeSpace(string path)
        {
            bool unknown;
            return DiskPlanner.GetFreeBytes(path, out unknown);
        }

        public static bool IsSameDrive(string pathA, string pathB)
        {
            return DiskPlanner.SameVolume(pathA, pathB);
        }

        public static string DetectExistingVersion(string dir)
        {
            try
            {
                if (string.IsNullOrEmpty(dir)) return "";
                string clean = DiskPlanner.StripExtendedPrefix(dir);
                string splitVerPath = Path.Combine(clean, InstallLayout.AppSubdir, MigrationRules.VersionFile);
                string verPath = File.Exists(Path.Combine(clean, "layout.json")) && File.Exists(splitVerPath)
                    ? splitVerPath
                    : Path.Combine(clean, MigrationRules.VersionFile);
                if (!File.Exists(verPath)) return "";
                var ser = new JavaScriptSerializer();
                var doc = ser.DeserializeObject(File.ReadAllText(verPath, Encoding.UTF8).TrimStart('\uFEFF')) as Dictionary<string, object>;
                return ReleaseCatalog.GetString(doc, MigrationRules.VersionKey);
            }
            catch (Exception) { return ""; }
        }

        public static void WriteInitialConfigIfNeeded(
            string targetDir, string uiLanguage, string routeSource, string proxyMode, string proxyUrl)
        {
            try
            {
                string cleanTarget = DiskPlanner.StripExtendedPrefix(targetDir);
                bool isSplit = File.Exists(Path.Combine(cleanTarget, "layout.json"));
                string dataRoot = isSplit ? Path.Combine(cleanTarget, InstallLayout.DataSubdir) : cleanTarget;
                string appRoot = isSplit ? Path.Combine(cleanTarget, InstallLayout.AppSubdir) : cleanTarget;
                Directory.CreateDirectory(MigrationEngine.LongPath(dataRoot));

                string cfgPath = Path.Combine(dataRoot, "config.json");
                string exPath = Path.Combine(appRoot, "config.example.json");
                if (!File.Exists(MigrationEngine.LongPath(exPath))) exPath = Path.Combine(appRoot, MigrationRules.ConfigFile);
                string cfgLong = MigrationEngine.LongPath(cfgPath);
                string exLong = MigrationEngine.LongPath(exPath);

                var ser = new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024 };
                Dictionary<string, object> cfg = null;
                if (File.Exists(cfgLong))
                    cfg = ser.DeserializeObject(File.ReadAllText(cfgLong, Encoding.UTF8).TrimStart('\uFEFF')) as Dictionary<string, object>;
                else if (File.Exists(exLong))
                    cfg = ser.DeserializeObject(File.ReadAllText(exLong, Encoding.UTF8).TrimStart('\uFEFF')) as Dictionary<string, object>;
                if (cfg == null) cfg = new Dictionary<string, object>();

                // Never stamp schema_version=4 onto a pre-v4 legacy config (e.g. v3.0.0 schema_version=2),
                // otherwise vwa_config.py skips legacy_reader and drops v3 flat keys & workspace output_directory.
                if (File.Exists(cfgLong) && MigrationEngine.IsPreV4Config(cfg))
                    return;

                cfg["schema_version"] = 4;
                var network = ConfigSection(cfg, "network_storage");
                var general = ConfigSection(cfg, "general");
                if (!string.IsNullOrEmpty(routeSource)) network["preferred_mirror"] = ReleaseCatalog.NormalizeSource(routeSource);
                if (!string.IsNullOrEmpty(proxyMode))
                {
                    network["proxy_mode"] = proxyMode;
                    if (string.Equals(proxyMode, "custom", StringComparison.OrdinalIgnoreCase) && !string.IsNullOrEmpty(proxyUrl))
                        network["proxy_url"] = proxyUrl;
                }
                if (!string.IsNullOrEmpty(uiLanguage))
                    general["language"] = uiLanguage == "zh-CN" ? "zh_CN" : uiLanguage;
                var utf8NoBom = new UTF8Encoding(false);
                string temp = MigrationEngine.LongPath(Path.Combine(dataRoot, ".config-" + Guid.NewGuid().ToString("N") + ".tmp"));
                try
                {
                    MigrationEngine.RetryIo(delegate { File.WriteAllText(temp, ser.Serialize(cfg), utf8NoBom); });
                    MigrationEngine.RetryIo(delegate
                    {
                        if (File.Exists(cfgLong)) File.Replace(temp, cfgLong, MigrationEngine.LongPath(cfgPath + ".setup.bak"));
                        else File.Move(temp, cfgLong);
                    });
                }
                finally { try { if (File.Exists(temp)) File.Delete(temp); } catch (Exception) { } }

                // Seed appearance.json with installer language if not already customized
                string appPath = Path.Combine(dataRoot, "cache", "appearance.json");
                string appLong = MigrationEngine.LongPath(appPath);
                if (!File.Exists(appLong) && !string.IsNullOrEmpty(uiLanguage))
                {
                    MigrationEngine.RetryIo(delegate { Directory.CreateDirectory(MigrationEngine.LongPath(Path.GetDirectoryName(appPath))); });
                    MigrationEngine.RetryIo(delegate
                    {
                        File.WriteAllText(appLong, ser.Serialize(new Dictionary<string, object>
                        {
                            { "ui_language", uiLanguage }
                        }), utf8NoBom);
                    });
                }
            }
            catch (Exception ex)
            {
                SetupLog.Warn("CONFIG", "WriteInitialConfigIfNeeded failed: " + ex.Message);
            }
        }

        private static Dictionary<string, object> ConfigSection(Dictionary<string, object> cfg, string name)
        {
            object value;
            if (cfg.TryGetValue(name, out value) && value is Dictionary<string, object>)
                return (Dictionary<string, object>)value;
            var section = new Dictionary<string, object>();
            cfg[name] = section;
            return section;
        }

        internal static string UninstallKey
        {
            get
            {
                const string path = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\VWA";
                Guid testId;
                if (Environment.GetEnvironmentVariable("VWA_TESTING") == "1" &&
                    Guid.TryParse(Environment.GetEnvironmentVariable("VWA_TEST_ARP_ID"), out testId))
                    return path + "-Test-" + testId.ToString("N");
                return path;
            }
        }

        public static void CreateShortcutsAndUninstall(string targetDir, string version, bool startMenu, bool desktop)
        {
            bool isSplit = File.Exists(Path.Combine(DiskPlanner.StripExtendedPrefix(targetDir), "layout.json"));
            CreateShortcutsAndUninstall(targetDir, version, startMenu, desktop, "user", isSplit);
        }

        public static void CreateShortcutsAndUninstall(
            string targetDir, string version, bool startMenu, bool desktop, string installMode, bool isSplit)
        {
            if (Environment.GetEnvironmentVariable("VWA_TESTING") == "1" &&
                Environment.GetEnvironmentVariable("VWA_TEST_SKIP_REGISTRATION") == "1") return;

            // Portable mode must NEVER write ARP registry keys or Windows shortcuts.
            if (string.Equals(installMode, "portable", StringComparison.OrdinalIgnoreCase))
            {
                SetupLog.Info("WIN", "Portable mode: skipping ARP registration and shortcuts.");
                return;
            }

            string cleanDir = DiskPlanner.StripExtendedPrefix(Path.GetFullPath(targetDir));
            string vwaExe = Path.Combine(cleanDir, "VWA.exe");
            string setupExe = Path.Combine(cleanDir, InstallLayout.SetupFile);
            string appRoot = isSplit ? Path.Combine(cleanDir, InstallLayout.AppSubdir) : cleanDir;
            string diagBat = Path.Combine(appRoot, "tools", "Start-Diagnostics.bat");
            string iconCandidate = Path.Combine(appRoot, "assets", "app.ico");
            string iconPath = File.Exists(iconCandidate) ? iconCandidate : vwaExe;

            string startMenuDir = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.Programs), "VWA");
            string desktopLnk = Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "VWA.lnk");

            if (startMenu)
            {
                Directory.CreateDirectory(startMenuDir);
                CreateShortcut(Path.Combine(startMenuDir, "VWA.lnk"), vwaExe, cleanDir, iconPath, "VWA - Vocaloid Workflow Assistant");
                if (File.Exists(diagBat))
                    CreateShortcut(Path.Combine(startMenuDir, "VWA Diagnostics.lnk"), diagBat, cleanDir, iconPath, "VWA Diagnostics");
            }
            if (desktop)
            {
                CreateShortcut(desktopLnk, vwaExe, cleanDir, iconPath, "VWA - Vocaloid Workflow Assistant");
            }

            string uninstallCmd;
            string quietUninstallCmd;
            if (isSplit && File.Exists(setupExe))
            {
                uninstallCmd = "\"" + setupExe + "\" --uninstall";
                quietUninstallCmd = "\"" + setupExe + "\" --uninstall --quiet";
            }
            else
            {
                string uninstDir = Path.Combine(appRoot, "tools");
                Directory.CreateDirectory(uninstDir);
                string uninstBatch = Path.Combine(uninstDir, "Uninstall-VWA.cmd");
                string script =
                    "@echo off\r\n" +
                    "chcp 65001 >nul\r\n" +
                    "echo Removing VWA shortcuts and registration (preserving jobs, config.json, user-presets, accounts, and optional models)...\r\n" +
                    "rmdir /s /q \"%APPDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\VWA\" 2>nul\r\n" +
                    "del /f /q \"%USERPROFILE%\\Desktop\\VWA.lnk\" 2>nul\r\n" +
                    "reg delete \"HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\VWA\" /f >nul 2>&1\r\n" +
                    "echo Done. Your personal data in \"" + cleanDir + "\" has been preserved.\r\n";
                File.WriteAllText(uninstBatch, script, new UTF8Encoding(false));
                uninstallCmd = "cmd.exe /c \"" + uninstBatch + "\"";
                quietUninstallCmd = uninstallCmd;
            }

            try
            {
                using (RegistryKey key = Registry.CurrentUser.CreateSubKey(UninstallKey))
                {
                    if (key != null)
                    {
                        key.SetValue("DisplayName", "VWA - Vocaloid Workflow Assistant");
                        key.SetValue("DisplayVersion", version);
                        key.SetValue("Publisher", "Transilent");
                        key.SetValue("InstallLocation", cleanDir);
                        key.SetValue("DisplayIcon", iconPath);
                        key.SetValue("URLInfoAbout", "https://github.com/" + ReleaseCatalog.Repo);
                        key.SetValue("UninstallString", uninstallCmd);
                        key.SetValue("QuietUninstallString", quietUninstallCmd);
                        key.SetValue("NoModify", 1, RegistryValueKind.DWord);
                        key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
                    }
                }
            }
            catch (Exception ex)
            {
                SetupLog.Warn("ARP", "Failed registering HKCU Uninstall key: " + ex.Message);
            }
        }

        public static bool LaunchVwa(string targetDir)
        {
            string cleanDir = DiskPlanner.StripExtendedPrefix(targetDir ?? "");
            string exe = Path.Combine(cleanDir, "VWA.exe");
            if (!File.Exists(exe)) return false;
            var psi = new ProcessStartInfo(exe)
            {
                WorkingDirectory = cleanDir,
                UseShellExecute = true
            };
            Process.Start(psi);
            return true;
        }

        public static void OpenFolder(string dir)
        {
            string cleanDir = DiskPlanner.StripExtendedPrefix(dir ?? "");
            if (Directory.Exists(cleanDir))
                Process.Start(new ProcessStartInfo("explorer.exe", "\"" + cleanDir + "\"") { UseShellExecute = true });
        }

        public static void OpenUrl(string url)
        {
            if (!string.IsNullOrEmpty(url) && (url.StartsWith("https://", StringComparison.OrdinalIgnoreCase) || url.StartsWith("http://", StringComparison.OrdinalIgnoreCase)))
                Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
        }

        // --- Modern Vista+ Explorer Folder Picker (COM IFileOpenDialog) ---
        public static string PickFolder(Window owner, string initialDir)
        {
            return PickFolder(owner, I18n.T("install_dir"), initialDir);
        }

        public static string PickFolder(Window owner, string title, string initialDir)
        {
            try
            {
                var dialog = (IFileOpenDialog)new FileOpenDialogClass();
                try
                {
                    uint options;
                    dialog.GetOptions(out options);
                    dialog.SetOptions(options | 0x00000020u | 0x00000040u); // FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM
                    dialog.SetTitle(title ?? "");
                    string cleanInit = DiskPlanner.StripExtendedPrefix(initialDir ?? "");
                    if (!string.IsNullOrEmpty(cleanInit) && Directory.Exists(cleanInit))
                    {
                        IShellItem initItem;
                        Guid iid = typeof(IShellItem).GUID;
                        if (SHCreateItemFromParsingName(cleanInit, IntPtr.Zero, ref iid, out initItem) == 0 && initItem != null)
                        {
                            dialog.SetFolder(initItem);
                            Marshal.ReleaseComObject(initItem);
                        }
                    }
                    IntPtr hwnd = owner != null ? new WindowInteropHelper(owner).Handle : IntPtr.Zero;
                    if (dialog.Show(hwnd) == 0)
                    {
                        IShellItem item;
                        dialog.GetResult(out item);
                        if (item != null)
                        {
                            try
                            {
                                string path;
                                item.GetDisplayName(0x80058000u, out path); // SIGDN_FILESYSPATH
                                return DiskPlanner.StripExtendedPrefix(path ?? "");
                            }
                            finally { Marshal.ReleaseComObject(item); }
                        }
                    }
                    return "";
                }
                finally { Marshal.ReleaseComObject(dialog); }
            }
            catch (Exception) { return ""; }
        }

        // --- Native COM IShellLinkW shortcut creator (zero WScript dependency) ---
        private static void CreateShortcut(string lnkPath, string targetPath, string workingDir, string iconPath, string description)
        {
            try
            {
                var link = (IShellLinkW)new ShellLinkClass();
                try
                {
                    link.SetPath(DiskPlanner.StripExtendedPrefix(targetPath));
                    link.SetWorkingDirectory(DiskPlanner.StripExtendedPrefix(workingDir));
                    link.SetDescription(description);
                    if (!string.IsNullOrEmpty(iconPath)) link.SetIconLocation(DiskPlanner.StripExtendedPrefix(iconPath), 0);
                    ((IPersistFile)link).Save(lnkPath, false);
                }
                finally { Marshal.ReleaseComObject(link); }
            }
            catch (Exception) { }
        }

        [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
        private static extern int SHCreateItemFromParsingName(string pszPath, IntPtr pbc, ref Guid riid, out IShellItem ppv);

        [ComImport, Guid("DC1C5A9C-E88A-4dde-A5A1-60F82A20AEF7")]
        private class FileOpenDialogClass { }

        [ComImport, Guid("d57c7288-d4ad-4768-be02-9d969532d960"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        private interface IFileOpenDialog
        {
            [PreserveSig] int Show(IntPtr parent);
            void SetFileTypes(uint cFileTypes, IntPtr rgFilterSpec);
            void SetFileTypeIndex(uint iFileType);
            void GetFileTypeIndex(out uint piFileType);
            void Advise(IntPtr pfde, out uint pdwCookie);
            void Unadvise(uint dwCookie);
            void SetOptions(uint fos);
            void GetOptions(out uint pfos);
            void SetDefaultFolder(IShellItem psi);
            void SetFolder(IShellItem psi);
            void GetFolder(out IShellItem ppsi);
            void GetCurrentSelection(out IShellItem ppsi);
            void SetFileName([MarshalAs(UnmanagedType.LPWStr)] string pszName);
            void GetFileName([MarshalAs(UnmanagedType.LPWStr)] out string pszName);
            void SetTitle([MarshalAs(UnmanagedType.LPWStr)] string pszTitle);
            void SetOkButtonLabel([MarshalAs(UnmanagedType.LPWStr)] string pszText);
            void SetFileNameLabel([MarshalAs(UnmanagedType.LPWStr)] string pszLabel);
            void GetResult(out IShellItem ppsi);
        }

        [ComImport, Guid("43826D1E-E718-42EE-BC55-A1E261C37BFE"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        private interface IShellItem
        {
            void BindToHandler(IntPtr pbc, ref Guid bhid, ref Guid riid, out IntPtr ppv);
            void GetParent(out IShellItem ppsi);
            void GetDisplayName(uint sigdnName, [MarshalAs(UnmanagedType.LPWStr)] out string ppszName);
            void GetAttributes(uint sfgaoMask, out uint psfgaoAttribs);
            void Compare(IShellItem psi, uint hint, out int piOrder);
        }

        [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
        private class ShellLinkClass { }

        [ComImport, Guid("000214F9-0000-0000-C000-000000000046"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
        private interface IShellLinkW
        {
            void GetPath([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszFile, int cchMaxPath, IntPtr pfd, uint fFlags);
            void GetIDList(out IntPtr ppidl);
            void SetIDList(IntPtr pidl);
            void GetDescription([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszName, int cchMaxName);
            void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string pszName);
            void GetWorkingDirectory([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszDir, int cchMaxPath);
            void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string pszDir);
            void GetArguments([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszArgs, int cchMaxPath);
            void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string pszArgs);
            void GetHotkey(out ushort pwHotkey);
            void SetHotkey(ushort wHotkey);
            void GetShowCmd(out int piShowCmd);
            void SetShowCmd(int iShowCmd);
            void GetIconLocation([Out, MarshalAs(UnmanagedType.LPWStr)] StringBuilder pszIconPath, int cchIconPath, out int piIcon);
            void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string pszIconPath, int iIcon);
            void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string pszPathRel, uint dwReserved);
            void Resolve(IntPtr hwnd, uint fFlags);
            void SetPath([MarshalAs(UnmanagedType.LPWStr)] string pszFile);
        }
    }
}
