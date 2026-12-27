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
    private static readonly Color Violet = Color.FromArgb(167, 139, 250);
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

    private static void DrawCard(Graphics g, string assets)
    {
        var surface = Color.FromArgb(14, 16, 21);
        g.Clear(surface);
        Glow(g, new RectangleF(40, -300, 900, 650), Color.FromArgb(43, 31, 84));
        Glow(g, new RectangleF(-320, 40, 700, 490), Color.FromArgb(22, 32, 56));
        Artwork(g, Path.Combine(assets, "moonlight-background.png"), new Rectangle(0, 0, 540, 300), 0.16f);
        using (var sheen = new LinearGradientBrush(new Rectangle(0, 0, 540, 126), Color.White, Color.Transparent, 90f))
        {
            sheen.InterpolationColors = Spectrum(Color.FromArgb(23, Color.White), Color.FromArgb(8, Violet),
                Color.FromArgb(0, Violet));
            g.FillEllipse(sheen, -180, -164, 900, 290);
        }
        Glow(g, new RectangleF(4, 57, 128, 128), Color.FromArgb(64, Violet));
        Glass(g, new RectangleF(36, 89, 64, 64), 18, Color.FromArgb(18, Color.White), Color.FromArgb(66, Color.White));
        Artwork(g, Path.Combine(assets, "app.png"), new Rectangle(46, 99, 44, 44), 1f);
        Label(g, "VWA", "Segoe UI Semibold", 26, Color.FromArgb(248, 250, 252), new RectangleF(114, 85, 102, 46));
        string version = "v" + Application.ProductVersion.Split('+')[0];
        float width = Math.Min(270, Math.Max(58, 20 + version.Length * 7));
        var pill = new RectangleF(211, 99, width, 22);
        Glass(g, pill, 11, Color.FromArgb(46, Violet), Color.FromArgb(97, Violet));
        Label(g, version, "Segoe UI Semibold", 9, Color.FromArgb(221, 214, 254), pill, StringAlignment.Center);
        Label(g, "Vocaloid Workflow Assistant", "Segoe UI", 10, Muted, new RectangleF(117, 130, 350, 24));
        using (var footer = new SolidBrush(Color.FromArgb(122, surface)))
        using (var line = new Pen(Color.FromArgb(23, Color.White)))
        {
            g.FillRectangle(footer, 0, 242, 540, 58);
            g.DrawLine(line, 0, 242, 540, 242);
        }
        using (var rim = new LinearGradientBrush(new Rectangle(0, 0, 540, 300), Color.White, Violet, 30f))
        {
            rim.InterpolationColors = Spectrum(Color.FromArgb(61, Color.White), Color.FromArgb(41, Violet),
                Color.FromArgb(13, Color.White));
            using (var pen = new Pen(rim)) g.DrawRectangle(pen, 0.5f, 0.5f, 539, 299);
        }
    }

    protected override void OnPaint(PaintEventArgs e) { Render(e.Graphics); }

    private void Render(Graphics g)
    {
        g.DrawImageUnscaled(card, 0, 0);
        Configure(g);
        Glow(g, new RectangleF(29, 260, 20, 20), Color.FromArgb((int)(96 * pulse), Violet));
        using (var dot = new SolidBrush(Color.FromArgb((int)(255 * pulse), Violet)))
            g.FillEllipse(dot, 36, 267, 6, 6);
        string translated;
        string text = translations != null && translations.TryGetValue(status, out translated) ? translated : status;
        Label(g, text, statusFont, 9.5f, Color.FromArgb(203, 213, 225), new RectangleF(51, 255, 392, 30));
        Label(g, Math.Round(progress) + "%", "Consolas", 9, Muted,
            new RectangleF(445, 255, 60, 30), StringAlignment.Far);
        using (var track = new SolidBrush(Color.FromArgb(15, Color.White))) g.FillRectangle(track, 0, 297, 540, 3);
        float length = progress * 5.4f;
        if (length <= 0) return;
        using (var bar = new LinearGradientBrush(new PointF(0, 0), new PointF(length, 0), Violet, Color.White))
        {
            bar.InterpolationColors = Spectrum(Color.FromArgb(124, 58, 237), Violet, Color.FromArgb(224, 231, 255));
            g.FillRectangle(bar, 0, 297, length, 3);
        }
    }
}
