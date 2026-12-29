using System;
using System.Collections;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Web.Script.Serialization;

namespace VwaOnlineInstaller
{
    internal static class WebViewBootstrap
    {
        private static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 4 * 1024 * 1024 };
        private static string _resolvedCacheDir = "";
        private static bool _resolverInstalled;

        public static bool HasEmbeddedWebViewHost()
        {
            Assembly asm = Assembly.GetExecutingAssembly();
            return asm.GetManifestResourceInfo("VwaSetup.Wv2.VwaSetupWebViewHost.dll") != null
                && asm.GetManifestResourceInfo("VwaSetup.Wv2.Microsoft.Web.WebView2.Core.dll") != null
                && asm.GetManifestResourceInfo("VwaSetup.Wv2.Microsoft.Web.WebView2.WinForms.dll") != null
                && asm.GetManifestResourceInfo("VwaSetup.Wv2.WebView2Loader.dll") != null;
        }

        public static bool TryRunWebViewWizard(
            SetupIpcController ipc,
            string capturePngPath,
            int initialStep,
            string theme,
            string lang,
            out string failureReason)
        {
            failureReason = "";
            if (!HasEmbeddedWebViewHost())
            {
                failureReason = "WebView2 adapter is not embedded in this build (-NoWebView2).";
                return false;
            }

            string udfDir = "";
            try
            {
                string cacheDir, webDir;
                ExtractAndVerifyAssets(out cacheDir, out webDir);
                InstallAssemblyResolver(cacheDir);

                string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                udfDir = Path.Combine(localApp, "VWA", "cache", "setup-wv2", "udf", Guid.NewGuid().ToString("N").Substring(0, 12));
                Directory.CreateDirectory(udfDir);

                string hostDll = Path.Combine(cacheDir, "VwaSetupWebViewHost.dll");
                Assembly hostAsm = Assembly.LoadFrom(hostDll);
                Type launcher = hostAsm.GetType("VwaSetupWebView.WebViewHostLauncher", true);

                MethodInfo checkRuntime = launcher.GetMethod("IsRuntimeAvailable", BindingFlags.Public | BindingFlags.Static);
                object[] checkArgs = new object[] { cacheDir, null };
                bool runtimeOk = (bool)checkRuntime.Invoke(null, checkArgs);
                string runtimeVersion = checkArgs[1] as string ?? "";
                if (!runtimeOk)
                {
                    failureReason = "Microsoft Edge WebView2 Runtime is not installed on this machine.";
                    SetupLog.Warn("WV2", failureReason);
                    return false;
                }
                SetupLog.Info("WV2", "Detected Edge WebView2 Runtime " + runtimeVersion);

                MethodInfo runMethod = launcher.GetMethod("RunWizard", BindingFlags.Public | BindingFlags.Static);
                Func<string, string, string> handleRpc = delegate (string rawJson, string origin)
                {
                    return ipc.HandleRpc(rawJson, origin);
                };
                Func<string, bool> checkOrigin = delegate (string origin)
                {
                    return SetupIpcController.IsAllowedOrigin(origin);
                };
                Func<string, string> pickFolder = delegate (string initialDir)
                {
                    return WindowsIntegration.PickFolder(null, I18n.T("install_dir"), initialDir);
                };
                Action<Action<string>, Action<string>, Action<bool>> bindCallbacks =
                    delegate (Action<string> pushEvent, Action<string> winAction, Action<bool> themeChanged)
                    {
                        ipc.BindHost(pushEvent, winAction, pickFolder, themeChanged);
                    };

                string initialStateJson = ipc.BuildInitialStateJson(initialStep);
                object rcObj = runMethod.Invoke(null, new object[]
                {
                    webDir,
                    udfDir,
                    cacheDir,
                    ipc.SessionToken,
                    initialStateJson,
                    handleRpc,
                    checkOrigin,
                    bindCallbacks,
                    capturePngPath ?? "",
                    initialStep,
                    theme ?? "dark",
                    lang ?? I18n.CurrentLanguage,
                    680,
                    500
                });
                int rc = rcObj is int ? (int)rcObj : 1;
                if (rc != 0)
                {
                    failureReason = "WebView2 host exited with code " + rc;
                    SetupLog.Warn("WV2", failureReason);
                    return false;
                }
                return true;
            }
            catch (TargetInvocationException tie)
            {
                Exception inner = tie.InnerException ?? tie;
                failureReason = inner.GetType().Name + ": " + inner.Message;
                SetupLog.Error("WV2", "WebView2 host failed: " + inner);
                return false;
            }
            catch (Exception ex)
            {
                failureReason = ex.GetType().Name + ": " + ex.Message;
                SetupLog.Error("WV2", "WebView2 bootstrap failed: " + ex);
                return false;
            }
            finally
            {
                if (!string.IsNullOrEmpty(udfDir) && Directory.Exists(udfDir))
                {
                    try { MigrationEngine.SafeDeleteTree(udfDir); } catch (Exception) { }
                }
            }
        }

        private static void InstallAssemblyResolver(string cacheDir)
        {
            _resolvedCacheDir = cacheDir;
            if (_resolverInstalled) return;
            _resolverInstalled = true;
            AppDomain.CurrentDomain.AssemblyResolve += delegate (object sender, ResolveEventArgs args)
            {
                try
                {
                    string name = new AssemblyName(args.Name).Name;
                    if (string.Equals(name, "Microsoft.Web.WebView2.Core", StringComparison.OrdinalIgnoreCase)
                        || string.Equals(name, "Microsoft.Web.WebView2.WinForms", StringComparison.OrdinalIgnoreCase)
                        || string.Equals(name, "VwaSetupWebViewHost", StringComparison.OrdinalIgnoreCase))
                    {
                        string candidate = Path.Combine(_resolvedCacheDir, name + ".dll");
                        if (File.Exists(candidate)) return Assembly.LoadFrom(candidate);
                    }
                }
                catch (Exception) { }
                return null;
            };
        }

        private static void ExtractAndVerifyAssets(out string cacheDir, out string webDir)
        {
            Assembly asm = Assembly.GetExecutingAssembly();
            var expectedHashes = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            using (Stream lockStream = asm.GetManifestResourceStream("VwaSetup.WebView2Lock.json"))
            {
                if (lockStream == null) throw new InvalidDataException("Missing embedded WebView2 lock manifest.");
                using (var reader = new StreamReader(lockStream, Encoding.UTF8))
                {
                    var doc = Json.DeserializeObject(reader.ReadToEnd()) as Dictionary<string, object>;
                    object filesObj;
                    if (doc != null && doc.TryGetValue("files", out filesObj) && filesObj is IEnumerable)
                    {
                        foreach (object row in (IEnumerable)filesObj)
                        {
                            var f = row as Dictionary<string, object>;
                            if (f == null) continue;
                            expectedHashes[ReleaseCatalog.GetString(f, "name")] = ReleaseCatalog.GetString(f, "sha256").ToLowerInvariant();
                        }
                    }
                }
            }

            // Build content-addressed cache key from embedded DLLs + web resources
            string[] allResources =
            {
                "VwaSetup.Wv2.VwaSetupWebViewHost.dll",
                "VwaSetup.Wv2.Microsoft.Web.WebView2.Core.dll",
                "VwaSetup.Wv2.Microsoft.Web.WebView2.WinForms.dll",
                "VwaSetup.Wv2.WebView2Loader.dll",
                "VwaSetup.Web.index.html",
                "VwaSetup.Web.setup.css",
                "VwaSetup.Web.setup.js",
                "VwaSetup.AppIcon.png"
            };
            string fingerprint;
            using (var sha = SHA256.Create())
            {
                foreach (string res in allResources)
                {
                    byte[] data = ReadResourceBytes(asm, res);
                    sha.TransformBlock(data, 0, data.Length, null, 0);
                }
                sha.TransformFinalBlock(new byte[0], 0, 0);
                fingerprint = ToHex(sha.Hash).Substring(0, 12);
            }

            string localApp = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            cacheDir = Path.Combine(localApp, "VWA", "cache", "setup-wv2", fingerprint);
            webDir = Path.Combine(cacheDir, "web");
            Directory.CreateDirectory(cacheDir);
            Directory.CreateDirectory(webDir);

            // Extract & strictly verify the 3 locked Microsoft WebView2 binaries + our host DLL
            string[,] dllMap =
            {
                { "VwaSetup.Wv2.VwaSetupWebViewHost.dll", "VwaSetupWebViewHost.dll" },
                { "VwaSetup.Wv2.Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.Core.dll" },
                { "VwaSetup.Wv2.Microsoft.Web.WebView2.WinForms.dll", "Microsoft.Web.WebView2.WinForms.dll" },
                { "VwaSetup.Wv2.WebView2Loader.dll", "WebView2Loader.dll" }
            };
            for (int i = 0; i < dllMap.GetLength(0); i++)
            {
                string resName = dllMap[i, 0];
                string fileName = dllMap[i, 1];
                byte[] bytes = ReadResourceBytes(asm, resName);
                string embeddedSha = ComputeBytesSha256(bytes);
                string pinned;
                if (expectedHashes.TryGetValue(fileName, out pinned) && !string.Equals(embeddedSha, pinned, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("Embedded WebView2 binary SHA-256 mismatch for " + fileName);
                EnsureFileWithSha256(Path.Combine(cacheDir, fileName), bytes, embeddedSha);
            }

            // Extract web assets + icon
            string[,] webMap =
            {
                { "VwaSetup.Web.index.html", "index.html" },
                { "VwaSetup.Web.setup.css", "setup.css" },
                { "VwaSetup.Web.setup.js", "setup.js" },
                { "VwaSetup.AppIcon.png", "app.png" }
            };
            for (int i = 0; i < webMap.GetLength(0); i++)
            {
                byte[] bytes = ReadResourceBytes(asm, webMap[i, 0]);
                EnsureFileWithSha256(Path.Combine(webDir, webMap[i, 1]), bytes, ComputeBytesSha256(bytes));
            }
        }

        private static byte[] ReadResourceBytes(Assembly asm, string name)
        {
            using (Stream s = asm.GetManifestResourceStream(name))
            {
                if (s == null) throw new InvalidDataException("Missing embedded resource: " + name);
                using (var ms = new MemoryStream())
                {
                    s.CopyTo(ms);
                    return ms.ToArray();
                }
            }
        }

        private static void EnsureFileWithSha256(string path, byte[] data, string expectedSha)
        {
            if (File.Exists(path))
            {
                try
                {
                    string existingSha = ComputeBytesSha256(File.ReadAllBytes(path));
                    if (string.Equals(existingSha, expectedSha, StringComparison.OrdinalIgnoreCase))
                        return;
                }
                catch (Exception) { }
            }
            string tmp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try
            {
                File.WriteAllBytes(tmp, data);
                MigrationEngine.RetryIo(delegate
                {
                    if (File.Exists(path)) File.Replace(tmp, path, null);
                    else File.Move(tmp, path);
                });
            }
            finally
            {
                try { if (File.Exists(tmp)) File.Delete(tmp); } catch (Exception) { }
            }
        }

        private static string ComputeBytesSha256(byte[] data)
        {
            using (var sha = SHA256.Create()) return ToHex(sha.ComputeHash(data));
        }

        private static string ToHex(byte[] bytes)
        {
            var sb = new StringBuilder(bytes.Length * 2);
            for (int i = 0; i < bytes.Length; i++) sb.Append(bytes[i].ToString("x2"));
            return sb.ToString();
        }
    }
}
