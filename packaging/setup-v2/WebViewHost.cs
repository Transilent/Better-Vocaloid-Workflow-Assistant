using System;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace VwaSetupWebView
{
    public static class WebViewHostLauncher
    {
        private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
        private const int DWMWA_USE_IMMERSIVE_DARK_MODE_PRE20H1 = 19;
        private const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
        private const int DWMWA_CAPTION_COLOR = 35;
        private const int DWMWA_TEXT_COLOR = 36;
        private const int DWMWCP_ROUND = 2;

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        [DllImport("user32.dll")]
        private static extern uint GetDpiForWindow(IntPtr hwnd);

        private static bool _loaderPathSet;

        private static void EnsureLoaderPath(string loaderDir)
        {
            if (_loaderPathSet) return;
            if (!string.IsNullOrEmpty(loaderDir) && Directory.Exists(loaderDir))
            {
                try
                {
                    CoreWebView2Environment.SetLoaderDllFolderPath(loaderDir);
                }
                catch (InvalidOperationException) { }
            }
            _loaderPathSet = true;
        }

        public static bool IsRuntimeAvailable(string loaderDir, out string version)
        {
            version = "";
            try
            {
                EnsureLoaderPath(loaderDir);
                version = CoreWebView2Environment.GetAvailableBrowserVersionString();
                return !string.IsNullOrWhiteSpace(version);
            }
            catch (Exception)
            {
                version = "";
                return false;
            }
        }

        private static void ApplyDwmChrome(IntPtr hwnd, bool dark)
        {
            if (hwnd == IntPtr.Zero) return;
            try
            {
                int darkVal = dark ? 1 : 0;
                if (DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, ref darkVal, sizeof(int)) != 0)
                    DwmSetWindowAttribute(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE_PRE20H1, ref darkVal, sizeof(int));
                int corner = DWMWCP_ROUND;
                DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ref corner, sizeof(int));
                int cap = dark ? 0x0015100E : 0x00FAF6F5; // BGR: #0E1015 / #F5F6FA
                int txt = dark ? 0x00F9F4F3 : 0x001F1816;
                DwmSetWindowAttribute(hwnd, DWMWA_CAPTION_COLOR, ref cap, sizeof(int));
                DwmSetWindowAttribute(hwnd, DWMWA_TEXT_COLOR, ref txt, sizeof(int));
            }
            catch (Exception) { }
        }

        private static Size ScaleDip(IntPtr hwnd, int dipW, int dipH)
        {
            double scale = 1.0;
            try
            {
                uint dpi = GetDpiForWindow(hwnd);
                if (dpi >= 96 && dpi <= 480) scale = dpi / 96.0;
            }
            catch (Exception) { }
            return new Size((int)Math.Round(dipW * scale), (int)Math.Round(dipH * scale));
        }

        public static int RunWizard(
            string webDir,
            string udfDir,
            string loaderDir,
            string sessionToken,
            string initialStateJson,
            Func<string, string, string> handleRpc,
            Func<string, bool> checkOrigin,
            Action<Action<string>, Action<string>, Action<bool>> bindCallbacks,
            string capturePngPath,
            int captureStep,
            string theme,
            string lang,
            int widthDip,
            int heightDip)
        {
            bool captureMode = !string.IsNullOrWhiteSpace(capturePngPath);
            bool dark = !string.Equals(theme, "light", StringComparison.OrdinalIgnoreCase);
            int exitCode = 0;

            Application.EnableVisualStyles();

            using (var form = new Form())
            using (var webView = new WebView2())
            {
                form.Text = "VWA Setup";
                form.StartPosition = FormStartPosition.CenterScreen;
                form.FormBorderStyle = FormBorderStyle.Sizable;
                form.MaximizeBox = true;
                form.MinimizeBox = true;
                form.BackColor = dark ? Color.FromArgb(14, 16, 21) : Color.FromArgb(245, 246, 250);
                form.ClientSize = new Size(widthDip, heightDip);
                form.MinimumSize = new Size(640, 480);

                string iconPng = Path.Combine(webDir, "app.png");
                if (File.Exists(iconPng))
                {
                    try
                    {
                        using (var bmp = new Bitmap(iconPng))
                        {
                            IntPtr hIcon = bmp.GetHicon();
                            form.Icon = Icon.FromHandle(hIcon);
                        }
                    }
                    catch (Exception) { }
                }

                webView.Dock = DockStyle.Fill;
                webView.DefaultBackgroundColor = form.BackColor;
                form.Controls.Add(webView);

                bool uiReadySignalled = false;
                bool navigationCompleted = false;
                bool captureStarted = false;
                TaskCompletionSource<bool> readyTcs = new TaskCompletionSource<bool>();

                Action<string> pushEvent = delegate (string jsonMsg)
                {
                    if (form.IsDisposed || webView.IsDisposed) return;
                    try
                    {
                        form.BeginInvoke(new Action(delegate
                        {
                            try
                            {
                                if (webView.CoreWebView2 != null)
                                    webView.CoreWebView2.PostWebMessageAsJson(jsonMsg);
                            }
                            catch (Exception) { }
                        }));
                    }
                    catch (Exception) { }
                };

                Action<string> winAction = delegate (string act)
                {
                    if (form.IsDisposed) return;
                    try
                    {
                        form.BeginInvoke(new Action(delegate
                        {
                            if (act == "close") form.Close();
                            else if (act == "minimize") form.WindowState = FormWindowState.Minimized;
                        }));
                    }
                    catch (Exception) { }
                };

                Action<bool> onThemeChanged = delegate (bool isDark)
                {
                    if (form.IsDisposed) return;
                    try
                    {
                        form.BeginInvoke(new Action(delegate
                        {
                            form.BackColor = isDark ? Color.FromArgb(14, 16, 21) : Color.FromArgb(245, 246, 250);
                            ApplyDwmChrome(form.Handle, isDark);
                        }));
                    }
                    catch (Exception) { }
                };

                bindCallbacks(pushEvent, winAction, onThemeChanged);

                Action maybeStartCapture = delegate
                {
                    if (!captureMode || captureStarted || !navigationCompleted || !uiReadySignalled) return;
                    captureStarted = true;
                    Task ignored = PerformCaptureAsync(form, webView, capturePngPath, delegate (int code)
                    {
                        exitCode = code;
                        if (!form.IsDisposed) form.Close();
                    });
                };

                form.HandleCreated += delegate
                {
                    ApplyDwmChrome(form.Handle, dark);
                    form.ClientSize = ScaleDip(form.Handle, widthDip, heightDip);
                };

                form.Shown += async delegate
                {
                    try
                    {
                        ApplyDwmChrome(form.Handle, dark);
                        EnsureLoaderPath(loaderDir);

                        var envOpts = new CoreWebView2EnvironmentOptions("--disable-features=msWebOOUI,msPdfOOUI");
                        CoreWebView2Environment env = await CoreWebView2Environment.CreateAsync(null, udfDir, envOpts);
                        await webView.EnsureCoreWebView2Async(env);

                        CoreWebView2 core = webView.CoreWebView2;
                        core.Settings.AreDevToolsEnabled = false;
                        core.Settings.AreDefaultContextMenusEnabled = false;
                        core.Settings.AreHostObjectsAllowed = false;
                        core.Settings.IsStatusBarEnabled = false;
                        core.Settings.IsZoomControlEnabled = false;
                        core.Settings.IsBuiltInErrorPageEnabled = false;
                        core.Settings.IsWebMessageEnabled = true;

                        core.SetVirtualHostNameToFolderMapping(
                            "setup.vwa.invalid",
                            webDir,
                            CoreWebView2HostResourceAccessKind.DenyCors);

                        core.NavigationStarting += delegate (object s, CoreWebView2NavigationStartingEventArgs e)
                        {
                            if (!checkOrigin(e.Uri))
                                e.Cancel = true;
                        };
                        core.NewWindowRequested += delegate (object s, CoreWebView2NewWindowRequestedEventArgs e)
                        {
                            e.Handled = true;
                        };

                        string bootScript =
                            "window.__VWA_SETUP_BOOT__ = {" +
                            "session: " + JsString(sessionToken) + "," +
                            "initialState: " + (string.IsNullOrWhiteSpace(initialStateJson) ? "{}" : initialStateJson) + "," +
                            "captureMode: " + (captureMode ? "true" : "false") + "," +
                            "captureStep: " + captureStep + "," +
                            "theme: " + JsString(theme) + "," +
                            "lang: " + JsString(lang) +
                            "};";
                        await core.AddScriptToExecuteOnDocumentCreatedAsync(bootScript);

                        core.WebMessageReceived += delegate (object s, CoreWebView2WebMessageReceivedEventArgs e)
                        {
                            string origin = e.Source ?? "";
                            string payload = e.WebMessageAsJson ?? "";
                            if (payload.IndexOf("\"ui.ready\"", StringComparison.Ordinal) >= 0)
                            {
                                uiReadySignalled = true;
                                readyTcs.TrySetResult(true);
                            }
                            string response = handleRpc(payload, origin);
                            try { core.PostWebMessageAsJson(response); } catch (Exception) { }
                            maybeStartCapture();
                        };

                        core.NavigationCompleted += delegate (object s, CoreWebView2NavigationCompletedEventArgs e)
                        {
                            if (!e.IsSuccess)
                            {
                                exitCode = 2;
                                if (captureMode && !form.IsDisposed) form.Close();
                                return;
                            }
                            navigationCompleted = true;
                            maybeStartCapture();
                        };

                        core.Navigate("https://setup.vwa.invalid/index.html");

                        if (captureMode)
                        {
                            // Safety deadline so --capture-png never hangs indefinitely.
                            Task timeout = Task.Delay(15000);
                            Task done = await Task.WhenAny(readyTcs.Task, timeout);
                            if (done == timeout && !captureStarted)
                            {
                                exitCode = 3;
                                if (!form.IsDisposed) form.Close();
                            }
                        }
                    }
                    catch (Exception ex)
                    {
                        Console.Error.WriteLine("WEBVIEW2_INIT_ERROR: " + ex);
                        exitCode = 4;
                        if (!form.IsDisposed) form.Close();
                    }
                };

                Application.Run(form);
            }

            return exitCode;
        }

        private static async Task PerformCaptureAsync(Form form, WebView2 webView, string capturePngPath, Action<int> done)
        {
            try
            {
                if (webView.CoreWebView2 == null) { done(5); return; }
                // Wait for document.fonts.ready + 2 animation frames to guarantee crisp layout & text rendering.
                await webView.CoreWebView2.ExecuteScriptAsync(
                    "(async () => { if (document.fonts && document.fonts.ready) await document.fonts.ready; " +
                    "await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))); return true; })()");
                await Task.Delay(120);

                string parent = Path.GetDirectoryName(capturePngPath);
                if (!string.IsNullOrEmpty(parent)) Directory.CreateDirectory(parent);
                using (var fs = new FileStream(capturePngPath, FileMode.Create, FileAccess.Write, FileShare.None))
                {
                    await webView.CoreWebView2.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, fs);
                }
                Console.WriteLine("CAPTURE_WEBVIEW2_OK path=" + capturePngPath);
                done(0);
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("CAPTURE_WEBVIEW2_ERROR: " + ex.Message);
                done(6);
            }
        }

        private static string JsString(string s)
        {
            if (s == null) return "\"\"";
            return "\"" + s.Replace("\\", "\\\\").Replace("\"", "\\\"").Replace("\r", "\\r").Replace("\n", "\\n") + "\"";
        }
    }
}
