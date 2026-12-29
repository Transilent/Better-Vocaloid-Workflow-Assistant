#if NET6_0_OR_GREATER
#nullable disable
#endif
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Runtime.Serialization;
using System.Runtime.Serialization.Json;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;

[DataContract]
internal sealed class InstallLayout
{
    [DataMember(Name = "schema")] public object Schema { get; set; }
    [DataMember(Name = "product")] public string Product { get; set; }
    [DataMember(Name = "mode")] public string Mode { get; set; }
    [DataMember(Name = "app")] public string App { get; set; }
    [DataMember(Name = "data")] public string Data { get; set; }
    [DataMember(Name = "components")] public string Components { get; set; }
    [DataMember(Name = "jobs")] public string Jobs { get; set; }
    [DataMember(Name = "maintenance")] public string Maintenance { get; set; }
    [DataMember(Name = "launcher")] public string Launcher { get; set; }
    [DataMember(Name = "setup")] public string Setup { get; set; }

    internal static InstallLayout Read(string root)
    {
        string marker = Path.Combine(root, "layout.json");
        if (!File.Exists(marker) && !Directory.Exists(marker)) return null;
        RejectLink(marker);
        InstallLayout layout;
        using (var input = new MemoryStream(Encoding.UTF8.GetBytes(File.ReadAllText(marker))))
            layout = (InstallLayout)new DataContractJsonSerializer(typeof(InstallLayout)).ReadObject(input);
        if (layout == null || !Object.Equals(layout.Schema, 2) || layout.Product != "Transilent.VWA"
            || (layout.Mode != "portable" && layout.Mode != "user")
            || layout.App != "app" || layout.Data != "data" || layout.Components != "components-data"
            || layout.Jobs != "jobs" || layout.Maintenance != ".vwa"
            || layout.Launcher != "VWA.exe" || layout.Setup != "VWA-Setup.exe")
            throw new InvalidDataException("Invalid layout.json");
        foreach (string name in new[] { layout.App, layout.Data, layout.Components, layout.Jobs,
                                        layout.Maintenance, layout.Launcher, layout.Setup })
            RejectLink(Path.Combine(root, name));
        return layout;
    }

    private static void RejectLink(string path)
    {
        try
        {
            if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
                throw new InvalidDataException("Invalid layout link: " + path);
        }
        catch (FileNotFoundException) { }
        catch (DirectoryNotFoundException) { }
    }
}

[DataContract]
internal sealed class SplashMessage
{
    [DataMember(Name = "cmd")] public string Command { get; set; }
    [DataMember(Name = "pct")] public int Percent { get; set; }
    [DataMember(Name = "text")] public string Text { get; set; }
}

// The launcher waits for Python on its main thread. Only the STA thread touches GDI.
internal sealed class SplashSession : IDisposable
{
    private readonly Stopwatch clock = Stopwatch.StartNew();
    private NamedPipeServerStream pipe;
    private volatile bool finished;
    private volatile SplashMessage latest;
    private Thread ui;

    private static NamedPipeServerStream OpenPipe(string name)
    {
#if NET6_0_OR_GREATER
        return new NamedPipeServerStream(name, PipeDirection.In, 1, PipeTransmissionMode.Byte,
            PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly, 8192, 0);
#else
        var security = new PipeSecurity();
        using (var identity = System.Security.Principal.WindowsIdentity.GetCurrent())
            security.AddAccessRule(new PipeAccessRule(identity.User, PipeAccessRights.FullControl,
                System.Security.AccessControl.AccessControlType.Allow));
        return new NamedPipeServerStream(name, PipeDirection.In, 1, PipeTransmissionMode.Byte,
            PipeOptions.Asynchronous, 8192, 0, security);
#endif
    }

    internal static SplashSession Start(string root, string data, string[] args)
    {
        const string variable = "VWA_SPLASH_PIPE";
        Environment.SetEnvironmentVariable(variable, null);
        if (Environment.GetEnvironmentVariable("VWA_NO_SPLASH") == "1" ||
            Environment.GetEnvironmentVariable("VWA_TESTING") == "1" ||
            String.Equals(Environment.GetEnvironmentVariable("QT_QPA_PLATFORM"), "offscreen", StringComparison.OrdinalIgnoreCase) ||
            Array.Exists(args, a => a == "--check" || a == "--smoke-test" ||
                a.StartsWith("--vwa-update-", StringComparison.Ordinal)))
            return null;

        var session = new SplashSession();
        try
        {
            string name;
            using (var process = Process.GetCurrentProcess())
                name = "vwa-splash-" + process.Id + "-" + Guid.NewGuid().ToString("N").Substring(0, 8);
            session.pipe = OpenPipe(name);
            bool existingLock = File.Exists(Path.Combine(data, "cache", "VWA.lock"));
            session.ui = new Thread(() => session.Run(root, data, existingLock));
            session.ui.IsBackground = true;
            session.ui.SetApartmentState(ApartmentState.STA);
            session.ui.Start();
            Task.Run(new Func<Task>(session.ReadMessages));
            Environment.SetEnvironmentVariable(variable, @"\\.\pipe\" + name);
            return session;
        }
        catch (Exception error)
        {
            Trace.WriteLine(error);
            session.Dispose();
            return null;
        }
    }

    private async Task ReadMessages()
    {
        try
        {
            await pipe.WaitForConnectionAsync().ConfigureAwait(false);
            var serializer = new DataContractJsonSerializer(typeof(SplashMessage));
            using (var reader = new StreamReader(pipe, Encoding.UTF8))
            {
                string line;
                while ((line = await reader.ReadLineAsync().ConfigureAwait(false)) != null)
                {
                    if (line.Length > 2048) break;
                    using (var input = new MemoryStream(Encoding.UTF8.GetBytes(line)))
                    {
                        var update = (SplashMessage)serializer.ReadObject(input);
                        if (update == null || update.Command == "ready") break;
                        if (update.Command == "progress" && update.Percent >= 0 && update.Percent <= 100)
                            latest = update;
                    }
                }
            }
        }
        catch (Exception error) { Trace.WriteLine(error); }
        finally { finished = true; }
    }

    private void Run(string root, string data, bool existingLock)
    {
        try
        {
            // A stale lock is reclaimed before Python reports the graphics probe.
            Thread.Sleep(120);
            while (existingLock && !finished && clock.ElapsedMilliseconds < 25000)
            {
                var update = latest;
                if (update != null && update.Percent >= 35) break;
                Thread.Sleep(30);
            }
            if (finished || clock.ElapsedMilliseconds >= 25000) return;
            SplashWindow.EnableDpi();
            using (var form = new SplashWindow(root, data))
            {
                if (!finished && clock.ElapsedMilliseconds < 25000)
                    form.Play(clock, () => latest, () => finished);
            }
        }
        catch (Exception error) { Trace.WriteLine(error); }
        finally { pipe.Dispose(); }
    }

    internal void Finish()
    {
        finished = true;
    }

    public void Dispose()
    {
        Finish();
        if (pipe != null) pipe.Dispose();
        if (ui != null && ui.IsAlive) ui.Join(300);
    }

    internal static bool Preview(string root, string data, string[] args)
    {
        if (args.Length == 0 || (args[0] != "--splash-preview" && args[0] != "--splash-preview-capture"))
            return false;
        SplashWindow.EnableDpi();
        using (var form = new SplashWindow(root, data))
        {
            if (args[0] == "--splash-preview-capture")
            {
                if (args.Length != 2 || !String.Equals(Path.GetExtension(args[1]), ".png", StringComparison.OrdinalIgnoreCase))
                    throw new ArgumentException("Expected a PNG output path.");
                form.CapturePreview(Path.GetFullPath(args[1]));
            }
            else form.Play(Stopwatch.StartNew(), null, null);
        }
        return true;
    }
}

internal sealed class SplashWindow : Form
{
    [DataContract]
    private sealed class Config
    {
        [DataMember(Name = "ui_language")] public string Legacy { get; set; }
        [DataMember(Name = "general")] public General GeneralSettings { get; set; }
    }

    [DataContract]
    private sealed class General
    {
        [DataMember(Name = "language")] public string Language { get; set; }
    }

    private static readonly string[] Stages = {
        "正在启动运行环境", "正在加载核心模块并迁移数据", "正在初始化界面引擎",
        "正在读取配置与工程索引", "正在加载工作区", "工作区已就绪"
    };
    private static readonly int[] Milestones = { 5, 18, 35, 58, 80, 100 };
    private static readonly Color SilverStart = Color.FromArgb(207, 217, 234);
    private static readonly Color IceCyan = Color.FromArgb(125, 218, 245);
    private static readonly Color PeriwinkleEnd = Color.FromArgb(154, 168, 232);
    private static readonly Color Muted = Color.FromArgb(148, 163, 184);
    private readonly Dictionary<string, string> translations;
    private readonly string statusFont;
    private readonly float scale;
    private Bitmap card;
    private string status = Stages[0];
    private float progress = 5;
    private float pulse = 1;

    [DllImport("user32.dll")]
    private static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);

    internal static void EnableDpi()
    {
        try { SetThreadDpiAwarenessContext(new IntPtr(-4)); }
        catch (EntryPointNotFoundException error) { Trace.WriteLine(error); }
    }

    protected override bool ShowWithoutActivation { get { return true; } }

    protected override CreateParams CreateParams
    {
        get
        {
            var parameters = base.CreateParams;
            parameters.ClassStyle |= 0x20000; // CS_DROPSHADOW on Windows 10
            parameters.ExStyle |= 0x08000000; // WS_EX_NOACTIVATE
            return parameters;
        }
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        int round = 2;
        DwmSetWindowAttribute(Handle, 33, ref round, sizeof(int));
    }

    private static T ReadJson<T>(string path) where T : class
    {
        if (!File.Exists(path)) return null;
        try
        {
            using (var input = File.OpenRead(path))
            {
                if (input.Length > 1024 * 1024) return null;
                var options = new DataContractJsonSerializerSettings { UseSimpleDictionaryFormat = true };
                return (T)new DataContractJsonSerializer(typeof(T), options).ReadObject(input);
            }
        }
        catch (Exception error) { Trace.WriteLine(error); return null; }
    }

    internal SplashWindow(string root, string data)
    {
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        StartPosition = FormStartPosition.Manual;
        DoubleBuffered = true;
        using (var screen = Graphics.FromHwnd(IntPtr.Zero)) scale = screen.DpiX / 96f;
        ClientSize = new Size((int)Math.Round(540 * scale), (int)Math.Round(300 * scale));
        var area = Screen.PrimaryScreen.WorkingArea;
        Location = new Point(area.Left + (area.Width - Width) / 2, area.Top + (area.Height - Height) / 2);
        var config = ReadJson<Config>(Path.Combine(data, "config.json"));
        string lang = config == null ? null :
            (config.GeneralSettings == null ? null : config.GeneralSettings.Language) ?? config.Legacy;
        statusFont = lang == "ja" ? "Yu Gothic UI" : lang == "en" ? "Segoe UI" : "Microsoft YaHei UI";
        if (lang == "ja" || lang == "en")
            translations = ReadJson<Dictionary<string, string>>(Path.Combine(root, "assets", "i18n", lang, "common.json"));
        card = new Bitmap(Width, Height);
        try
        {
            using (var g = Graphics.FromImage(card))
            {
                Configure(g);
                DrawCard(g, Path.Combine(root, "assets"));
            }
        }
        catch { card.Dispose(); throw; }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing && card != null) { card.Dispose(); card = null; }
        base.Dispose(disposing);
    }

    internal void Play(Stopwatch clock, Func<SplashMessage> read, Func<bool> done)
    {
        bool animate = SystemInformation.IsMenuAnimationEnabled;
        bool preview = read == null;
        long start = clock.ElapsedMilliseconds;
        long transition = 0, fade = -1;
        float from = progress, target = progress, lastTarget = progress;
        double opacity = 1;
        if (animate) Opacity = 0;
        using (var timer = new System.Windows.Forms.Timer { Interval = 15 })
        {
            timer.Tick += delegate
            {
                long now = clock.ElapsedMilliseconds - start;
                if (clock.ElapsedMilliseconds >= 25000) { Close(); return; }
                if (preview)
                {
                    int stage = Math.Min(5, (int)(now / 380));
                    target = Milestones[stage];
                    status = Stages[stage];
                }
                else
                {
                    var update = read();
                    if (update != null)
                    {
                        target = update.Percent;
                        if (!String.IsNullOrEmpty(update.Text)) status = update.Text;
                    }
                }
                if (target != lastTarget)
                {
                    from = progress;
                    transition = now;
                    lastTarget = target;
                }
                progress = from + (target - from) * (animate ? Math.Min(1f, (now - transition) / 110f) : 1f);
                pulse = animate ? (float)(0.75 + 0.25 * Math.Sin(now * Math.PI / 710)) : 1;
                if (fade < 0 && (preview ? now >= 2060 : done()))
                {
                    fade = now;
                    opacity = Opacity;
                }
                if (fade >= 0)
                {
                    if (!animate || now - fade >= 140) { Close(); return; }
                    Opacity = opacity * (1 - (now - fade) / 140.0);
                }
                else if (animate && Opacity < 1) Opacity = Math.Min(1, now / 120.0);
                Invalidate(new Rectangle(0, (int)(242 * scale), Width, Height));
            };
            timer.Start();
            Application.Run(this);
        }
    }

    internal void CapturePreview(string path)
    {
        status = Stages[3];
        progress = 65;
        using (var frame = new Bitmap(Width, Height))
        {
            using (var g = Graphics.FromImage(frame)) Render(g);
            using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write))
                frame.Save(output, ImageFormat.Png);
        }
    }

    private void Configure(Graphics g)
    {
        g.ScaleTransform(scale, scale);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
        g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
    }

    private static void Glow(Graphics g, RectangleF bounds, Color color)
    {
        using (var path = new GraphicsPath())
        {
            path.AddEllipse(bounds);
            using (var brush = new PathGradientBrush(path))
            {
                brush.CenterColor = color;
                brush.SurroundColors = new[] { Color.FromArgb(0, color) };
                g.FillPath(brush, path);
            }
        }
    }

    private static void Glass(Graphics g, RectangleF box, float radius, Color fill, Color edge)
    {
        float d = radius * 2;
        using (var path = new GraphicsPath())
        using (var brush = new SolidBrush(fill))
        using (var border = new LinearGradientBrush(box, edge, Color.FromArgb(18, edge), 90f))
        using (var pen = new Pen(border))
        {
            path.AddArc(box.X, box.Y, d, d, 180, 90);
            path.AddArc(box.Right - d, box.Y, d, d, 270, 90);
            path.AddArc(box.Right - d, box.Bottom - d, d, d, 0, 90);
            path.AddArc(box.X, box.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            g.FillPath(brush, path);
            g.DrawPath(pen, path);
        }
    }

    private static void Artwork(Graphics g, string path, Rectangle box, float opacity)
    {
        if (!File.Exists(path)) return;
        try
        {
            using (var image = Image.FromFile(path))
            using (var attributes = new ImageAttributes())
            {
                float ratio = Math.Max((float)box.Width / image.Width, (float)box.Height / image.Height);
                float w = box.Width / ratio, h = box.Height / ratio;
                attributes.SetWrapMode(WrapMode.TileFlipXY);
                attributes.SetColorMatrix(new ColorMatrix { Matrix33 = opacity });
                g.DrawImage(image, box, (image.Width - w) / 2, (image.Height - h) / 2, w, h,
                    GraphicsUnit.Pixel, attributes);
            }
        }
        catch (Exception error) { Trace.WriteLine(error); }
    }

    private static void Label(Graphics g, string text, string face, float size, Color color, RectangleF box,
        StringAlignment align = StringAlignment.Near)
    {
        using (var font = new Font(face, size * 96 / 72, GraphicsUnit.Pixel))
        using (var ink = new SolidBrush(color))
        using (var format = new StringFormat(StringFormatFlags.NoWrap))
        {
            format.Alignment = align;
            format.LineAlignment = StringAlignment.Center;
            format.Trimming = StringTrimming.EllipsisCharacter;
            g.DrawString(text, font, ink, box, format);
        }
    }

    private static ColorBlend Spectrum(Color first, Color middle, Color end)
    {
        return new ColorBlend { Colors = new[] { first, middle, end }, Positions = new[] { 0f, 0.6f, 1f } };
    }

    private static void DrawSkylineMotif(Graphics g)
    {
        var gradBounds = new RectangleF(28f, 40f, 484f, 196f);
        using (var strokeBrush = new LinearGradientBrush(gradBounds, SilverStart, PeriwinkleEnd, 0f))
        using (var fillBrush = new LinearGradientBrush(gradBounds,
            Color.FromArgb(26, SilverStart), Color.FromArgb(26, PeriwinkleEnd), 0f))
        {
            strokeBrush.InterpolationColors = new ColorBlend
            {
                Colors = new[] {
                    Color.FromArgb(72, SilverStart),
                    Color.FromArgb(92, IceCyan),
                    Color.FromArgb(76, PeriwinkleEnd),
                },
                Positions = new[] { 0f, 0.48f, 1f }
            };
            fillBrush.InterpolationColors = new ColorBlend
            {
                Colors = new[] {
                    Color.FromArgb(22, SilverStart),
                    Color.FromArgb(28, IceCyan),
                    Color.FromArgb(22, PeriwinkleEnd),
                },
                Positions = new[] { 0f, 0.48f, 1f }
            };
            using (var pen = new Pen(strokeBrush, 1f))
            {
                // Horizontal piano-roll note segments above footer
                float[][] bars = {
                    new[] { 30f, 200f, 76f, 1f }, new[] { 118f, 200f, 96f, 0f }, new[] { 228f, 200f, 64f, 1f },
                    new[] { 306f, 200f, 88f, 0f }, new[] { 408f, 200f, 96f, 0f },
                    new[] { 48f, 211f, 58f, 0f }, new[] { 120f, 211f, 74f, 1f }, new[] { 208f, 211f, 108f, 0f },
                    new[] { 330f, 211f, 72f, 1f }, new[] { 416f, 211f, 84f, 0f },
                    new[] { 34f, 222f, 92f, 0f }, new[] { 140f, 222f, 82f, 0f }, new[] { 236f, 222f, 76f, 1f },
                    new[] { 326f, 222f, 112f, 0f }
                };
                for (int i = 0; i < bars.Length; i++)
                {
                    var b = bars[i];
                    if (b[3] > 0.5f) g.FillRectangle(fillBrush, b[0], b[1], b[2], 4.5f);
                    g.DrawRectangle(pen, b[0], b[1], b[2], 4.5f);
                }

                // Minimalist right-side spectral wireframe towers
                int[][] towers = {
                    new[] { 290, 30, 82, 2, 7, 0 },
                    new[] { 330, 40, 126, 3, 10, 1 },
                    new[] { 380, 28, 76, 2, 6, 0 },
                    new[] { 418, 36, 96, 3, 8, 0 },
                    new[] { 464, 30, 64, 2, 5, 0 }
                };
                const float floorY = 190f;
                for (int t = 0; t < towers.Length; t++)
                {
                    int[] tw = towers[t];
                    float tx = tw[0], bw = tw[1], bh = tw[2];
                    int cols = tw[3], rows = tw[4];
                    float topY = floorY - bh;
                    float cw = bw / cols, ch = bh / rows;
                    if (tw[5] == 1)
                    {
                        g.DrawLine(pen, tx + bw * 0.5f, topY, tx + bw * 0.5f, topY - 18f);
                        g.DrawLine(pen, tx + bw * 0.35f, topY - 3f, tx + bw * 0.35f, topY - 10f);
                        g.DrawLine(pen, tx + bw * 0.65f, topY - 3f, tx + bw * 0.65f, topY - 10f);
                    }
                    for (int r = 0; r < rows; r++)
                    {
                        for (int c = 0; c < cols; c++)
                        {
                            if (((t * 5 + r * 3 + c) % 4) == 0) continue;
                            g.DrawRectangle(pen, tx + c * cw + 2f, topY + r * ch + 2f, cw - 4f, ch - 4f);
                        }
                    }
                }
            }
        }
        // Soft left fade so the brand title stays crystal-clear (TileFlipXY avoids GDI+ right-edge wrap seam)
        using (var fade = new LinearGradientBrush(new RectangleF(-1, 0, 292, 242),
            Color.FromArgb(148, 17, 21, 32), Color.FromArgb(0, 17, 21, 32), 0f))
        {
            fade.WrapMode = WrapMode.TileFlipXY;
            g.FillRectangle(fade, 0, 0, 290, 242);
        }
    }

    private static void DrawCard(Graphics g, string assets)
    {
        var surface = Color.FromArgb(17, 21, 32);
        g.Clear(surface);
        // Scheme C: restrained Studio Graphite cool silver-blue radial washes
        Glow(g, new RectangleF(-140, -180, 560, 440), Color.FromArgb(52, 88, 136, 184));
        Glow(g, new RectangleF(190, -150, 540, 430), Color.FromArgb(46, 120, 136, 168));
        Artwork(g, Path.Combine(assets, "moonlight-background.png"), new Rectangle(0, 0, 540, 300), 0.08f);
        DrawSkylineMotif(g);

        using (var sheen = new LinearGradientBrush(new Rectangle(0, 0, 540, 118), Color.White, Color.Transparent, 90f))
        {
            sheen.InterpolationColors = Spectrum(Color.FromArgb(20, Color.White), Color.FromArgb(7, IceCyan),
                Color.FromArgb(0, IceCyan));
            g.FillEllipse(sheen, -180, -168, 900, 286);
        }
        Glow(g, new RectangleF(4, 57, 128, 128), Color.FromArgb(42, IceCyan));
        Glass(g, new RectangleF(36, 89, 64, 64), 18, Color.FromArgb(20, Color.White), Color.FromArgb(74, Color.White));
        Artwork(g, Path.Combine(assets, "app.png"), new Rectangle(46, 99, 44, 44), 1f);
        Label(g, "VWA", "Segoe UI Semibold", 26, Color.FromArgb(244, 247, 252), new RectangleF(114, 85, 102, 46));
        string version = "v" + Application.ProductVersion.Split('+')[0];
        float width = Math.Min(270, Math.Max(58, 20 + version.Length * 7));
        var pill = new RectangleF(211, 99, width, 22);
        Glass(g, pill, 11, Color.FromArgb(24, SilverStart), Color.FromArgb(74, SilverStart));
        Label(g, version, "Segoe UI Semibold", 9, Color.FromArgb(216, 226, 242), pill, StringAlignment.Center);
        Label(g, "Vocaloid Workflow Assistant", "Segoe UI", 10, Muted, new RectangleF(117, 130, 350, 24));
        using (var footer = new SolidBrush(Color.FromArgb(148, 13, 16, 25)))
        using (var line = new Pen(Color.FromArgb(24, Color.White)))
        {
            g.FillRectangle(footer, 0, 242, 540, 58);
            g.DrawLine(line, 0, 242, 540, 242);
        }
        // Outer glass hairline frame
        using (var rim = new LinearGradientBrush(new Rectangle(0, 0, 540, 300), Color.White, SilverStart, 30f))
        {
            rim.InterpolationColors = Spectrum(Color.FromArgb(48, Color.White), Color.FromArgb(30, SilverStart),
                Color.FromArgb(14, Color.White));
            using (var pen = new Pen(rim)) g.DrawRectangle(pen, 0.5f, 0.5f, 539, 299);
        }
        // Signature tapered prism top edge catch-light
        using (var topRim = new LinearGradientBrush(new RectangleF(24, 0, 492, 2), Color.Transparent, Color.Transparent, 0f))
        {
            topRim.InterpolationColors = new ColorBlend
            {
                Colors = new[] {
                    Color.FromArgb(0, SilverStart),
                    Color.FromArgb(150, SilverStart),
                    Color.FromArgb(210, IceCyan),
                    Color.FromArgb(135, PeriwinkleEnd),
                    Color.FromArgb(0, PeriwinkleEnd),
                },
                Positions = new[] { 0f, 0.24f, 0.54f, 0.84f, 1f }
            };
            using (var topPen = new Pen(topRim, 1.5f)) g.DrawLine(topPen, 24f, 1f, 516f, 1f);
        }
    }

    protected override void OnPaint(PaintEventArgs e) { Render(e.Graphics); }

    private void Render(Graphics g)
    {
        g.DrawImageUnscaled(card, 0, 0);
        Configure(g);
        Glow(g, new RectangleF(29, 260, 20, 20), Color.FromArgb((int)(88 * pulse), IceCyan));
        using (var dot = new SolidBrush(Color.FromArgb((int)(255 * pulse), IceCyan)))
            g.FillEllipse(dot, 36, 267, 6, 6);
        string translated;
        string text = translations != null && translations.TryGetValue(status, out translated) ? translated : status;
        Label(g, text, statusFont, 9.5f, Color.FromArgb(212, 220, 235), new RectangleF(51, 255, 392, 30));
        Label(g, Math.Round(progress) + "%", "Consolas", 9, Muted,
            new RectangleF(445, 255, 60, 30), StringAlignment.Far);
        using (var track = new SolidBrush(Color.FromArgb(24, Color.White))) g.FillRectangle(track, 0, 297, 540, 3);
        float length = progress * 5.4f;
        if (length <= 0) return;
        using (var bar = new LinearGradientBrush(new PointF(0, 0), new PointF(Math.Max(4f, length), 0), SilverStart, PeriwinkleEnd))
        {
            bar.InterpolationColors = Spectrum(SilverStart, IceCyan, PeriwinkleEnd);
            g.FillRectangle(bar, 0, 297, length, 3);
        }
    }
}
