// MyRecall overlay host.
//
// One long-lived process keeps MyRecall's web UI loaded in a WebView2 that covers the screen. Between uses the window is
// *cloaked* (DWM keeps it "visible", so the page stays rendered and warm, but it isn't drawn and takes no input) -
// that's what makes it appear instantly, the same trick PowerToys' Command Palette uses.
// MyRecall's Python side sends WM_COPYDATA text commands to the window titled "Capy Space":
//   prep          grab a blurred copy of the screen now (sent on Copilot key *down*, so it's ready by key up)
//   show [view]   use that copy (or grab one) as the page's backdrop, then uncloak and take focus
//   hide          cloak again and give focus back to the app you were in
//   quit          exit
// Starting the exe again forwards its arguments to the running copy. First start: MyRecallOverlay.exe --url=<hub url> [cmd].
using System.Diagnostics;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;
using System.Text.Json;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

namespace MyRecallOverlay;

static class Program
{
    internal static readonly string Root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MyRecall");

    [STAThread]
    static void Main(string[] args)
    {
        using var mutex = new Mutex(true, @"Local\MyRecall.Overlay", out bool first);
        string cmd = string.Join(' ', args.Where(a => !a.StartsWith("--")));
        if (!first)
        {
            var h = Native.FindHost();
            if (h != IntPtr.Zero && cmd != "") Native.SendCommand(h, cmd);
            return;
        }
        var hub = HubOrigin.FromConfig(Path.Combine(Root, "config.json"));
        if (hub == null) return;
        var url = hub.Startup(args.FirstOrDefault(a => a.StartsWith("--url=", StringComparison.Ordinal))?[6..]);
        if (url == null) return;
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        var form = new OverlayForm(hub, url) { Capturable = args.Contains("--capturable") };  // test screenshots only
        form.Boot(cmd);
        Application.Run();
    }
}

sealed class OverlayForm : Form
{
    static string Root => Program.Root;
    readonly WebView2 web = new() { Dock = DockStyle.Fill };
    readonly HubOrigin hub;
    readonly Uri url;
    ulong navigationId;
    public bool Capturable;
    bool ready, shown, awaitingReveal;
    string pending = "";
    IntPtr prevForeground;
    Backdrop? prepped;
    readonly Stopwatch sw = new();
    readonly System.Windows.Forms.Timer revealTimer = new() { Interval = 160 };

    sealed record Backdrop(string Url, double Lum, Rectangle Screen, long Ticks);

    public OverlayForm(HubOrigin hub, Uri url)
    {
        this.hub = hub;
        this.url = url;
        Text = "Capy Space";
        FormBorderStyle = FormBorderStyle.None;
        ShowInTaskbar = false;
        TopMost = true;
        StartPosition = FormStartPosition.Manual;
        BackColor = Color.FromArgb(6, 6, 9);
        web.DefaultBackgroundColor = BackColor;
        var ico = Path.Combine(Root, "app", "assets", "myrecall.ico");
        if (File.Exists(ico)) Icon = new Icon(ico);
        Controls.Add(web);
        revealTimer.Tick += (_, _) => Reveal("timeout");
    }

    protected override CreateParams CreateParams
    {
        get { var cp = base.CreateParams; cp.ExStyle |= 0x80; return cp; }  // WS_EX_TOOLWINDOW: no taskbar button / Alt+Tab entry
    }

    protected override bool ShowWithoutActivation => true;  // showing (cloaked) at start must not steal focus

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == Native.WM_COPYDATA)
        {
            var cds = Marshal.PtrToStructure<Native.COPYDATASTRUCT>(m.LParam);
            string cmd = Marshal.PtrToStringUni(cds.lpData, cds.cbData / 2)?.TrimEnd('\0') ?? "";
            BeginInvoke(() => Run(cmd));
            m.Result = 1;
            return;
        }
        base.WndProc(ref m);
    }

    public async void Boot(string cmd)
    {
        pending = cmd;
        Bounds = Screen.PrimaryScreen!.Bounds;
        _ = Handle;
        Native.Cloak(Handle, true);  // exists and renders, never drawn until "show"
        if (!Capturable) Native.SetWindowDisplayAffinity(Handle, 0x11);  // WDA_EXCLUDEFROMCAPTURE: never in screen history
        Show();
        try
        {
            // keep the page live while cloaked: no occlusion detection, no background throttling
            // Only the hub can connect directly. Speculative and redirected requests
            // outside it get an unresolvable proxy, even before managed events run.
            var opts = new CoreWebView2EnvironmentOptions("--disable-features=CalculateNativeWinOcclusion " +
                "--disable-renderer-backgrounding --disable-background-timer-throttling --disable-backgrounding-occluded-windows " +
                "--proxy-server=http://overlay-blocked.invalid:80 " +
                $"--proxy-bypass-list=\"<-loopback>;http://127.0.0.1:{hub.Port}\" " +
                "--host-resolver-rules=\"MAP * ~NOTFOUND, EXCLUDE 127.0.0.1\"");
            var env = await CoreWebView2Environment.CreateAsync(null, Path.Combine(Root, "data", "overlay-webview2"), opts);
            await web.EnsureCoreWebView2Async(env);
            ConfigureWebView(web.CoreWebView2);
            web.CoreWebView2.Navigate(url.AbsoluteUri);
        }
        catch (Exception e)
        {
            MessageBox.Show("Capy Space couldn't start its overlay (WebView2): " + e.Message, "Capy Space");
            Application.Exit();
        }
    }

    void ConfigureWebView(CoreWebView2 core)
    {
        var s = core.Settings;
        s.AreDevToolsEnabled = false;
        s.AreDefaultContextMenusEnabled = false;
        s.IsStatusBarEnabled = false;
        s.IsZoomControlEnabled = false;
        s.IsPasswordAutosaveEnabled = false;
        s.IsGeneralAutofillEnabled = false;
        core.WebMessageReceived += OnMessage;
        core.NewWindowRequested += OnNewWindow;
        core.LaunchingExternalUriScheme += (_, e) => e.Cancel = true;
        core.FrameNavigationStarting += (_, e) => e.Cancel = !hub.Contains(e.Uri);
        core.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All, CoreWebView2WebResourceRequestSourceKinds.All);
        core.WebResourceRequested += (_, e) =>
        {
            if (!hub.AllowsResource(e.Request.Uri, e.ResourceContext))
                e.Response = core.Environment.CreateWebResourceResponse(null, 403, "Forbidden", "Cache-Control: no-store");
        };
        core.NavigationStarting += (_, e) =>
        {
            if (!hub.Contains(e.Uri)) { e.Cancel = true; return; }
            navigationId = e.NavigationId;
            ready = false;
            prepped = null;
            preppedPainted = false;
            if (shown)
            {
                pending = "show";
                HideOverlay(false);
            }
        };
        core.NavigationCompleted += (_, e) =>
        {
            if (navigationId != e.NavigationId || !e.IsSuccess ||
                e.HttpStatusCode is < 200 or >= 300 || !hub.IsHubPage(core.Source)) return;
            ready = true;
            var p = pending; pending = "";
            if (p != "") Run(p);
        };
    }

    bool HubReady => ready && hub.IsHubPage(web.CoreWebView2.Source);

    void Run(string cmd)
    {
        var parts = cmd.Trim().Split(' ', 2, StringSplitOptions.RemoveEmptyEntries);
        switch (parts.FirstOrDefault())
        {
            case "prep": Prep(); break;
            case "show": ShowOverlay(parts.Length > 1 ? parts[1].Trim() : ""); break;
            case "hide": HideOverlay(true); break;
            case "quit": Application.Exit(); break;
        }
    }

    Rectangle CurrentScreen() => Screen.FromPoint(Cursor.Position).Bounds;

    // Key down: grab the screen and let the (cloaked) page paint it now, so key up only has to uncloak.
    void Prep()
    {
        if (shown || !HubReady) return;
        var sw2 = Stopwatch.StartNew();
        var scr = CurrentScreen();
        prepped = Grab(scr);
        preppedPainted = false;
        if (prepped == null) return;
        if (Bounds != scr) Bounds = scr;
        Post(new { type = "prep", bg = prepped.Url, lum = prepped.Lum });
        Log($"prep {sw2.ElapsedMilliseconds} ms");
    }

    bool preppedPainted;

    void ShowOverlay(string view)
    {
        if (!HubReady) { pending = "show " + view; return; }
        if (shown) { Post(new { type = "show", view }); Focus2(); return; }  // already up: just switch page
        sw.Restart();
        var fg = Native.GetForegroundWindow();
        if (fg != Handle) prevForeground = fg;
        var scr = CurrentScreen();
        bool reuse = prepped != null && prepped.Screen == scr && Environment.TickCount64 - prepped.Ticks < 3000;
        var bd = reuse ? prepped : Grab(scr);
        prepped = null;
        if (Bounds != scr) Bounds = scr;
        Post(new { type = "show", view, bg = reuse ? "" : bd?.Url ?? "", lum = bd?.Lum ?? 0.2 });
        shown = true;
        awaitingReveal = true;
        if (reuse && preppedPainted) { Reveal("prepped"); return; }
        revealTimer.Start();  // the page answers "ready" once the new backdrop is painted; don't wait longer than this
    }

    void Reveal(string why)
    {
        revealTimer.Stop();
        if (!awaitingReveal || !shown || !HubReady) return;
        awaitingReveal = false;
        Native.Cloak(Handle, false);
        Focus2();
        Log($"show {sw.ElapsedMilliseconds} ms ({why})");
    }

    void Focus2()
    {
        Native.ForceForeground(Handle);
        Activate();
        web.Focus();
    }

    void HideOverlay(bool restoreFocus)
    {
        if (!shown) return;
        shown = false;
        awaitingReveal = false;
        revealTimer.Stop();
        Native.Cloak(Handle, true);
        Post(new { type = "hide" });
        if (restoreFocus && Native.GetForegroundWindow() == Handle)  // never leave the keyboard on an invisible window
        {
            var back = prevForeground != IntPtr.Zero && Native.IsWindow(prevForeground) && Native.IsWindowVisible(prevForeground)
                ? prevForeground : Native.GetShellWindow();
            Native.ForceForeground(back);
            Log($"hide: focus back to {back:X} -> {(Native.GetForegroundWindow() == back ? "ok" : "failed")}");
        }
    }

    void Post(object o)
    {
        try { if (HubReady) web.CoreWebView2.PostWebMessageAsJson(JsonSerializer.Serialize(o)); } catch { }
    }

    static void Log(string msg)
    {
        try { File.AppendAllText(Path.Combine(Root, "data", "overlay.log"), $"{DateTime.Now:yyyy-MM-dd HH:mm:ss.fff} {msg}\n"); } catch { }
    }

    // A tiny, pre-blurred copy of the screen for the backdrop (the page just scales it up). It only lives in memory.
    static Backdrop? Grab(Rectangle r)
    {
        try
        {
            int w = 320, h = Math.Max(1, r.Height * w / r.Width);
            using var bmp = new Bitmap(w, h, PixelFormat.Format32bppRgb);
            using (var g = Graphics.FromImage(bmp))
            {
                IntPtr dst = g.GetHdc(), src = Native.GetDC(IntPtr.Zero);
                Native.SetStretchBltMode(dst, 3);  // COLORONCOLOR: a fast point-sample; the heavy blur below smooths it
                Native.StretchBlt(dst, 0, 0, w, h, src, r.X, r.Y, r.Width, r.Height, 0x00CC0020);
                Native.ReleaseDC(IntPtr.Zero, src);
                g.ReleaseHdc(dst);
            }
            double lum = Blur(bmp, 4, 3);
            using var ms = new MemoryStream();
            var enc = ImageCodecInfo.GetImageEncoders().First(c => c.FormatID == ImageFormat.Jpeg.Guid);
            using var ep = new EncoderParameters(1);
            ep.Param[0] = new EncoderParameter(System.Drawing.Imaging.Encoder.Quality, 85L);
            bmp.Save(ms, enc, ep);
            return new Backdrop("data:image/jpeg;base64," + Convert.ToBase64String(ms.ToArray()), lum, r, Environment.TickCount64);
        }
        catch { return null; }
    }

    // Repeated box blur (≈ gaussian), in place; returns the average brightness 0..1 so the page can pick its tint.
    static double Blur(Bitmap bmp, int radius, int passes)
    {
        int w = bmp.Width, h = bmp.Height;
        var data = bmp.LockBits(new Rectangle(0, 0, w, h), ImageLockMode.ReadWrite, PixelFormat.Format32bppRgb);
        try
        {
            var px = new int[w * h];
            Marshal.Copy(data.Scan0, px, 0, px.Length);
            var tmp = new int[px.Length];
            for (int p = 0; p < passes; p++)
            {
                BoxPass(px, tmp, w, h, radius, true);
                BoxPass(tmp, px, w, h, radius, false);
            }
            Marshal.Copy(px, 0, data.Scan0, px.Length);
            double sum = 0;
            foreach (int c in px) sum += 0.2126 * ((c >> 16) & 255) + 0.7152 * ((c >> 8) & 255) + 0.0722 * (c & 255);
            return sum / px.Length / 255.0;
        }
        finally { bmp.UnlockBits(data); }
    }

    static void BoxPass(int[] src, int[] dst, int w, int h, int r, bool horizontal)
    {
        int lines = horizontal ? h : w, len = horizontal ? w : h, div = r * 2 + 1;
        for (int line = 0; line < lines; line++)
        {
            int Idx(int i) { i = Math.Clamp(i, 0, len - 1); return horizontal ? line * w + i : i * w + line; }
            int sr = 0, sg = 0, sb = 0;
            for (int i = -r; i <= r; i++) { int c = src[Idx(i)]; sr += (c >> 16) & 255; sg += (c >> 8) & 255; sb += c & 255; }
            for (int i = 0; i < len; i++)
            {
                dst[Idx(i)] = (int)(0xFF000000 | (uint)((sr / div) << 16) | (uint)((sg / div) << 8) | (uint)(sb / div));
                int a = src[Idx(i + r + 1)], b = src[Idx(i - r)];
                sr += ((a >> 16) & 255) - ((b >> 16) & 255);
                sg += ((a >> 8) & 255) - ((b >> 8) & 255);
                sb += (a & 255) - (b & 255);
            }
        }
    }

    void OnMessage(object? sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        if (!HubReady || !hub.IsHubPage(e.Source)) return;
        string m;
        try { m = e.TryGetWebMessageAsString(); } catch { return; }
        if (m == "hide") HideOverlay(true);
        else if (m == "ready") Reveal("ready");
        else if (m == "prepped") { preppedPainted = prepped != null; if (awaitingReveal) Reveal("prepped late"); }
    }

    void OnNewWindow(object? sender, CoreWebView2NewWindowRequestedEventArgs e)
    {
        e.Handled = true;
        if (HubReady && hub.IsHubPage(e.OriginalSourceFrameInfo.Source) && hub.IsLightboxImage(e.Uri))
            _ = web.CoreWebView2.ExecuteScriptAsync($"window.mrLightbox && mrLightbox({JsonSerializer.Serialize(e.Uri)})");
    }

    // Clicking into another app hides the overlay, like the Start menu. Windows Hello prompts and WebView2's own
    // dialogs (file pickers, menus) don't count.
    protected override void OnDeactivate(EventArgs e)
    {
        base.OnDeactivate(e);
        var t = new System.Windows.Forms.Timer { Interval = 60 };
        t.Tick += (_, _) => { t.Dispose(); if (shown && !awaitingReveal && !KeepForForeground()) HideOverlay(false); };
        t.Start();
    }

    static bool KeepForForeground()
    {
        var fg = Native.GetForegroundWindow();
        if (fg == IntPtr.Zero) return true;
        Native.GetWindowThreadProcessId(fg, out uint pid);
        if (pid == Environment.ProcessId) return true;
        try
        {
            var name = Process.GetProcessById((int)pid).ProcessName;
            return name.Equals("msedgewebview2", StringComparison.OrdinalIgnoreCase)
                || name.Equals("CredentialUIBroker", StringComparison.OrdinalIgnoreCase)
                || name.Equals("consent", StringComparison.OrdinalIgnoreCase);
        }
        catch { return true; }
    }
}

static class Native
{
    public const int WM_COPYDATA = 0x004A;

    [StructLayout(LayoutKind.Sequential)]
    public struct COPYDATASTRUCT { public IntPtr dwData; public int cbData; public IntPtr lpData; }

    [DllImport("user32.dll")] public static extern bool SetWindowDisplayAffinity(IntPtr hWnd, uint affinity);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern bool IsWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr GetShellWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hWnd, IntPtr pid);
    [DllImport("user32.dll")] static extern bool AttachThreadInput(uint a, uint b, bool attach);
    [DllImport("kernel32.dll")] static extern uint GetCurrentThreadId();
    [DllImport("dwmapi.dll")] static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);
    [DllImport("user32.dll")] public static extern IntPtr GetDC(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern int ReleaseDC(IntPtr hWnd, IntPtr hdc);
    [DllImport("gdi32.dll")] public static extern int SetStretchBltMode(IntPtr hdc, int mode);
    [DllImport("gdi32.dll")] public static extern bool SetBrushOrgEx(IntPtr hdc, int x, int y, IntPtr old);
    [DllImport("gdi32.dll")] public static extern bool StretchBlt(IntPtr dst, int x, int y, int w, int h, IntPtr src, int sx, int sy, int sw, int sh, uint rop);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr SendMessageW(IntPtr hWnd, int msg, IntPtr w, ref COPYDATASTRUCT l);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetWindowTextW(IntPtr hWnd, System.Text.StringBuilder s, int n);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassNameW(IntPtr hWnd, System.Text.StringBuilder s, int n);
    delegate bool EnumProc(IntPtr hWnd, IntPtr l);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc cb, IntPtr l);

    public static void Cloak(IntPtr h, bool on) { int v = on ? 1 : 0; DwmSetWindowAttribute(h, 13, ref v, 4); }  // DWMWA_CLOAK

    public static void ForceForeground(IntPtr h)
    {
        uint fgThread = GetWindowThreadProcessId(GetForegroundWindow(), IntPtr.Zero), me = GetCurrentThreadId();
        bool attached = fgThread != 0 && fgThread != me && AttachThreadInput(fgThread, me, true);
        BringWindowToTop(h);
        SetForegroundWindow(h);
        if (attached) AttachThreadInput(fgThread, me, false);
    }

    public static IntPtr FindHost()
    {
        IntPtr found = IntPtr.Zero;
        EnumWindows((h, _) =>
        {
            var t = new System.Text.StringBuilder(64); GetWindowTextW(h, t, 64);
            var c = new System.Text.StringBuilder(128); GetClassNameW(h, c, 128);
            if ((t.ToString() is "Capy Space" or "Capy Here" or "MyRecall") && c.ToString().StartsWith("WindowsForms")) { found = h; return false; }
            return true;
        }, IntPtr.Zero);
        return found;
    }

    public static void SendCommand(IntPtr h, string cmd)
    {
        var p = Marshal.StringToHGlobalUni(cmd);
        try
        {
            var cds = new COPYDATASTRUCT { dwData = IntPtr.Zero, cbData = (cmd.Length + 1) * 2, lpData = p };
            SendMessageW(h, WM_COPYDATA, IntPtr.Zero, ref cds);
        }
        finally { Marshal.FreeHGlobal(p); }
    }
}
