using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Management;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

namespace DoubaoAIStarterV2
{
    // ===================== 配色（照抄 v1 启动器） =====================
    static class C
    {
        public static Color Hex(string s)
        {
            return Color.FromArgb(
                Convert.ToInt32(s.Substring(0, 2), 16),
                Convert.ToInt32(s.Substring(2, 2), 16),
                Convert.ToInt32(s.Substring(4, 2), 16));
        }
        public static readonly Color BgDark = Hex("0f0f17");
        public static readonly Color BgMain = Hex("16161f");
        public static readonly Color BgCard = Hex("1e1e2e");
        public static readonly Color BgHover = Hex("2a2a3e");
        public static readonly Color BgInput = Hex("252535");
        public static readonly Color Accent = Hex("7c6af7");
        public static readonly Color AccentLight = Hex("9d8fff");
        public static readonly Color AccentHover = Hex("6a58e0");
        public static readonly Color Green = Hex("50fa7b");
        public static readonly Color Red = Hex("ff5555");
        public static readonly Color Yellow = Hex("f1fa8c");
        public static readonly Color Orange = Hex("ffb86c");
        public static readonly Color Cyan = Hex("8be9fd");
        public static readonly Color Text = Hex("f8f8f2");
        public static readonly Color Text2 = Hex("a0a0b8");
        public static readonly Color Dim = Hex("6272a4");
        public static readonly Color Border = Hex("2e2e42");
    }

    static class Program
    {
        const string MutexName = "Global\\DoubaoAIStarterV2";
        public const string ShowEventForApp = "Global\\DoubaoAIStarterV2_show";
        static Mutex appMutex;

        [STAThread]
        static void Main(string[] args)
        {
            bool autostart = false, services = false;
            int startPage = 0;
            foreach (string a in args)
            {
                if (a == "--autostart") autostart = true;
                if (a == "--services") services = true;
                if (a.StartsWith("--page=", StringComparison.Ordinal))
                {
                    int pg;
                    if (int.TryParse(a.Substring(7), out pg)) startPage = pg;
                }
            }

            bool created;
            appMutex = new Mutex(true, MutexName, out created);
            if (!created)
            {
                for (int i = 0; i < 10; i++)
                {
                    try
                    {
                        EventWaitHandle ev = EventWaitHandle.OpenExisting(ShowEventForApp);
                        ev.Set();
                        ev.Dispose();
                        return;
                    }
                    catch { Thread.Sleep(200); }
                }
                return;
            }

            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            Application.Run(new LauncherForm(autostart, services, startPage));
        }
    }

    // ===================== 自绘控件（复用 v1） =====================
    // ===================== 自绘控件 =====================
    class Card : Panel
    {
        public int Radius = 10;
        public Card()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            BackColor = C.BgCard;
        }
        public static GraphicsPath Round(Rectangle r, int rad)
        {
            GraphicsPath p = new GraphicsPath();
            int d = rad * 2;
            if (d <= 0) { p.AddRectangle(r); return p; }
            p.AddArc(r.X, r.Y, d, d, 180, 90);
            p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.Clear(C.BgCard);                     // 先整块铺底，避免切换页面时残留
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Rectangle r = new Rectangle(0, 0, Width - 1, Height - 1);
            using (GraphicsPath path = Round(r, Radius))
            using (Pen pen = new Pen(C.Border)) g.DrawPath(pen, path);
        }
        protected override void OnResize(EventArgs eventargs)
        {
            base.OnResize(eventargs);
            if (Width > 4 && Height > 4)
            {
                using (GraphicsPath path = Round(new Rectangle(0, 0, Width, Height), Radius))
                    Region = new Region(path);
            }
        }
    }

    class FlatButton : Button
    {
        public Color Bg = C.BgHover, Fg = C.Text, Border = C.Border;
        public int Radius = 6;
        bool hover, down;

        public FlatButton()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            FlatStyle = FlatStyle.Flat;
            FlatAppearance.BorderSize = 0;
            UseVisualStyleBackColor = false;
            BackColor = C.BgCard;
            Font = new Font("Microsoft YaHei UI", 9.5f);
            Cursor = Cursors.Hand;
        }
        protected override void OnMouseEnter(EventArgs e) { hover = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { hover = false; down = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnMouseDown(MouseEventArgs e) { down = true; Invalidate(); base.OnMouseDown(e); }
        protected override void OnMouseUp(MouseEventArgs e) { down = false; Invalidate(); base.OnMouseUp(e); }
        protected override void OnEnabledChanged(EventArgs e) { Invalidate(); base.OnEnabledChanged(e); }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Rectangle r = new Rectangle(0, 0, Width, Height);

            Color bg = Bg, fg = Fg, bd = Border;
            if (!Enabled) { bg = C.BgCard; fg = C.Dim; bd = C.Border; }
            else if (down) bg = ControlPaint.Dark(bg, 0.12f);
            else if (hover) bg = ControlPaint.Light(bg, 0.18f);

            using (SolidBrush b = new SolidBrush(bg)) g.FillRectangle(b, r);
            using (GraphicsPath path = Card.Round(new Rectangle(0, 0, Width - 1, Height - 1), Radius))
            using (Pen pen = new Pen(bd)) g.DrawPath(pen, path);

            TextRenderer.DrawText(g, Text, Font, r, fg,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            if (Width > 4 && Height > 4)
            {
                using (GraphicsPath path = Card.Round(new Rectangle(0, 0, Width, Height), Radius))
                    Region = new Region(path);
            }
        }
    }

    class NavItem : Panel
    {
        public bool Active;
        Label icon, text;
        bool hover;

        public NavItem(string ico, string label)
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            BackColor = C.BgDark;
            Height = 44;
            Cursor = Cursors.Hand;

            icon = new Label();
            icon.Text = ico;
            icon.Font = new Font("Segoe UI Emoji", 11f);
            icon.AutoSize = false;
            icon.Size = new Size(24, 22);
            icon.Location = new Point(18, 11);
            icon.BackColor = Color.Transparent;
            icon.ForeColor = C.Text2;

            text = new Label();
            text.Text = label;
            text.Font = new Font("Microsoft YaHei UI", 9.75f);
            text.AutoSize = true;
            text.Location = new Point(46, 13);
            text.BackColor = Color.Transparent;
            text.ForeColor = C.Text2;

            Controls.Add(icon);
            Controls.Add(text);

            icon.Click += delegate { OnClick(EventArgs.Empty); };
            text.Click += delegate { OnClick(EventArgs.Empty); };
            Click += delegate { };
            MouseEnter += delegate { hover = true; Paint2(); };
            MouseLeave += delegate { hover = false; Paint2(); };
            foreach (Control c in Controls)
            {
                c.MouseEnter += delegate { hover = true; Paint2(); };
                c.MouseLeave += delegate { hover = false; Paint2(); };
            }
        }

        public void SetActive(bool on)
        {
            Active = on;
            Paint2();
        }

        void Paint2()
        {
            icon.ForeColor = Active ? C.AccentLight : (hover ? C.Text : C.Text2);
            text.ForeColor = Active ? C.AccentLight : (hover ? C.Text : C.Text2);
            text.Font = new Font("Microsoft YaHei UI", 9.75f, Active ? FontStyle.Bold : FontStyle.Regular);
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            if (Active)
            {
                using (SolidBrush b = new SolidBrush(Color.FromArgb(34, C.Accent))) g.FillRectangle(b, 0, 0, Width, Height);
                using (SolidBrush b = new SolidBrush(C.Accent)) g.FillRectangle(b, 0, 0, 4, Height);
            }
            else if (hover)
            {
                using (SolidBrush b = new SolidBrush(C.BgHover)) g.FillRectangle(b, 0, 0, Width, Height);
            }
        }
    }

    class VBar : Control
    {
        int val;
        public Color FillStart = Color.Empty;   // 指定后固定用这个颜色（大肥鱼的绿条）
        public int Value
        {
            get { return val; }
            set { val = Math.Max(0, Math.Min(100, value)); Invalidate(); }
        }
        public VBar()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        }
        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.Clear(BackColor);                         // 先铺底，避免页面切换残留
            g.SmoothingMode = SmoothingMode.AntiAlias;
            Rectangle bg = new Rectangle(0, Height / 2 - 3, Width, 6);
            using (GraphicsPath p = Card.Round(bg, 3))
            using (SolidBrush b = new SolidBrush(C.BgInput)) g.FillPath(b, p);

            if (val > 0)
            {
                int w = Math.Max(6, (int)(Width * (val / 100.0)));
                Rectangle fg = new Rectangle(0, Height / 2 - 3, w, 6);
                Color c1 = val >= 92 ? C.Red : (val >= 75 ? C.Orange : C.Accent);
                Color c2 = val >= 92 ? Color.FromArgb(255, 140, 140) : (val >= 75 ? C.Yellow : C.AccentLight);
                if (FillStart != Color.Empty) { c1 = FillStart; c2 = ControlPaint.Light(FillStart, 0.2f); }
                using (GraphicsPath p = Card.Round(fg, 3))
                {
                    using (LinearGradientBrush b = new LinearGradientBrush(
                        new Rectangle(0, 0, Math.Max(2, w), 8), c1, c2, LinearGradientMode.Horizontal))
                        g.FillPath(b, p);
                }
            }
        }
    }

    class FlatCheck : Control
    {
        bool chk;
        bool hover;

        public bool Checked
        {
            get { return chk; }
            set { if (chk != value) { chk = value; Invalidate(); OnCheckedChanged(); } }
        }
        public event EventHandler CheckedChanged;
        protected virtual void OnCheckedChanged()
        {
            if (CheckedChanged != null) CheckedChanged(this, EventArgs.Empty);
        }

        public FlatCheck()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            Font = new Font("Microsoft YaHei UI", 9.5f);
            BackColor = C.BgCard;
            ForeColor = C.Text;
            Cursor = Cursors.Hand;
            Height = 24;
        }

        protected override void OnClick(EventArgs e)
        {
            if (Enabled) Checked = !Checked;
            base.OnClick(e);
        }
        protected override void OnMouseEnter(EventArgs e) { hover = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { hover = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnEnabledChanged(EventArgs e) { Invalidate(); base.OnEnabledChanged(e); }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.Clear(BackColor);                         // 关键：先铺满，避免残留
            g.SmoothingMode = SmoothingMode.AntiAlias;

            Rectangle box = new Rectangle(1, (Height - 16) / 2, 16, 16);
            using (GraphicsPath p = Card.Round(box, 4))
            {
                Color fill = Checked ? C.Accent : C.BgInput;
                using (SolidBrush b = new SolidBrush(fill)) g.FillPath(b, p);
                Color edge = Checked ? C.Accent : (hover && Enabled ? C.AccentLight : C.Border);
                using (Pen pen = new Pen(edge)) g.DrawPath(pen, p);
            }
            if (Checked)
            {
                using (Pen pen = new Pen(Color.White, 2f))
                {
                    pen.StartCap = LineCap.Round; pen.EndCap = LineCap.Round;
                    g.DrawLines(pen, new Point[] {
                        new Point(box.X + 4, box.Y + 8),
                        new Point(box.X + 7, box.Y + 11),
                        new Point(box.X + 12, box.Y + 5) });
                }
            }
            Rectangle tr = new Rectangle(26, 0, Math.Max(0, Width - 26), Height);
            TextRenderer.DrawText(g, Text, Font, tr, Enabled ? (hover ? C.Text : C.Text2) : C.Dim,
                TextFormatFlags.Left | TextFormatFlags.VerticalCenter);
        }
    }

    // ---------- 自绘日志视图（柔和着色 + 自绘滚动条，替代原生 TextBox） ----------
    class LogView : Control
    {
        readonly object gate = new object();
        readonly List<string> items = new List<string>();
        int top;
        bool follow = true;
        bool dragThumb;
        int dragOffset;

        const int PadX = 12;
        const int PadY = 8;
        const int SbarW = 8;

        public LogView()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint |
                     ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            Font = new Font("Consolas", 9f);
            BackColor = C.BgDark;
            ForeColor = C.Text;
        }

        int LineH { get { return Font.Height + 2; } }
        int ViewH { get { return Math.Max(1, Height - PadY * 2); } }
        int VisCount { get { return Math.Max(1, ViewH / LineH); } }
        int TrackX { get { return Width - SbarW - 4; } }
        int Total { get { lock (gate) { return items.Count; } } }
        int MaxTop { get { return Math.Max(0, Total - VisCount); } }

        public void SetLines(IEnumerable<string> src)
        {
            lock (gate)
            {
                items.Clear();
                items.AddRange(src);
            }
            follow = true;
            if (IsHandleCreated && !IsDisposed)
            {
                top = MaxTop;
                Invalidate();
            }
        }

        public void Add(string s)
        {
            if (s == null) return;
            if (InvokeRequired)
            {
                try { BeginInvoke((MethodInvoker)delegate { Add(s); }); } catch { }
                return;
            }
            lock (gate)
            {
                items.Add(s);
                if (items.Count > 4000) items.RemoveRange(0, items.Count - 4000);
            }
            if (follow) top = MaxTop;
            if (IsHandleCreated && !IsDisposed) Invalidate();
        }

        void Clamp()
        {
            int mt = MaxTop;
            if (top > mt) top = mt;
            if (top < 0) top = 0;
            follow = top >= mt;
        }

        Rectangle Thumb()
        {
            int t = Total, v = VisCount, mt = MaxTop;
            if (mt <= 0) return Rectangle.Empty;
            int h = Math.Max(28, (int)((double)ViewH * v / t));
            int y = PadY + (int)((double)(ViewH - h) * top / mt);
            return new Rectangle(TrackX, y, SbarW, h);
        }

        static Color LogColor(string s)
        {
            string l = s.ToLowerInvariant();
            if (l.Contains("critical") || l.Contains("error") || l.Contains("fail"))
                return Color.FromArgb(0xE0, 0x7B, 0x7B);   // 柔红
            if (l.Contains("warn") || l.Contains("low:"))
                return Color.FromArgb(0xD9, 0xBE, 0x86);   // 柔黄
            if (l.Contains("thinking budget") || l.Contains(" live ") || l.Contains("[launcher]"))
                return C.Dim;                              // 弱化
            if (l.Contains("done") || l.Contains("ready") || l.Contains("loaded") || l.Contains("已就绪"))
                return Color.FromArgb(0xA8, 0xBE, 0xB0);   // 灰绿，不刺眼
            return Color.FromArgb(0xC4, 0xC6, 0xD3);       // 主灰白
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.Clear(BackColor);

            string[] view;
            lock (gate)
            {
                int n = Math.Min(VisCount, Math.Max(0, items.Count - top));
                view = new string[n];
                for (int i = 0; i < n; i++) view[i] = items[top + i];
            }

            int y = PadY;
            int lh = LineH;
            int tw = Math.Max(0, TrackX - PadX - 6);
            for (int i = 0; i < view.Length; i++)
            {
                TextRenderer.DrawText(g, view[i], Font, new Rectangle(PadX, y, tw, lh), LogColor(view[i]),
                    TextFormatFlags.Left | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding |
                    TextFormatFlags.EndEllipsis | TextFormatFlags.SingleLine);
                y += lh;
            }

            // 自绘滚动条：轨道 + 圆角滑块
            Rectangle track = new Rectangle(TrackX, PadY, SbarW, ViewH);
            using (SolidBrush b = new SolidBrush(C.BgMain)) g.FillRectangle(b, track);
            Rectangle th = Thumb();
            if (!th.IsEmpty)
            {
                g.SmoothingMode = SmoothingMode.AntiAlias;
                using (GraphicsPath p = Card.Round(th, 4))
                using (SolidBrush b = new SolidBrush(dragThumb ? C.AccentLight : C.BgHover))
                    g.FillPath(b, p);
            }
            else
            {
                using (SolidBrush b = new SolidBrush(C.BgMain))
                using (GraphicsPath p = Card.Round(track, 4)) g.FillPath(b, p);
            }
        }

        protected override void OnMouseEnter(EventArgs e)
        {
            if (CanFocus) Focus();
            base.OnMouseEnter(e);
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            if (e.Button == MouseButtons.Left && e.X >= TrackX - 6 && MaxTop > 0)
            {
                Rectangle th = Thumb();
                if (!th.IsEmpty && th.Contains(e.Location))
                {
                    dragThumb = true;
                    dragOffset = e.Y - th.Y;
                }
                else
                {
                    double ratio = (double)(e.Y - PadY) / Math.Max(1, ViewH);
                    top = (int)(ratio * MaxTop);
                    Clamp();
                    Invalidate();
                }
            }
            base.OnMouseDown(e);
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            if (dragThumb)
            {
                Rectangle th = Thumb();
                int h = th.IsEmpty ? 28 : th.Height;
                double ratio = (double)(e.Y - dragOffset - PadY) / Math.Max(1, ViewH - h);
                top = (int)(ratio * MaxTop);
                Clamp();
                Invalidate();
            }
            base.OnMouseMove(e);
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            dragThumb = false;
            Invalidate();
            base.OnMouseUp(e);
        }

        protected override void OnMouseWheel(MouseEventArgs e)
        {
            top -= (e.Delta / 120) * 3;
            Clamp();
            Invalidate();
            base.OnMouseWheel(e);
        }
    }

// ===================== 主窗口 =====================
    public class LauncherForm : Form
    {
        // ---------- 路径与常量 ----------
        const string BasaltRoot = @"G:\doubaoG";
        const string CudaBin = @"G:\doubaoG\cuda13\bin";
        const string BasaltUrl = "http://127.0.0.1:8090";
        const string V2Root = @"G:\dafeiyu_v2";
        const string V2StartScript = @"G:\dafeiyu_v2\start-v2.ps1";
        const string V2StopScript = @"G:\dafeiyu_v2\stop-v2.ps1";
        const string V2CheckScript = @"G:\dafeiyu_v2\check-v2.ps1";
        const string V2CloudConfig = @"G:\dafeiyu_v2\data\cloud_config.json";
        const int PetPort = 19399;
        const string PetScript = @"G:\dafeiyu_v2\start-pet.ps1";
        const int OliviaMailboxPort = 8000;
        const int OliviaBridgePort = 8091;
        const string OliviaScript = @"G:\dafeiyu_v2\olivia-lin-local\start-olivia.ps1";
        const int OliviaClientPort = 8787;
        const string OliviaClientScript = @"G:\dafeiyu_v2\olivia-lin-local\client-server\start-client.ps1";
        // 酒馆（SillyTavern）前端 8010 + 大肥鱼 OpenAI 兼容桥 11436；8000 留给林离信箱
        const int TavernPort = 8010;
        const int TavernBridgePort = 11436;
        const string TavernUrl = "http://127.0.0.1:8010";
        const string TavernScript = @"G:\SillyTavern\start-tavern.ps1";
        // 角色卡提取工具（Novalcard 大肥鱼外置版）：静态页由兼容桥 11436 同源托管在 /novalcard/
        const string NovalCardUrl = "http://127.0.0.1:11436/novalcard/";
        const string NovalCardPython = @"G:\dafeiyu_v2\venv\Scripts\python.exe";
        const string NovalCardBridge = @"G:\dafeiyu_v2\tools\dfy_st_bridge.py";
        const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        const string RunValue = "DoubaoAIStarterV2";

        // ---------- 控件 ----------
        Panel pageHost;
        Panel[] pages;
        NavItem[] navs;

        Label lblBasaltStatus, lblModel, lblVram, lblRam, lblRate, lblTotal, lblCtx;
        VBar barVram;
        FlatButton btnQuality, btnSpeed, btnUncensored, btnStop, btnOpen;

        Label lblDfyStatus, lblDfyInfo, lblV2HomeSub, lblV2Cloud, lblV2Kernel, lblV2Ports;
        Label lblPetPage, lblOliviaPage, lblOliviaClientPage, lblTavernPage, lblNovalCardPage;
        VBar barDfy;
        FlatButton btnDfyStart, btnDfyStop, btnDfyOpen, btnDfyCheck, btnDfyData;
        FlatButton btnPetStart, btnPetStop, btnOliviaStart, btnOliviaStop, btnOliviaClientStart, btnOliviaClientStop;
        FlatButton btnTavernStart, btnTavernStop, btnTavernOpen;
        FlatButton btnNovalCardStart, btnNovalCardOpen;

        Label lblSideState, lblBarState, lblBarPort, lblBarMem;
        FlatButton btnAllStart, btnAllStop;
        FlatCheck chkAuto, chkAutoServices;
        LogView logView;

        System.Windows.Forms.Timer timer;
        NotifyIcon tray;
        System.Threading.EventWaitHandle showEvent;

        // ---------- 后台采样 ----------
        class BState
        {
            public bool up, loaded, loading;
            public string health, metrics;
        }
        class DState
        {
            public List<int> pids = new List<int>();
            public int proxyCount, ovCount;
            public bool main, proxy, ov, mainPort, proxyPort, ovPort, dshWeb;
            public bool pet, olivia, oliviaClient, tavern, novalcard;
            public bool sampled;
        }
        BState bSt = new BState();
        DState dSt = new DState();
        readonly object stLock = new object();
        System.Threading.Thread sampler;
        volatile bool wantDetail = false;

        Process server;
        readonly object logLock = new object();
        readonly List<string> lines = new List<string>();
        StreamWriter logFile;
        string currentProfile = "";
        int busy = 0;
        bool actionBusy = false;
        bool autoStartMode, autoServicesMode;
        bool exiting = false;

        // ---------- 生命周期 ----------
        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            try
            {
                int dark = 1;
                DwmSetWindowAttribute(Handle, 20, ref dark, 4);
            }
            catch { }
        }

        [System.Runtime.InteropServices.DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int val, int size);

        public LauncherForm(bool autostart, bool bootServices, int startPage)
        {
            autoStartMode = autostart;
            autoServicesMode = bootServices;

            Text = "本地 AI 启动器 · 大肥鱼 v2";
            ClientSize = new Size(1060, 740);
            MinimumSize = new Size(1060, 740);
            MaximumSize = new Size(1060, 740);
            MaximizeBox = false;
            FormBorderStyle = FormBorderStyle.FixedSingle;
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = C.BgMain;
            Font = new Font("Microsoft YaHei UI", 9.75f);
            ForeColor = C.Text;
            DoubleBuffered = true;

            BuildUi();
            if (startPage > 0 && startPage < pages.Length) ShowPage(startPage);

            timer = new System.Windows.Forms.Timer();
            timer.Interval = 1200;
            timer.Tick += delegate { RefreshNow(); };
            timer.Start();

            sampler = new System.Threading.Thread(SampleLoop);
            sampler.IsBackground = true;
            sampler.Start();

            SetUpTray();
            InitLog();
            UpdateBasalt();
            UpdateDfy();

            AppendLog("[launcher] 本地 AI 启动器（大肥鱼 v2）就绪 · Basalt " + BasaltRoot + " · v2 " + V2Root);
            AppendLog("[launcher] 提示：v1 与 v2 共用端口，不能同时运行；本启动器管理 Basalt 模型与 v2 实例。");
        }

        protected override void OnLoad(EventArgs e)
        {
            base.OnLoad(e);
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            Location = new Point(wa.Left + (wa.Width - Width) / 2, wa.Top + (wa.Height - Height) / 2);
        }

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            ListenShowRequest();

            // 酒馆自动拉起：启动器一露脸就把 8010 前端 + 11436 桥带起来（已在跑则跳过）
            System.Windows.Forms.Timer autoTavern = new System.Windows.Forms.Timer();
            autoTavern.Interval = 2500;
            autoTavern.Tick += delegate
            {
                autoTavern.Stop();
                autoTavern.Dispose();
                bool up = PortOpen("127.0.0.1", TavernPort, 200)
                          && PortOpen("127.0.0.1", TavernBridgePort, 200);
                if (!up)
                {
                    AppendLog("[launcher] 自动拉起酒馆（8010 前端 + 11436 桥）");
                    StartTavern();
                }
                else
                {
                    AppendLog("[launcher] 酒馆已在运行（8010 + 11436），自动拉起跳过");
                }
            };
            autoTavern.Start();

            if (autoStartMode)
            {
                WindowState = FormWindowState.Minimized;
                Hide();
                if (autoServicesMode)
                {
                    AppendLog("[launcher] 自启参数：顺带启动服务");
                    System.Windows.Forms.Timer boot = new System.Windows.Forms.Timer();
                    boot.Interval = 4000;
                    boot.Tick += delegate
                    {
                        boot.Stop();
                        boot.Dispose();
                        StartAll();
                    };
                    boot.Start();
                }
            }
        }

        // ---------- 界面 ----------
        void BuildUi()
        {
            Panel header = new Panel();
            header.Dock = DockStyle.Top;
            header.Height = 56;
            header.BackColor = C.BgDark;
            header.Paint += delegate (object s, PaintEventArgs e)
            {
                using (Pen p = new Pen(C.Border)) e.Graphics.DrawLine(p, 0, header.Height - 1, header.Width, header.Height - 1);
            };

            Label dot = new Label();
            dot.Text = "●";
            dot.Font = new Font("Microsoft YaHei UI", 13f);
            dot.ForeColor = C.Accent;
            dot.AutoSize = true;
            dot.Location = new Point(20, 15);
            header.Controls.Add(dot);

            Label title = new Label();
            title.Text = "本地 AI";
            title.Font = new Font("Microsoft YaHei UI", 13.5f, FontStyle.Bold);
            title.ForeColor = C.Text;
            title.AutoSize = true;
            title.Location = new Point(44, 14);
            header.Controls.Add(title);

            Label sub = new Label();
            sub.Text = "Basalt Qwen4 · 大肥鱼 v2";
            sub.Font = new Font("Microsoft YaHei UI", 8.5f);
            sub.ForeColor = C.AccentLight;
            sub.AutoSize = true;
            sub.Location = new Point(124, 22);
            header.Controls.Add(sub);

            lblSideState = new Label();
            lblSideState.Text = "●  检测中";
            lblSideState.Font = new Font("Microsoft YaHei UI", 9f);
            lblSideState.ForeColor = C.Dim;
            lblSideState.AutoSize = false;
            lblSideState.TextAlign = ContentAlignment.MiddleRight;
            lblSideState.Size = new Size(240, 24);
            lblSideState.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            lblSideState.Location = new Point(ClientSize.Width - 256, 16);
            header.Controls.Add(lblSideState);

            Panel bar = new Panel();
            bar.Dock = DockStyle.Bottom;
            bar.Height = 32;
            bar.BackColor = C.BgDark;
            bar.Paint += delegate (object s, PaintEventArgs e)
            {
                using (Pen p = new Pen(C.Border)) e.Graphics.DrawLine(p, 0, 0, bar.Width, 0);
            };

            lblBarState = new Label();
            lblBarState.Text = "●  未运行";
            lblBarState.Font = new Font("Microsoft YaHei UI", 8.5f);
            lblBarState.ForeColor = C.Dim;
            lblBarState.AutoSize = true;
            lblBarState.Location = new Point(16, 8);
            bar.Controls.Add(lblBarState);

            lblBarPort = new Label();
            lblBarPort.Text = "8090 ○   ·   11435 ○   ·   11437 ○   ·   1933 ○";
            lblBarPort.Font = new Font("Microsoft YaHei UI", 8.5f);
            lblBarPort.ForeColor = C.Dim;
            lblBarPort.AutoSize = true;
            lblBarPort.Location = new Point(180, 8);
            bar.Controls.Add(lblBarPort);

            lblBarMem = new Label();
            lblBarMem.Text = "内存 —";
            lblBarMem.Font = new Font("Microsoft YaHei UI", 8.5f);
            lblBarMem.ForeColor = C.Dim;
            lblBarMem.AutoSize = true;
            lblBarMem.Anchor = AnchorStyles.Top | AnchorStyles.Right;
            lblBarMem.Location = new Point(ClientSize.Width - 200, 8);
            bar.Controls.Add(lblBarMem);

            Panel side = new Panel();
            side.Dock = DockStyle.Left;
            side.Width = 160;
            side.BackColor = C.BgDark;
            side.Paint += delegate (object s, PaintEventArgs e)
            {
                using (Pen p = new Pen(C.Border)) e.Graphics.DrawLine(p, side.Width - 1, 0, side.Width - 1, side.Height);
            };

            string[] icons = new string[] { "🏠", "💻", "🐟", "🍺", "🎴", "📄", "⚙" };
            string[] names = new string[] { "主控台", "Basalt", "大肥鱼", "酒馆", "角色卡", "运行日志", "设置" };
            navs = new NavItem[names.Length];
            int y = 16;
            for (int i = 0; i < names.Length; i++)
            {
                NavItem it = new NavItem(icons[i], names[i]);
                it.Width = 160;
                it.Location = new Point(0, y);
                int idx = i;
                it.Click += delegate { ShowPage(idx); };
                side.Controls.Add(it);
                navs[i] = it;
                y += 46;
            }

            Label ver = new Label();
            ver.Text = "Qwen4-35B-A3B · v2.0";
            ver.Font = new Font("Microsoft YaHei UI", 7.5f);
            ver.ForeColor = C.Dim;
            ver.AutoSize = false;
            ver.TextAlign = ContentAlignment.MiddleCenter;
            ver.Size = new Size(160, 20);
            ver.Anchor = AnchorStyles.Bottom | AnchorStyles.Left;
            ver.Location = new Point(0, 10);
            side.Controls.Add(ver);
            side.Resize += delegate { ver.Location = new Point(0, side.Height - 26); };

            pageHost = new Panel();
            pageHost.Dock = DockStyle.Fill;
            pageHost.BackColor = C.BgMain;

            pages = new Panel[7];
            for (int i = 0; i < pages.Length; i++)
            {
                pages[i] = new Panel();
                pages[i].Dock = DockStyle.Fill;
                pages[i].BackColor = C.BgMain;
                pages[i].Visible = false;
                pages[i].AutoScroll = true;
                pageHost.Controls.Add(pages[i]);
            }

            Controls.Add(pageHost);
            Controls.Add(side);
            Controls.Add(bar);
            Controls.Add(header);

            pages[0].BringToFront();
            BuildHomePage(pages[0]);
            BuildBasaltPage(pages[1]);
            BuildDfyPage(pages[2]);
            BuildTavernPage(pages[3]);
            BuildNovalCardPage(pages[4]);
            BuildLogPage(pages[5]);
            BuildSettingsPage(pages[6]);
            ShowPage(0);
        }

        void ShowPage(int i)
        {
            for (int k = 0; k < pages.Length; k++)
            {
                pages[k].Visible = (k == i);
                navs[k].SetActive(k == i);
            }
            wantDetail = (i == 1);
            pages[i].Invalidate(true);
            pages[i].Refresh();
            if (i == 5) DumpLog();
            RefreshNow();
        }

        void DumpLog()
        {
            if (logView == null) return;
            lock (logLock) logView.SetLines(lines);
        }

        Label Head(string text, int x, int y)
        {
            Label l = new Label();
            l.Text = text;
            l.Font = new Font("Microsoft YaHei UI", 10.5f, FontStyle.Bold);
            l.ForeColor = C.AccentLight;
            l.AutoSize = true;
            l.Location = new Point(x, y);
            return l;
        }

        Label Info(string text, int x, int y)
        {
            Label l = new Label();
            l.Text = text;
            l.ForeColor = C.Text2;
            l.Font = new Font("Microsoft YaHei UI", 9.5f);
            l.AutoSize = true;
            l.Location = new Point(x, y);
            return l;
        }

        FlatButton Btn(string text, int x, int y, int w, int h, Color bg, Color fg)
        {
            FlatButton b = new FlatButton();
            b.Text = text;
            b.Location = new Point(x, y);
            b.Size = new Size(w, h);
            b.Bg = bg;
            b.Fg = fg;
            b.Border = bg == C.BgHover ? C.Border : bg;
            return b;
        }

        // ---- 主控台 ----
        void BuildHomePage(Panel p)
        {
            Card c1 = new Card();
            c1.Location = new Point(24, 20);
            c1.Size = new Size(852, 210);
            p.Controls.Add(c1);

            c1.Controls.Add(Head("Basalt · Qwen4-35B-A3B", 20, 16));

            lblBasaltStatus = new Label();
            lblBasaltStatus.Text = "●  检测中…";
            lblBasaltStatus.Font = new Font("Microsoft YaHei UI", 10f, FontStyle.Bold);
            lblBasaltStatus.ForeColor = C.Dim;
            lblBasaltStatus.AutoSize = true;
            lblBasaltStatus.Location = new Point(20, 48);
            c1.Controls.Add(lblBasaltStatus);

            lblModel = Info("模型：—", 20, 76);
            c1.Controls.Add(lblModel);

            lblCtx = Info("上下文：—", 380, 76);
            c1.Controls.Add(lblCtx);

            lblVram = Info("显存：—", 20, 102);
            c1.Controls.Add(lblVram);

            barVram = new VBar();
            barVram.BackColor = C.BgCard;
            barVram.Location = new Point(20, 126);
            barVram.Size = new Size(812, 14);
            c1.Controls.Add(barVram);

            lblRam = Info("内存：—", 20, 148);
            c1.Controls.Add(lblRam);

            lblRate = Info("生成速率：—", 380, 148);
            c1.Controls.Add(lblRate);

            lblTotal = Info("累计：—", 620, 148);
            c1.Controls.Add(lblTotal);

            Card c2 = new Card();
            c2.Location = new Point(24, 244);
            c2.Size = new Size(852, 168);
            p.Controls.Add(c2);

            c2.Controls.Add(Head("大肥鱼 v2 · 独立实例", 20, 16));

            lblDfyStatus = new Label();
            lblDfyStatus.Text = "●  检测中…";
            lblDfyStatus.Font = new Font("Microsoft YaHei UI", 10f, FontStyle.Bold);
            lblDfyStatus.ForeColor = C.Dim;
            lblDfyStatus.AutoSize = true;
            lblDfyStatus.Location = new Point(20, 48);
            c2.Controls.Add(lblDfyStatus);

            lblV2HomeSub = Info("云代理 11435：— · OV 1933：— · DSH 网页 6812：—", 20, 76);
            c2.Controls.Add(lblV2HomeSub);

            barDfy = new VBar();
            barDfy.BackColor = C.BgCard;
            barDfy.Location = new Point(20, 100);
            barDfy.Size = new Size(812, 14);
            barDfy.FillStart = C.Green;
            c2.Controls.Add(barDfy);

            lblDfyInfo = Info("主对话：云端 API（deepseek-flash）· 数据在 G:\\dafeiyu_v2\\data", 20, 122);
            c2.Controls.Add(lblDfyInfo);

            btnAllStart = Btn("⚡  一键全部启动", 24, 428, 300, 52, C.Accent, Color.White);
            btnAllStart.Font = new Font("Microsoft YaHei UI", 12f, FontStyle.Bold);
            btnAllStart.Radius = 8;
            btnAllStart.Click += delegate { StartAll(); };
            p.Controls.Add(btnAllStart);

            btnAllStop = Btn("全部停止", 336, 428, 168, 52, Color.FromArgb(61, 31, 31), C.Red);
            btnAllStop.Font = new Font("Microsoft YaHei UI", 10.5f, FontStyle.Bold);
            btnAllStop.Radius = 8;
            btnAllStop.Click += delegate { StopAll(); };
            p.Controls.Add(btnAllStop);

            Label tip = Info("启动器关窗口只收进托盘，服务会继续跑。要退出请用托盘菜单。", 24, 496);
            tip.ForeColor = C.Dim;
            p.Controls.Add(tip);
        }

        // ---- Basalt 页（与 v1 完全一致的本地大模型启停按钮） ----
        void BuildBasaltPage(Panel p)
        {
            Card card = new Card();
            card.Location = new Point(24, 20);
            card.Size = new Size(852, 330);
            p.Controls.Add(card);

            card.Controls.Add(Head("运行状态", 20, 16));

            Label s = new Label();
            s.Text = "服务：127.0.0.1:8090";
            s.ForeColor = C.Text2;
            s.AutoSize = true;
            s.Location = new Point(20, 48);
            card.Controls.Add(s);

            Label m = Info("当前模型：—", 20, 78);
            m.Name = "lblBModel";
            card.Controls.Add(m);

            Label ctx = Info("上下文窗口：—", 380, 78);
            ctx.Name = "lblBCtx";
            card.Controls.Add(ctx);

            Label vr = Info("显存占用：—", 20, 110);
            vr.Name = "lblBVram";
            card.Controls.Add(vr);

            VBar vb = new VBar();
            vb.Name = "barBVram";
            vb.Location = new Point(20, 136);
            vb.Size = new Size(812, 14);
            card.Controls.Add(vb);

            Label rm = Info("物理内存：—", 20, 160);
            rm.Name = "lblBRam";
            card.Controls.Add(rm);

            Label rt = Info("生成速率：—", 380, 160);
            rt.Name = "lblBRate";
            card.Controls.Add(rt);

            Label tt = Info("累计：—", 20, 192);
            tt.Name = "lblBTotal";
            card.Controls.Add(tt);

            Label p2 = Info("权重：19.6 GiB · 显存 10.1 GiB + 内存 9.5 GiB · 单槽 32768 ctx", 20, 224);
            p2.ForeColor = C.Dim;
            card.Controls.Add(p2);

            Label p3 = Info("提示：质量档吃约 20 GB 内存，Ollama 常驻模型会被启动脚本自动卸载。", 20, 250);
            p3.ForeColor = C.Dim;
            card.Controls.Add(p3);

            btnQuality = Btn("质量档  32K · 读图", 24, 370, 220, 46, C.BgHover, C.Text);
            btnQuality.Click += delegate { StartProfile("quality"); };
            p.Controls.Add(btnQuality);

            btnSpeed = Btn("速度档  128K · 纯文本", 256, 370, 220, 46, C.BgHover, C.Text);
            btnSpeed.Click += delegate { StartProfile("speed"); };
            p.Controls.Add(btnSpeed);

            btnUncensored = Btn("无审查档  32K · 看图（消融包）", 24, 424, 452, 46, C.BgHover, C.Text);
            btnUncensored.Click += delegate { StartProfile("uncensored"); };
            p.Controls.Add(btnUncensored);

            btnStop = Btn("停止 Basalt", 488, 370, 168, 46, Color.FromArgb(61, 31, 31), C.Red);
            btnStop.Click += delegate { StopServer(); };
            p.Controls.Add(btnStop);

            btnOpen = Btn("打开网页", 668, 370, 168, 46, C.BgHover, C.Text);
            btnOpen.Click += delegate { OpenBasaltPage(); };
            p.Controls.Add(btnOpen);

            Label note = Info("切档会先停掉当前服务再拉起另一份配置，约 15 秒加载完 32 GiB 权重；无审查档为消融包，长文事实性下降。", 24, 478);
            note.ForeColor = C.Dim;
            p.Controls.Add(note);
        }

        // ---- 大肥鱼 v2 页 ----
        void BuildDfyPage(Panel p)
        {
            Card card = new Card();
            card.Location = new Point(24, 20);
            card.Size = new Size(852, 294);
            p.Controls.Add(card);

            card.Controls.Add(Head("大肥鱼 v2 · 独立实例 · 主对话走云端", 20, 16));

            Label s1 = Info("数据目录：G:\\dafeiyu_v2\\data   ·   源码/环境：G:\\dafeiyu_v2   ·   不碰 v1", 20, 48);
            card.Controls.Add(s1);

            lblV2Cloud = Info("主对话：云端 API（deepseek-flash）· 云代理 127.0.0.1:11435 → api.deepseek.com", 20, 76);
            lblV2Cloud.ForeColor = C.Dim;
            card.Controls.Add(lblV2Cloud);

            lblV2Kernel = Info("工作内核：dfysdk（0.3.0-rc.3，23 插件）· 旧 headless 已隔离", 20, 104);
            lblV2Kernel.ForeColor = C.Dim;
            card.Controls.Add(lblV2Kernel);

            lblV2Ports = Info("主程序 11437/11439：— · 云代理 11435：— · OV 1933：— · DSH 网页 6812：—", 20, 132);
            lblV2Ports.ForeColor = C.Dim;
            card.Controls.Add(lblV2Ports);

            Label s4 = Info("进程：venv 父进程 + 系统 python 子进程，窗口属于子进程，这是正常现象。", 20, 160);
            s4.ForeColor = C.Dim;
            card.Controls.Add(s4);

            Label s5 = Info("关闭窗口 = 收进托盘；要彻底停掉请用下面的“停止大肥鱼”。", 20, 188);
            s5.ForeColor = C.Dim;
            card.Controls.Add(s5);

            Label s6 = Info("提示：本地大模型到左侧 Basalt 页启动（质量档 / 速度档 / 无审查档）；v2 默认聊天走云端。", 20, 226);
            s6.ForeColor = C.Dim;
            card.Controls.Add(s6);

            btnDfyStart = Btn("启动大肥鱼", 24, 334, 200, 46, C.Accent, Color.White);
            btnDfyStart.Click += delegate { StartDfy(); };
            p.Controls.Add(btnDfyStart);

            btnDfyStop = Btn("停止大肥鱼", 236, 334, 200, 46, Color.FromArgb(61, 31, 31), C.Red);
            btnDfyStop.Click += delegate { StopDfy(); };
            p.Controls.Add(btnDfyStop);

            btnDfyOpen = Btn("打开大肥鱼窗口", 448, 334, 200, 46, C.BgHover, C.Text);
            btnDfyOpen.Click += delegate { OpenDfy(); };
            p.Controls.Add(btnDfyOpen);

            btnDfyCheck = Btn("自检 -Deep", 660, 334, 216, 46, C.BgHover, C.Cyan);
            btnDfyCheck.Click += delegate { RunCheck(); };
            p.Controls.Add(btnDfyCheck);

            btnDfyData = Btn("打开数据目录", 24, 394, 200, 42, C.BgHover, C.Text);
            btnDfyData.Click += delegate { OpenDataDir(); };
            p.Controls.Add(btnDfyData);

            Label note = Info("启动/停止只调用 v2 的 start-v2.ps1 / stop-v2.ps1；v1 与 v2 共用端口，不能同时运行；模型服务 8090 由 Basalt 页管理。", 24, 456);
            note.ForeColor = C.Dim;
            p.Controls.Add(note);

            // ---- 桌宠：v2 独立副本，停大肥鱼不连带 ----
            Label petHead = new Label();
            petHead.Text = "桌面宠物 · 独立进程组（喂话桥 19399）";
            petHead.Font = new Font("Microsoft YaHei UI", 10f, FontStyle.Bold);
            petHead.ForeColor = C.Text2;
            petHead.AutoSize = true;
            petHead.Location = new Point(24, 500);
            p.Controls.Add(petHead);

            lblPetPage = Info("桌宠 19399：检测中…", 24, 528);
            p.Controls.Add(lblPetPage);

            btnPetStart = Btn("启动桌宠", 24, 554, 180, 42, C.Accent, Color.White);
            btnPetStart.Click += delegate { StartPet(); RefreshNow(); };
            p.Controls.Add(btnPetStart);

            btnPetStop = Btn("停止桌宠", 216, 554, 180, 42, Color.FromArgb(61, 31, 31), C.Red);
            btnPetStop.Click += delegate { StopPet(); RefreshNow(); };
            p.Controls.Add(btnPetStop);

            Label proxyHint = Info("停“大肥鱼”不影响桌宠与林离信箱；“全部停止”才一起关闭。", 24, 610);
            proxyHint.ForeColor = C.Dim;
            p.Controls.Add(proxyHint);

            Label petHint = Info("脚本：G:\\dafeiyu_v2\\start-pet.ps1 · G:\\dafeiyu_v2\\olivia-lin-local（v2 独立副本）。", 24, 632);
            petHint.ForeColor = C.Dim;
            p.Controls.Add(petHint);

            // ---- 林离信箱：v2 独立副本（信箱 8000 + 联动桥 8091） ----
            Label oliviaHead = new Label();
            oliviaHead.Text = "林离信箱 · 独立进程组（信箱 8000 / 联动桥 8091）";
            oliviaHead.Font = new Font("Microsoft YaHei UI", 10f, FontStyle.Bold);
            oliviaHead.ForeColor = C.Text2;
            oliviaHead.AutoSize = true;
            oliviaHead.Location = new Point(24, 668);
            p.Controls.Add(oliviaHead);

            lblOliviaPage = Info("林离信箱 8000：检测中…", 24, 696);
            p.Controls.Add(lblOliviaPage);

            btnOliviaStart = Btn("启动林离信箱", 24, 722, 180, 42, C.Accent, Color.White);
            btnOliviaStart.Click += delegate { StartOlivia(); RefreshNow(); };
            p.Controls.Add(btnOliviaStart);

            btnOliviaStop = Btn("停止林离信箱", 216, 722, 180, 42, Color.FromArgb(61, 31, 31), C.Red);
            btnOliviaStop.Click += delegate { StopOlivia(); RefreshNow(); };
            p.Controls.Add(btnOliviaStop);

            // ---- 林离客户端（A 形态本地假服务 8787）：复用同一联动桥 8091 ----
            Label oliviaClientHead = new Label();
            oliviaClientHead.Text = "林离客户端 · A 形态本地服务（mockserver 8787）";
            oliviaClientHead.Font = new Font("Microsoft YaHei UI", 10f, FontStyle.Bold);
            oliviaClientHead.ForeColor = C.Text2;
            oliviaClientHead.AutoSize = true;
            oliviaClientHead.Location = new Point(24, 778);
            p.Controls.Add(oliviaClientHead);

            lblOliviaClientPage = Info("客户端 8787：检测中…", 24, 806);
            p.Controls.Add(lblOliviaClientPage);

            btnOliviaClientStart = Btn("启动客户端服务", 24, 832, 180, 42, C.Accent, Color.White);
            btnOliviaClientStart.Click += delegate { StartOliviaClient(); RefreshNow(); };
            p.Controls.Add(btnOliviaClientStart);

            btnOliviaClientStop = Btn("停止客户端服务", 216, 832, 180, 42, Color.FromArgb(61, 31, 31), C.Red);
            btnOliviaClientStop.Click += delegate { StopOliviaClient(); RefreshNow(); };
            p.Controls.Add(btnOliviaClientStop);
        }

        // ---- 酒馆（SillyTavern）页 ----
        void BuildTavernPage(Panel p)
        {
            Card card = new Card();
            card.Location = new Point(24, 20);
            card.Size = new Size(852, 300);
            p.Controls.Add(card);

            card.Controls.Add(Head("酒馆 SillyTavern · 独立进程组（前端 8010 / 兼容桥 11436）", 20, 16));

            Label s1 = Info("模型不在这里配 Key：桥 11436 每次请求都读 G:\\dafeiyu_v2\\data\\cloud_config.json，跟着大肥鱼换模型/换 Key 自动走。", 20, 48);
            card.Controls.Add(s1);

            Label s2 = Info("云端：deepseek-flash（默认）/ deepseek-v4-pro   ·   本地：qwen4-quality / qwen4-speed / qwen4-uncensored", 20, 76);
            s2.ForeColor = C.Dim;
            card.Controls.Add(s2);

            Label s3 = Info("切本地档要先起 Basalt 8090（三档共用，一次只起一个），并把酒馆上下文改到约 32768。", 20, 104);
            s3.ForeColor = C.Dim;
            card.Controls.Add(s3);

            Label s4 = Info("酒馆数据：G:\\SillyTavern\\data\\default-user（角色卡 / 聊天记录 / 预设都在这里）", 20, 132);
            s4.ForeColor = C.Dim;
            card.Controls.Add(s4);

            Label s5 = Info("停“大肥鱼”不影响酒馆（云端模式下酒馆不依赖主程序）；“全部停止”才一起关闭。", 20, 160);
            s5.ForeColor = C.Dim;
            card.Controls.Add(s5);

            Label s6 = Info("端口说明：8000 留给林离信箱，所以酒馆用 8010。", 20, 188);
            s6.ForeColor = C.Dim;
            card.Controls.Add(s6);

            btnTavernStart = Btn("启动酒馆", 24, 340, 200, 46, C.Accent, Color.White);
            btnTavernStart.Click += delegate { StartTavern(); RefreshNow(); };
            p.Controls.Add(btnTavernStart);

            btnTavernStop = Btn("停止酒馆", 236, 340, 200, 46, Color.FromArgb(61, 31, 31), C.Red);
            btnTavernStop.Click += delegate { StopTavern(); RefreshNow(); };
            p.Controls.Add(btnTavernStop);

            btnTavernOpen = Btn("打开酒馆网页", 448, 340, 200, 46, C.BgHover, C.Text);
            btnTavernOpen.Click += delegate { OpenTavernPage(); };
            p.Controls.Add(btnTavernOpen);

            lblTavernPage = Info("酒馆 8010：检测中…", 24, 404);
            p.Controls.Add(lblTavernPage);

            Label note = Info("脚本 G:\\SillyTavern\\start-tavern.ps1（同时管 8010 前端与 11436 桥）；日志 G:\\dafeiyu_v2\\logs\\tavern.out.log。", 24, 436);
            note.ForeColor = C.Dim;
            p.Controls.Add(note);
        }

        // ---- 角色卡提取工具（Novalcard 大肥鱼外置版 · 本地网页） ----
        void BuildNovalCardPage(Panel p)
        {
            Card card = new Card();
            card.Location = new Point(24, 20);
            card.Size = new Size(852, 300);
            p.Controls.Add(card);

            card.Controls.Add(Head("角色卡提取工具 · Novalcard v5.9.0 大肥鱼外置版（本地网页 11436/novalcard/）", 20, 16));

            Label s1 = Info("导入小说 → 扫描角色 → 角色卡 / user 人设 / 世界书 / 文风蒸馏 / 开场白 → 打包导出酒馆可导入的角色卡 JSON。", 20, 48);
            card.Controls.Add(s1);

            Label s2 = Info("页面本体：G:\\dafeiyu_v2\\tools\\novalcard\\index.html（单文件、纯本地；由兼容桥 11436 同源托管，不联网）。", 20, 76);
            s2.ForeColor = C.Dim;
            card.Controls.Add(s2);

            Label s3 = Info("接口：默认 Base URL http://127.0.0.1:11436/v1，模型 deepseek-flash，Key 随便填占位（桥不校验）。", 20, 104);
            s3.ForeColor = C.Dim;
            card.Controls.Add(s3);

            Label s4 = Info("桥每次请求重读 cloud_config.json：云端 deepseek-flash / deepseek-v4-pro；本地 qwen4-* 需先起 Basalt（切本地前把分段/上下文上限调小）。", 20, 132);
            s4.ForeColor = C.Dim;
            card.Controls.Add(s4);

            Label s5 = Info("产物：生成的角色卡/世界书 JSON 由浏览器下载到“下载”目录，再到酒馆（8010）导入，或 大肥鱼 设置 → 人格卡 → 🎭 酒馆角色卡 导入。", 20, 160);
            s5.ForeColor = C.Dim;
            card.Controls.Add(s5);

            Label s6 = Info("只依赖桥 11436（和酒馆共用），不依赖酒馆 8010；停“酒馆”会连桥一起停。", 20, 188);
            s6.ForeColor = C.Dim;
            card.Controls.Add(s6);

            btnNovalCardStart = Btn("启动桥接 11436", 24, 340, 200, 46, C.Accent, Color.White);
            btnNovalCardStart.Click += delegate { StartNovalCardBridge(); RefreshNow(); };
            p.Controls.Add(btnNovalCardStart);

            btnNovalCardOpen = Btn("打开角色卡工具网页", 236, 340, 240, 46, C.BgHover, C.Text);
            btnNovalCardOpen.Click += delegate { OpenNovalCardPage(); };
            p.Controls.Add(btnNovalCardOpen);

            lblNovalCardPage = Info("桥接 11436：检测中…", 24, 404);
            p.Controls.Add(lblNovalCardPage);

            Label note = Info("网页地址 http://127.0.0.1:11436/novalcard/（仅本机回环）；改页面直接改 tools\\novalcard\\index.html，刷新即生效。", 24, 436);
            note.ForeColor = C.Dim;
            p.Controls.Add(note);
        }

        // ---- 日志页 ----
        void BuildLogPage(Panel p)
        {
            Panel wrap = new Panel();
            wrap.Location = new Point(24, 20);
            wrap.Size = new Size(852, 620);
            wrap.BackColor = C.BgDark;
            wrap.Padding = new Padding(12, 34, 12, 12);
            wrap.Paint += delegate (object s, PaintEventArgs e)
            {
                using (Pen pen = new Pen(C.Border))
                    e.Graphics.DrawRectangle(pen, 0, 0, wrap.Width - 1, wrap.Height - 1);
            };
            p.Controls.Add(wrap);

            Label t = new Label();
            t.Text = "运行日志（Basalt / v2 启停输出）";
            t.Location = new Point(12, 8);
            t.AutoSize = true;
            t.ForeColor = C.Text2;
            t.Font = new Font("Microsoft YaHei UI", 9f);
            wrap.Controls.Add(t);

            logView = new LogView();
            logView.Dock = DockStyle.Fill;
            wrap.Controls.Add(logView);
        }

        // ---- 设置页 ----
        void BuildSettingsPage(Panel p)
        {
            Card card = new Card();
            card.Location = new Point(24, 20);
            card.Size = new Size(852, 230);
            p.Controls.Add(card);

            card.Controls.Add(Head("开机自启", 20, 16));

            chkAuto = new FlatCheck();
            chkAuto.BackColor = C.BgCard;
            chkAuto.Text = "开机自启（登录后启动器进托盘待命，不加载模型）";
            chkAuto.Location = new Point(20, 52);
            chkAuto.Width = 700;
            chkAuto.Checked = AutoStartOn();
            chkAuto.CheckedChanged += delegate { ToggleAutoStart(); };
            card.Controls.Add(chkAuto);

            chkAutoServices = new FlatCheck();
            chkAutoServices.BackColor = C.BgCard;
            chkAutoServices.Text = "自启时顺带启动服务（按当前模式启动；本地模式会占用约 20 GB 内存）";
            chkAutoServices.Location = new Point(20, 84);
            chkAutoServices.Width = 700;
            chkAutoServices.Checked = AutoStartServices();
            chkAutoServices.Enabled = chkAuto.Checked;
            chkAutoServices.CheckedChanged += delegate { ToggleAutoStart(); };
            card.Controls.Add(chkAutoServices);

            Label tip = Info("注册表：HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\DoubaoAIStarterV2", 20, 124);
            tip.ForeColor = C.Dim;
            card.Controls.Add(tip);

            Label tip2 = Info("只勾第一项最省资源：开机后在托盘等着，你点“一键全部启动”再加载服务。", 20, 150);
            tip2.ForeColor = C.Dim;
            card.Controls.Add(tip2);

            Card card2 = new Card();
            card2.Location = new Point(24, 266);
            card2.Size = new Size(852, 310);
            p.Controls.Add(card2);

            card2.Controls.Add(Head("路径与端口", 20, 16));

            string[] rows = new string[] {
                "Basalt 引擎   G:\\doubaoG\\basalt\\bin\\basalt.exe",
                "模型配置   G:\\doubaoG\\configs\\quality.json · speed.json · uncensored.json",
                "大肥鱼 v2   G:\\dafeiyu_v2（venv + data + engine + web）",
                "启停脚本   G:\\dafeiyu_v2\\start-v2.ps1 · stop-v2.ps1 · check-v2.ps1",
                "云端配置   G:\\dafeiyu_v2\\data\\cloud_config.json（模式 cloud / 模型 deepseek-flash）",
                "桌宠 / 林离   G:\\dafeiyu_v2\\pet-venv · G:\\dafeiyu_v2\\olivia-lin-local",
                "端口   8090（Basalt） · 11435（云代理） · 11437/11439（v2 主程序） · 1933（OV） · 6812（DSH 按需）",
                "辅助端口   19399（桌宠） · 8000/8091（林离信箱） · 8787（林离客户端）",
                "角色卡工具   http://127.0.0.1:11436/novalcard/（页面 G:\\dafeiyu_v2\\tools\\novalcard\\index.html）"
            };
            int yy = 50;
            foreach (string r in rows)
            {
                Label l = Info(r, 20, yy);
                l.ForeColor = C.Text2;
                card2.Controls.Add(l);
                yy += 28;
            }
        }

        // ---------- 托盘 ----------
        void SetUpTray()
        {
            Icon appIcon = null;
            try
            {
                string iconSrc = @"G:\dafeiyu\app\大肥鱼AI.exe";
                if (File.Exists(iconSrc)) appIcon = Icon.ExtractAssociatedIcon(iconSrc);
            }
            catch { }
            if (appIcon == null) appIcon = SystemIcons.Application;
            Icon = appIcon;

            tray = new NotifyIcon();
            tray.Icon = appIcon;
            tray.Text = "本地 AI 启动器 · 大肥鱼 v2";
            tray.Visible = true;
            tray.DoubleClick += delegate { RestoreForm(); };

            ContextMenuStrip menu = new ContextMenuStrip();
            menu.Items.Add("显示面板", null, delegate { RestoreForm(); });
            menu.Items.Add("一键全部启动", null, delegate { StartAll(); });
            menu.Items.Add("全部停止", null, delegate { StopAll(); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("启动 Basalt 质量档", null, delegate { StartProfile("quality"); });
            menu.Items.Add("启动 Basalt 速度档", null, delegate { StartProfile("speed"); });
            menu.Items.Add("启动 Basalt 无审查档", null, delegate { StartProfile("uncensored"); });
            menu.Items.Add("停止 Basalt", null, delegate { StopServer(); });
            menu.Items.Add("打开 Basalt 网页", null, delegate { OpenBasaltPage(); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("启动大肥鱼 v2", null, delegate { StartDfy(); });
            menu.Items.Add("停止大肥鱼 v2", null, delegate { StopDfy(); });
            menu.Items.Add("打开大肥鱼窗口", null, delegate { OpenDfy(); });
            menu.Items.Add("打开数据目录", null, delegate { OpenDataDir(); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("启动桌宠", null, delegate { StartPet(); RefreshNow(); });
            menu.Items.Add("停止桌宠", null, delegate { StopPet(); RefreshNow(); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("启动林离信箱", null, delegate { StartOlivia(); RefreshNow(); });
            menu.Items.Add("停止林离信箱", null, delegate { StopOlivia(); RefreshNow(); });
            menu.Items.Add("启动客户端服务 8787", null, delegate { StartOliviaClient(); RefreshNow(); });
            menu.Items.Add("停止客户端服务 8787", null, delegate { StopOliviaClient(); RefreshNow(); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("启动酒馆", null, delegate { StartTavern(); RefreshNow(); });
            menu.Items.Add("停止酒馆", null, delegate { StopTavern(); RefreshNow(); });
            menu.Items.Add("打开酒馆网页", null, delegate { OpenTavernPage(); });
            menu.Items.Add("打开角色卡工具网页", null, delegate { OpenNovalCardPage(); });
            menu.Items.Add("启动兼容桥 11436", null, delegate { StartNovalCardBridge(); RefreshNow(); });
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add("退出启动器", null, delegate
            {
                exiting = true;
                if (tray != null) tray.Visible = false;
                Close();
                Application.Exit();
            });
            tray.ContextMenuStrip = menu;
        }

        void RestoreForm()
        {
            Show();
            WindowState = FormWindowState.Normal;
            Activate();
        }

        void ListenShowRequest()
        {
            try
            {
                showEvent = new System.Threading.EventWaitHandle(false,
                    System.Threading.EventResetMode.AutoReset, Program.ShowEventForApp);
            }
            catch { return; }

            System.Threading.Thread th = new System.Threading.Thread(delegate ()
            {
                while (true)
                {
                    try
                    {
                        showEvent.WaitOne();
                        BeginInvoke((MethodInvoker)delegate { RestoreForm(); });
                    }
                    catch { break; }
                }
            });
            th.IsBackground = true;
            th.Start();
        }

        protected override void OnResize(EventArgs e)
        {
            base.OnResize(e);
            if (WindowState == FormWindowState.Minimized)
            {
                Hide();
                if (tray != null)
                    tray.ShowBalloonTip(1200, "本地 AI 启动器", "已收进托盘，服务继续在后台运行。", ToolTipIcon.Info);
            }
        }

        protected override void OnFormClosing(FormClosingEventArgs e)
        {
            if (!exiting && e.CloseReason == CloseReason.UserClosing)
            {
                e.Cancel = true;
                Hide();
                if (tray != null)
                    tray.ShowBalloonTip(1200, "本地 AI 启动器", "已收进托盘。要退出请用托盘菜单。", ToolTipIcon.Info);
                return;
            }
            base.OnFormClosing(e);
        }

        // ---------- 日志 ----------
        void InitLog()
        {
            try
            {
                Directory.CreateDirectory(Path.Combine(V2Root, "logs"));
                logFile = new StreamWriter(Path.Combine(V2Root, @"logs\launcher-v2.log"), true, Encoding.UTF8);
                logFile.AutoFlush = true;
            }
            catch { }
        }

        void AppendLog(string s)
        {
            if (s == null) return;
            lock (logLock)
            {
                lines.Add(s);
                if (lines.Count > 800) lines.RemoveRange(0, lines.Count - 800);
                try { if (logFile != null) logFile.WriteLine(s); } catch { }
            }
            if (logView != null) logView.Add(s);
        }

        void AppendLogLines(string text)
        {
            if (string.IsNullOrEmpty(text)) return;
            string[] arr = text.Replace("\r\n", "\n").Replace("\r", "\n").Split('\n');
            for (int i = 0; i < arr.Length; i++)
            {
                string t = arr[i].TrimEnd();
                if (t.Length > 0) AppendLog(t);
            }
        }

        // ---------- HTTP / 解析 ----------
        static string Get(string url, int timeoutMs)
        {
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(url);
                req.Timeout = timeoutMs;
                req.ReadWriteTimeout = timeoutMs;
                req.Proxy = null;
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                using (StreamReader sr = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                    return sr.ReadToEnd();
            }
            catch { return null; }
        }

        static string Pick(string json, string key)
        {
            if (json == null) return null;
            Match m = Regex.Match(json, "\"" + Regex.Escape(key) + "\"\\s*:\\s*(\"([^\"]*)\"|([-0-9.]+)|null)");
            if (!m.Success) return null;
            if (m.Groups[2].Success) return m.Groups[2].Value;
            if (m.Groups[3].Success) return m.Groups[3].Value;
            return null;
        }

        static bool PickBool(string json, string key)
        {
            if (json == null) return false;
            Match m = Regex.Match(json, "\"" + Regex.Escape(key) + "\"\\s*:\\s*(true|false)");
            return m.Success && m.Groups[1].Value == "true";
        }

        static double PickNum(string json, string key)
        {
            string s = Pick(json, key);
            double v;
            if (s != null && double.TryParse(s, System.Globalization.NumberStyles.Float,
                    System.Globalization.CultureInfo.InvariantCulture, out v)) return v;
            return 0;
        }

        static string JsonField(string json, string key)
        {
            if (json == null) return "";
            Match m = Regex.Match(json, "\"" + Regex.Escape(key) + "\"\\s*:\\s*(\"([^\"]*)\"|([^,}\\s]+))");
            if (!m.Success) return "";
            if (m.Groups[2].Success) return m.Groups[2].Value;
            return m.Groups[3].Value;
        }

        // ---------- 模式 / 云端配置 ----------
        static string ReadCloudText()
        {
            try
            {
                if (!File.Exists(V2CloudConfig)) return "";
                return File.ReadAllText(V2CloudConfig, Encoding.UTF8);
            }
            catch { return ""; }
        }

        static bool IsLocalMode()
        {
            try
            {
                string txt = ReadCloudText();
                if (txt.Length == 0) return false; // v2 默认云端
                bool enabled = Regex.IsMatch(txt, "\"enabled\"\\s*:\\s*true");
                bool local = Regex.IsMatch(txt, "\"mode\"\\s*:\\s*\"local\"");
                return local || !enabled;
            }
            catch { return false; }
        }

        static string CloudModelName()
        {
            string t = ReadCloudText();
            string m = JsonField(t, "model");
            if (string.IsNullOrEmpty(m)) return "deepseek-flash";
            return m;
        }

        static string CloudHost()
        {
            string b = JsonField(ReadCloudText(), "base_url");
            try { if (b.Length > 0) return new Uri(b).Host; } catch { }
            return "api.deepseek.com";
        }

        // ---------- 状态 ----------
        static List<int> QueryPythonPids(Predicate<string> match)
        {
            List<int> list = new List<int>();
            System.Threading.Thread th = new System.Threading.Thread(delegate ()
            {
                try
                {
                    using (ManagementObjectSearcher searcher = new ManagementObjectSearcher(
                        "SELECT ProcessId, CommandLine FROM Win32_Process WHERE Name='pythonw.exe' OR Name='python.exe'"))
                    {
                        foreach (ManagementObject mo in searcher.Get())
                        {
                            object cmdObj = mo["CommandLine"];
                            string cmd = cmdObj == null ? "" : cmdObj.ToString();
                            if (match(cmd))
                            {
                                try { list.Add(Convert.ToInt32(mo["ProcessId"])); } catch { }
                            }
                        }
                    }
                }
                catch { }
            });
            th.IsBackground = true;
            th.Start();
            th.Join(4000);
            return list;
        }

        static List<int> DfyPids()
        {
            return QueryPythonPids(delegate (string cmd)
            {
                return cmd.IndexOf("大肥鱼AI.py", StringComparison.OrdinalIgnoreCase) >= 0
                       && cmd.IndexOf("dafeiyu_v2", StringComparison.OrdinalIgnoreCase) >= 0;
            });
        }

        static List<int> V2ProxyPids()
        {
            return QueryPythonPids(delegate (string cmd)
            {
                return cmd.IndexOf("cloud_proxy.py", StringComparison.OrdinalIgnoreCase) >= 0
                       && cmd.IndexOf("dafeiyu_v2", StringComparison.OrdinalIgnoreCase) >= 0;
            });
        }

        static List<int> V2OvPids()
        {
            return QueryPythonPids(delegate (string cmd)
            {
                return cmd.IndexOf("run_server.py", StringComparison.OrdinalIgnoreCase) >= 0
                       && cmd.IndexOf("dafeiyu_v2", StringComparison.OrdinalIgnoreCase) >= 0;
            });
        }

        void SampleLoop()
        {
            int n = 0;
            while (true)
            {
                try { SampleOnce(n); } catch { }
                n++;
                System.Threading.Thread.Sleep(1200);
            }
        }

        void SampleOnce(int n)
        {
            bool bUp = PortOpen("127.0.0.1", 8090, 150);
            string health = null, metrics = null;
            bool loaded = false, loading = false;
            bool detail = wantDetail;
            bool hasMetrics;
            lock (stLock) { hasMetrics = bSt.metrics != null; }
            if (bUp && detail)
            {
                health = Get(BasaltUrl + "/health", 800);
                loaded = PickBool(health, "loaded");
                loading = PickBool(health, "loading");
                if (loaded && (n % 3 == 0 || !hasMetrics)) metrics = Get(BasaltUrl + "/metrics", 1500);
            }

            bool mainPort = PortOpen("127.0.0.1", 11437, 120) || PortOpen("127.0.0.1", 11439, 120);
            bool proxyPort = PortOpen("127.0.0.1", 11435, 120);
            bool ovPort = PortOpen("127.0.0.1", 1933, 120);
            bool dshWeb = PortOpen("127.0.0.1", 6812, 120);
            bool pet = PortOpen("127.0.0.1", PetPort, 100);
            bool olivia = PortOpen("127.0.0.1", OliviaMailboxPort, 100)
                          && PortOpen("127.0.0.1", OliviaBridgePort, 100);
            bool oliviaClient = PortOpen("127.0.0.1", OliviaClientPort, 100);
            // 酒馆：前端 8010 与桥 11436 都在才算就绪
            bool tavern = PortOpen("127.0.0.1", TavernPort, 100)
                          && PortOpen("127.0.0.1", TavernBridgePort, 100);
            // 角色卡工具（Novalcard 外置版）：只探兼容桥 11436（页面由桥托管）
            bool novalcard = PortOpen("127.0.0.1", TavernBridgePort, 100);

            List<int> pids;
            int proxyCount, ovCount;
            lock (stLock)
            {
                pids = dSt.pids;
                proxyCount = dSt.proxyCount;
                ovCount = dSt.ovCount;
            }
            if (!dSt.sampled || n % 5 == 0)
            {
                pids = DfyPids();
                proxyCount = V2ProxyPids().Count;
                ovCount = V2OvPids().Count;
            }

            lock (stLock)
            {
                bSt.up = bUp;
                bSt.health = health;
                if (!bUp || (health != null && !loaded && !loading))
                    bSt.metrics = null;
                else if (metrics != null)
                    bSt.metrics = metrics;
                bSt.loaded = loaded;
                bSt.loading = loading;

                dSt.pids = pids;
                dSt.proxyCount = proxyCount;
                dSt.ovCount = ovCount;
                dSt.main = pids.Count > 0;
                dSt.proxy = proxyCount > 0;
                dSt.ov = ovCount > 0;
                dSt.mainPort = mainPort;
                dSt.proxyPort = proxyPort;
                dSt.ovPort = ovPort;
                dSt.dshWeb = dshWeb;
                dSt.pet = pet;
                dSt.olivia = olivia;
                dSt.oliviaClient = oliviaClient;
                dSt.tavern = tavern;
                dSt.novalcard = novalcard;
                dSt.sampled = true;
            }
        }

        static void SetT(Label l, string s)
        {
            if (l != null && l.Text != s) l.Text = s;
        }

        void RefreshNow()
        {
            if (System.Threading.Interlocked.CompareExchange(ref busy, 1, 0) != 0) return;
            try
            {
                UpdateBasalt();
                UpdateDfy();
            }
            finally { System.Threading.Interlocked.Exchange(ref busy, 0); }
        }

        Label FindInPage(int page, string name)
        {
            Control[] hit = pages[page].Controls.Find(name, true);
            return hit.Length > 0 ? hit[0] as Label : null;
        }

        VBar FindBar(int page, string name)
        {
            Control[] hit = pages[page].Controls.Find(name, true);
            return hit.Length > 0 ? hit[0] as VBar : null;
        }

        void UpdateBasalt()
        {
            string health, metrics;
            bool up, loaded, loading;
            bool detail = wantDetail;
            lock (stLock)
            {
                health = bSt.health;
                metrics = bSt.metrics;
                up = bSt.up;
                loaded = bSt.loaded;
                loading = bSt.loading;
            }

            Label bModel = FindInPage(1, "lblBModel");
            Label bCtx = FindInPage(1, "lblBCtx");
            Label bVram = FindInPage(1, "lblBVram");
            Label bRam = FindInPage(1, "lblBRam");
            Label bRate = FindInPage(1, "lblBRate");
            Label bTotal = FindInPage(1, "lblBTotal");
            VBar bBar = FindBar(1, "barBVram");

            if (!up)
            {
                lblBasaltStatus.Text = "●  未运行";
                lblBasaltStatus.ForeColor = C.Dim;
                lblModel.Text = "模型：—";
                lblCtx.Text = "上下文：—";
                lblRate.Text = "生成速率：—";
                lblTotal.Text = "累计：—";
                lblVram.Text = "显存：—";
                lblRam.Text = "内存：—";
                barVram.Value = 0;

                if (bModel != null) bModel.Text = "当前模型：—";
                if (bCtx != null) bCtx.Text = "上下文窗口：—";
                if (bVram != null) bVram.Text = "显存占用：—";
                if (bRam != null) bRam.Text = "物理内存：—";
                if (bRate != null) bRate.Text = "生成速率：—";
                if (bTotal != null) bTotal.Text = "累计：—";
                if (bBar != null) bBar.Value = 0;

                btnStop.Enabled = false;
                btnOpen.Enabled = false;
                btnQuality.Enabled = true;
                btnSpeed.Enabled = true;
                btnUncensored.Enabled = true;
                SetBarState("●  未运行", C.Dim);
                return;
            }

            btnStop.Enabled = true;
            btnOpen.Enabled = true;
            btnQuality.Enabled = !loading;
            btnSpeed.Enabled = !loading;
            btnUncensored.Enabled = !loading;

            string model = Pick(health, "model");
            double ctx = PickNum(health, "max_context");
            string percent = Pick(health, "percent");

            Color stColor;
            string stText;
            double reqsProbe = metrics == null ? 0 : PickNum(metrics, "requests");
            bool ready = loaded || (!loading && reqsProbe > 0) || (up && !detail && !loading);
            if (ready)
            {
                stColor = C.Green;
                string tag = currentProfile != ""
                    ? ProfileName(currentProfile)
                    : (model != null ? model : "");
                stText = "●  已就绪" + (tag == "" ? "" : "  ·  " + tag);
            }
            else if (loading)
            {
                stColor = C.Orange;
                stText = "●  加载中…" + (percent != null ? "  " + percent + "%" : "");
            }
            else
            {
                stColor = C.Orange;
                stText = "●  服务已启动，等待模型";
            }
            lblBasaltStatus.Text = stText;
            lblBasaltStatus.ForeColor = stColor;

            if (model != null)
            {
                lblModel.Text = "模型：" + model;
                lblCtx.Text = string.Format("上下文：{0:N0}", ctx);
                if (bModel != null) bModel.Text = "当前模型：" + model;
                if (bCtx != null) bCtx.Text = string.Format("上下文窗口：{0:N0}", ctx);
            }

            if (metrics != null)
            {
                double memUsed = PickNum(metrics, "mem_used");
                double memTotal = PickNum(metrics, "mem_total");
                double ramUsed = PickNum(metrics, "ram_used");
                double ramTotal = PickNum(metrics, "ram_total");
                double tokS = PickNum(metrics, "tok_s");
                double written = PickNum(metrics, "written");
                double reqs = PickNum(metrics, "requests");

                if (memTotal > 0)
                {
                    double pct = memUsed / memTotal * 100.0;
                    barVram.Value = (int)Math.Max(0, Math.Min(100, pct));
                    string vs = string.Format("{0:N1} / {1:N1} GB   ({2:N0}%)",
                        memUsed / 1073741824.0, memTotal / 1073741824.0, pct);
                    lblVram.Text = "显存：" + vs;
                    if (bVram != null) bVram.Text = "显存占用：" + vs;
                    if (bBar != null) bBar.Value = barVram.Value;
                }
                if (ramTotal > 0)
                {
                    string rs = string.Format("{0:N1} / {1:N1} GB",
                        ramUsed / 1073741824.0, ramTotal / 1073741824.0);
                    lblRam.Text = "内存：" + rs;
                    if (bRam != null) bRam.Text = "物理内存：" + rs;
                    if (lblBarMem != null) lblBarMem.Text = "内存 " + rs;
                }
                string rate = tokS > 0 ? tokS.ToString("N1") + " tok/s" : "空闲";
                lblRate.Text = "生成速率：" + rate;
                if (bRate != null) bRate.Text = "生成速率：" + rate;

                string tot = string.Format("{0:N0} 次请求 · {1:N0} 输出 token", reqs, written);
                lblTotal.Text = "累计：" + tot;
                if (bTotal != null) bTotal.Text = "累计：" + tot;
            }

            SetBarState(stText, stColor);
        }

        void SetBarState(string text, Color c)
        {
            string shortSt = "●  未运行";
            if (text.IndexOf("已就绪") >= 0) shortSt = "●  运行中";
            else if (text.IndexOf("加载") >= 0) shortSt = "●  加载中";
            else if (text.IndexOf("启动中") >= 0) shortSt = "●  启动中";
            else if (text.IndexOf("等待模型") >= 0) shortSt = "●  等待模型";

            if (lblSideState != null)
            {
                SetT(lblSideState, text.Replace("●", "·"));
                lblSideState.ForeColor = c;
            }
            if (lblBarState != null)
            {
                SetT(lblBarState, shortSt);
                lblBarState.ForeColor = c;
            }
        }

        void UpdateDfy()
        {
            List<int> pids;
            bool proxy, ov, mainPort, proxyPort, ovPort, dshWeb;
            bool pet, olivia, oliviaClient, tavern, novalcard;
            int proxyCount, ovCount;
            bool bUp;
            lock (stLock)
            {
                pids = new List<int>(dSt.pids);
                proxy = dSt.proxy;
                ov = dSt.ov;
                proxyCount = dSt.proxyCount;
                ovCount = dSt.ovCount;
                mainPort = dSt.mainPort;
                proxyPort = dSt.proxyPort;
                ovPort = dSt.ovPort;
                dshWeb = dSt.dshWeb;
                pet = dSt.pet;
                olivia = dSt.olivia;
                oliviaClient = dSt.oliviaClient;
                tavern = dSt.tavern;
                novalcard = dSt.novalcard;
                bUp = bSt.up;
            }
            bool main = pids.Count > 0;
            bool local = IsLocalMode();
            string model = CloudModelName();
            string host = CloudHost();
            string upstream = local ? "本地 Basalt 8090" : ("云端 API（" + model + " → " + host + "）");

            bool conflict = (mainPort && !main) || (proxyPort && !proxy) || (ovPort && !ov);

            if (main && mainPort)
            {
                lblDfyStatus.Text = "●  运行中  ·  PID " + string.Join(",", pids.ConvertAll(p => p.ToString()).ToArray());
                lblDfyStatus.ForeColor = C.Green;
                btnDfyStart.Enabled = false;
                btnDfyStop.Enabled = true;
                barDfy.Value = 100;
            }
            else if (main)
            {
                lblDfyStatus.Text = "●  启动中…  ·  PID " + string.Join(",", pids.ConvertAll(p => p.ToString()).ToArray());
                lblDfyStatus.ForeColor = C.Orange;
                btnDfyStart.Enabled = false;
                btnDfyStop.Enabled = true;
                barDfy.Value = 60;
            }
            else if (conflict)
            {
                lblDfyStatus.Text = "●  端口被 v1 占用";
                lblDfyStatus.ForeColor = C.Orange;
                btnDfyStart.Enabled = false;
                btnDfyStop.Enabled = false;
                barDfy.Value = 0;
            }
            else
            {
                lblDfyStatus.Text = "●  未运行";
                lblDfyStatus.ForeColor = C.Dim;
                btnDfyStart.Enabled = !actionBusy;
                btnDfyStop.Enabled = false;
                barDfy.Value = 0;
            }

            if (lblDfyInfo != null)
            {
                lblDfyInfo.Text = main && mainPort
                    ? "主对话：" + upstream + " · 数据在 G:\\dafeiyu_v2\\data"
                    : "主对话：" + upstream + " · 数据在 G:\\dafeiyu_v2\\data";
                lblDfyInfo.ForeColor = conflict ? C.Orange : C.Text2;
            }

            if (lblV2HomeSub != null)
            {
                lblV2HomeSub.Text = string.Format("云代理 11435：{0} · OV 1933：{1} · DSH 网页 6812：{2}",
                    proxyPort ? (proxy ? "运行中" : "被占用") : "未启动",
                    ovPort ? (ov ? "运行中" : "被占用") : "未启动",
                    dshWeb ? "运行中" : (main ? "按需" : "未启动"));
                lblV2HomeSub.ForeColor = conflict ? C.Orange : C.Text2;
            }

            if (lblV2Cloud != null)
                lblV2Cloud.Text = "主对话：" + upstream + " · 云代理 127.0.0.1:11435";
            if (lblV2Kernel != null)
                lblV2Kernel.Text = "工作内核：dfysdk（0.3.0-rc.3，23 插件）· 旧 headless 已隔离";
            if (lblV2Ports != null)
            {
                lblV2Ports.Text = string.Format("主程序 11437/11439：{0} · 云代理 11435：{1} · OV 1933：{2} · DSH 网页 6812：{3}",
                    mainPort ? (main ? "运行中" : "被 v1 占用") : "未启动",
                    proxyPort ? (proxy ? "运行中 (pid×" + proxyCount + ")" : "被 v1 占用") : "未启动",
                    ovPort ? (ov ? "运行中 (pid×" + ovCount + ")" : "被 v1 占用") : "未启动",
                    dshWeb ? "运行中" : (main ? "按需" : "未启动"));
                lblV2Ports.ForeColor = conflict ? C.Orange : (main && mainPort ? C.Green : C.Dim);
            }

            if (btnDfyOpen != null) btnDfyOpen.Enabled = main && mainPort;
            if (btnDfyStart != null && !actionBusy && !conflict && !main) btnDfyStart.Enabled = true;
            if (btnDfyCheck != null) btnDfyCheck.Enabled = !actionBusy;

            if (lblPetPage != null)
            {
                SetT(lblPetPage, pet
                    ? "桌宠 19399：已就绪（桌宠 + AI 碎碎念 + 情绪事件）"
                    : "桌宠 19399：未启动");
                lblPetPage.ForeColor = pet ? C.Cyan : C.Orange;
            }
            if (btnPetStart != null) btnPetStart.Enabled = !pet;
            if (btnPetStop != null) btnPetStop.Enabled = pet;

            if (lblOliviaPage != null)
            {
                SetT(lblOliviaPage, olivia
                    ? "林离信箱 8000：已就绪（信箱 + 联动桥 8091）"
                    : "林离信箱 8000：未启动");
                lblOliviaPage.ForeColor = olivia ? C.Cyan : C.Orange;
            }
            if (btnOliviaStart != null) btnOliviaStart.Enabled = !olivia;
            if (btnOliviaStop != null) btnOliviaStop.Enabled = olivia;

            if (lblOliviaClientPage != null)
            {
                SetT(lblOliviaClientPage, oliviaClient
                    ? "客户端 8787：已就绪（A 形态本地假服务，复用联动桥 8091）"
                    : "客户端 8787：未启动");
                lblOliviaClientPage.ForeColor = oliviaClient ? C.Cyan : C.Orange;
            }
            if (btnOliviaClientStart != null) btnOliviaClientStart.Enabled = !oliviaClient;
            if (btnOliviaClientStop != null) btnOliviaClientStop.Enabled = oliviaClient;

            if (lblTavernPage != null)
            {
                SetT(lblTavernPage, tavern
                    ? "酒馆 8010：已就绪（前端 8010 + 兼容桥 11436 → 大肥鱼模型配置）"
                    : "酒馆 8010：未启动");
                lblTavernPage.ForeColor = tavern ? C.Cyan : C.Orange;
            }
            if (btnTavernStart != null) btnTavernStart.Enabled = !tavern;
            if (btnTavernStop != null) btnTavernStop.Enabled = tavern;

            if (lblNovalCardPage != null)
            {
                SetT(lblNovalCardPage, novalcard
                    ? "桥接 11436：已就绪（角色卡工具页面 http://127.0.0.1:11436/novalcard/ 可打开）"
                    : "桥接 11436：未启动（点“启动桥接 11436”，或到酒馆页启动酒馆）");
                lblNovalCardPage.ForeColor = novalcard ? C.Cyan : C.Orange;
            }
            if (btnNovalCardStart != null) btnNovalCardStart.Enabled = !novalcard && !actionBusy;
            if (btnNovalCardOpen != null) btnNovalCardOpen.Enabled = novalcard;

            if (lblBarPort != null)
            {
                SetT(lblBarPort, string.Format("8090 {0}   ·   11435 {1}   ·   11437 {2}   ·   1933 {3}",
                    bUp ? "●" : "○",
                    proxyPort ? "●" : "○",
                    mainPort ? "●" : "○",
                    ovPort ? "●" : "○"));
            }
        }

        static string ProfileName(string p)
        {
            if (p == "quality") return "质量档 32K";
            if (p == "speed") return "速度档 128K";
            if (p == "uncensored") return "无审查档 32K";
            return p;
        }

        static bool PortOpen(string host, int port, int timeoutMs)
        {
            try
            {
                using (TcpClient c = new TcpClient())
                {
                    IAsyncResult ar = c.BeginConnect(host, port, null, null);
                    if (!ar.AsyncWaitHandle.WaitOne(timeoutMs)) return false;
                    c.EndConnect(ar);
                    return true;
                }
            }
            catch { return false; }
        }

        // ---------- 本地大模型（Basalt）与 v1 一致 ----------
        void StartProfile(string profile)
        {
            if (PortOpen("127.0.0.1", 8090, 200))
            {
                AppendLog("[launcher] 已有 Basalt 服务在跑，先停止再切换");
                StopServer();
            }

            string exe = Path.Combine(BasaltRoot, @"basalt\bin\basalt.exe");
            string cfg = Path.Combine(BasaltRoot, "configs", profile + ".json");
            if (!File.Exists(exe)) { AppendLog("[launcher] 找不到 " + exe); return; }
            if (!File.Exists(cfg)) { AppendLog("[launcher] 找不到 " + cfg); return; }

            ProcessStartInfo psi = new ProcessStartInfo(exe, "serve --config \"" + cfg + "\"");
            psi.WorkingDirectory = Path.Combine(BasaltRoot, "basalt");
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.RedirectStandardOutput = true;
            psi.RedirectStandardError = true;
            psi.StandardOutputEncoding = Encoding.UTF8;
            psi.StandardErrorEncoding = Encoding.UTF8;
            string path = Environment.GetEnvironmentVariable("PATH");
            psi.EnvironmentVariables["PATH"] = CudaBin + ";" + path;

            try
            {
                server = new Process();
                server.StartInfo = psi;
                server.OutputDataReceived += delegate (object s, DataReceivedEventArgs e) { if (e.Data != null) AppendLog(e.Data); };
                server.ErrorDataReceived += delegate (object s, DataReceivedEventArgs e) { if (e.Data != null) AppendLog(e.Data); };
                server.Start();
                server.BeginOutputReadLine();
                server.BeginErrorReadLine();
                currentProfile = profile;
                AppendLog("[launcher] 启动 Basalt " + profile + " (pid " + server.Id + ")");
                lblBasaltStatus.Text = "●  启动中…";
                lblBasaltStatus.ForeColor = C.Orange;
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] Basalt 启动失败：" + ex.Message);
            }
        }

        void StopServer()
        {
            try
            {
                if (server != null && !server.HasExited) Kill(server.Id);
                if (PortOpen("127.0.0.1", 8090, 200))
                {
                    int owner = PortOwner();
                    if (owner != 0) Kill(owner);
                }
                server = null;
                currentProfile = "";
                AppendLog("[launcher] Basalt 服务已停止");
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 停止失败：" + ex.Message);
            }
            UpdateBasalt();
        }

        static int PortOwner()
        {
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo("netstat", "-ano");
                psi.UseShellExecute = false;
                psi.RedirectStandardOutput = true;
                psi.CreateNoWindow = true;
                using (Process p = Process.Start(psi))
                {
                    string outp = p.StandardOutput.ReadToEnd();
                    p.WaitForExit(3000);
                    foreach (string line in outp.Split('\n'))
                    {
                        string t = line.Trim();
                        if (t.Contains(":8090 ") && t.Contains("LISTENING"))
                        {
                            string[] parts = Regex.Split(t, "\\s+");
                            int pid;
                            if (int.TryParse(parts[parts.Length - 1], out pid)) return pid;
                        }
                    }
                }
            }
            catch { }
            return 0;
        }

        void OpenBasaltPage()
        {
            try { Process.Start(BasaltUrl + "/"); } catch { }
        }

        // ---------- v2 启停（脚本调用；输出走临时文件，避免管道被常驻子进程占住） ----------
        class ScriptResult
        {
            public int ExitCode;
            public string Output;
        }

        ScriptResult RunPsFile(string scriptPath, string extraArgs)
        {
            string tag = Guid.NewGuid().ToString("N");
            string outFile = Path.Combine(Path.GetTempPath(), "dfy-v2-" + tag + ".out");
            string ecFile = Path.Combine(Path.GetTempPath(), "dfy-v2-" + tag + ".ec");
            string sp = scriptPath.Replace("'", "''");
            string cmd = "$ProgressPreference='SilentlyContinue'; " +
                "$OutputEncoding=[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " +
                "$PSDefaultParameterValues['Out-File:Encoding']='utf8'; " +
                "$out='" + outFile + "'; $ecf='" + ecFile + "'; $ec=0; " +
                "try { & '" + sp + "'" + extraArgs + " *> $out } " +
                "catch { ($_ | Out-String) | Out-File -FilePath $out -Append -Encoding utf8; $ec=1 }; " +
                "if ($LASTEXITCODE -ne $null) { $ec=[int]$LASTEXITCODE }; " +
                "Set-Content -LiteralPath $ecf -Value $ec -Encoding ASCII; exit $ec";
            string b64 = Convert.ToBase64String(Encoding.Unicode.GetBytes(cmd));

            string psExe = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System),
                @"WindowsPowerShell\v1.0\powershell.exe");
            ProcessStartInfo psi = new ProcessStartInfo(psExe,
                "-NoProfile -ExecutionPolicy Bypass -EncodedCommand " + b64);
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.WorkingDirectory = V2Root;
            psi.RedirectStandardOutput = false;
            psi.RedirectStandardError = false;

            int exitCode = -1;
            using (Process p = Process.Start(psi))
            {
                if (!p.WaitForExit(180000))
                {
                    try { p.Kill(); } catch { }
                    exitCode = -2;
                }
                else exitCode = p.ExitCode;
            }

            ScriptResult r = new ScriptResult();
            r.ExitCode = exitCode;
            r.Output = "";
            try
            {
                if (File.Exists(outFile))
                {
                    byte[] bytes = File.ReadAllBytes(outFile);
                    string text;
                    if (bytes.Length >= 2 && bytes[0] == 0xFF && bytes[1] == 0xFE)
                        text = Encoding.Unicode.GetString(bytes, 2, bytes.Length - 2);
                    else if (bytes.Length >= 2 && bytes[0] == 0xFE && bytes[1] == 0xFF)
                        text = Encoding.BigEndianUnicode.GetString(bytes, 2, bytes.Length - 2);
                    else if (bytes.Length >= 3 && bytes[0] == 0xEF && bytes[1] == 0xBB && bytes[2] == 0xBF)
                        text = Encoding.UTF8.GetString(bytes, 3, bytes.Length - 3);
                    else text = Encoding.UTF8.GetString(bytes);
                    r.Output = text.Trim();
                }
                if (File.Exists(ecFile))
                {
                    int e2;
                    if (int.TryParse(File.ReadAllText(ecFile).Trim(), out e2)) r.ExitCode = e2;
                }
            }
            catch { }
            try { if (File.Exists(outFile)) File.Delete(outFile); } catch { }
            try { if (File.Exists(ecFile)) File.Delete(ecFile); } catch { }
            if (r.ExitCode == -2) r.Output = "脚本执行超时（180 秒）";
            return r;
        }

        void SetActionBusy(bool b)
        {
            actionBusy = b;
            if (btnDfyStart != null) btnDfyStart.Enabled = !b;
            if (btnDfyStop != null) btnDfyStop.Enabled = !b;
            if (btnDfyCheck != null) btnDfyCheck.Enabled = !b;
            if (btnAllStart != null) btnAllStart.Enabled = !b;
            if (btnAllStop != null) btnAllStop.Enabled = !b;
            Cursor = b ? Cursors.WaitCursor : Cursors.Default;
        }

        void StartDfy()
        {
            if (actionBusy) return;
            if (!File.Exists(V2StartScript))
            {
                AppendLog("[launcher] 找不到启动脚本 " + V2StartScript);
                return;
            }
            List<int> already = DfyPids();
            if (already.Count > 0)
            {
                AppendLog("[launcher] 大肥鱼 v2 已在运行，不重复启动");
                return;
            }
            bool busyPort = PortOpen("127.0.0.1", 11437, 150) || PortOpen("127.0.0.1", 11439, 150);
            if (busyPort)
            {
                AppendLog("[launcher] 端口 11437/11439 被其他实例占用（多为 v1），请先停掉 v1 再启动 v2");
                return;
            }

            if (IsLocalMode() && !PortOpen("127.0.0.1", 8090, 200))
                AppendLog("[launcher] 提醒：当前为本地模式但 Basalt 8090 没在听，可先到 Basalt 页启动质量档");

            SetActionBusy(true);
            AppendLog("[launcher] 启动大肥鱼 v2（清理 v2 残留 → start-v2.ps1，OV/代理/主程序约 30 秒）...");
            System.Threading.Thread th = new System.Threading.Thread(delegate ()
            {
                try
                {
                    ScriptResult clean = RunPsFile(V2StopScript, "");
                    if (clean.Output.Length > 0) AppendLogLines(clean.Output);
                    ScriptResult r = RunPsFile(V2StartScript, "");
                    if (r.Output.Length > 0) AppendLogLines(r.Output);
                    if (r.ExitCode != 0)
                        AppendLog("[launcher] start-v2.ps1 返回非 0（常见：v1 占用共用端口，先停 v1）");
                    else
                        AppendLog("[launcher] start-v2.ps1 执行完成");
                }
                catch (Exception ex)
                {
                    AppendLog("[launcher] 大肥鱼 v2 启动失败：" + ex.Message);
                }
                try
                {
                    BeginInvoke((MethodInvoker)delegate
                    {
                        SetActionBusy(false);
                        RefreshNow();
                    });
                }
                catch { }
            });
            th.IsBackground = true;
            th.Start();
        }

        void StopDfy()
        {
            if (actionBusy) return;
            if (!File.Exists(V2StopScript))
            {
                AppendLog("[launcher] 找不到停止脚本 " + V2StopScript);
                return;
            }
            List<int> pids = DfyPids();
            List<int> proxy = V2ProxyPids();
            List<int> ov = V2OvPids();
            if (pids.Count == 0 && proxy.Count == 0 && ov.Count == 0)
            {
                AppendLog("[launcher] 大肥鱼 v2 没有在跑");
                return;
            }

            SetActionBusy(true);
            AppendLog("[launcher] 停止大肥鱼 v2（stop-v2.ps1，只停 v2，不动 v1）...");
            System.Threading.Thread th = new System.Threading.Thread(delegate ()
            {
                try
                {
                    ScriptResult r = RunPsFile(V2StopScript, "");
                    if (r.Output.Length > 0) AppendLogLines(r.Output);
                    if (r.ExitCode != 0) AppendLog("[launcher] stop-v2.ps1 返回非 0，请看上方输出");
                    else AppendLog("[launcher] stop-v2.ps1 执行完成");
                }
                catch (Exception ex)
                {
                    AppendLog("[launcher] 大肥鱼 v2 停止失败：" + ex.Message);
                }
                try
                {
                    BeginInvoke((MethodInvoker)delegate
                    {
                        SetActionBusy(false);
                        RefreshNow();
                    });
                }
                catch { }
            });
            th.IsBackground = true;
            th.Start();
        }

        // ---------- 桌宠进程组（v2 独立副本：桌宠 + AI 碎碎念 + 情绪事件 + 陪伴编排） ----------
        void StartPet()
        {
            if (PortOpen("127.0.0.1", PetPort, 300))
            {
                AppendLog("[launcher] 桌宠桥 19399 已在运行，跳过（若占用者是 v1，请先停掉 v1 桌宠）");
                return;
            }
            if (!File.Exists(PetScript))
            {
                AppendLog("[launcher] 找不到桌宠脚本 " + PetScript);
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell\\v1.0\\powershell.exe"),
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + PetScript + "\"");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = V2Root;
                Process.Start(psi);
                AppendLog("[launcher] 启动桌宠进程组（v2 独立副本，独立于大肥鱼主程序）");
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 桌宠启动失败：" + ex.Message);
            }
        }

        void StopPet()
        {
            if (!File.Exists(PetScript))
            {
                AppendLog("[launcher] 找不到桌宠脚本 " + PetScript);
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell\\v1.0\\powershell.exe"),
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + PetScript + "\" -Stop");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = V2Root;
                Process.Start(psi);
                AppendLog("[launcher] 正在停止桌宠进程组（start-pet.ps1 -Stop，树杀 v2 桌宠/碎碎念/情绪/陪伴）");
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 桌宠停止失败：" + ex.Message);
            }
        }

        // ---------- 林离信箱进程组（v2 独立副本：信箱 8000 + 联动桥 8091） ----------
        void StartOlivia()
        {
            if (PortOpen("127.0.0.1", OliviaMailboxPort, 300)
                && PortOpen("127.0.0.1", OliviaBridgePort, 300))
            {
                AppendLog("[launcher] 林离信箱已在运行，跳过（若占用者是 v1，请先停掉 v1 林离信箱）");
                return;
            }
            if (!File.Exists(OliviaScript))
            {
                AppendLog("[launcher] 找不到林离信箱脚本 " + OliviaScript);
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell\\v1.0\\powershell.exe"),
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + OliviaScript + "\"");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = V2Root;
                Process.Start(psi);
                AppendLog("[launcher] 启动林离信箱进程组（v2 独立副本，独立于大肥鱼主程序）");
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 林离信箱启动失败：" + ex.Message);
            }
        }

        void StopOlivia()
        {
            if (!File.Exists(OliviaScript))
            {
                AppendLog("[launcher] 找不到林离信箱脚本 " + OliviaScript);
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell\\v1.0\\powershell.exe"),
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + OliviaScript + "\" -Stop");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = V2Root;
                Process.Start(psi);
                AppendLog("[launcher] 正在停止林离信箱进程组（start-olivia.ps1 -Stop，树杀 v2 信箱/桥）");
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 林离信箱停止失败：" + ex.Message);
            }
        }

        // ---------- 酒馆（SillyTavern）进程组：前端 8010 + 兼容桥 11436 ----------
        void StartTavern()
        {
            if (PortOpen("127.0.0.1", TavernPort, 300)
                && PortOpen("127.0.0.1", TavernBridgePort, 300))
            {
                AppendLog("[launcher] 酒馆已在运行，跳过");
                return;
            }
            if (!File.Exists(TavernScript))
            {
                AppendLog("[launcher] 找不到酒馆脚本 " + TavernScript);
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell\\v1.0\\powershell.exe"),
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + TavernScript + "\"");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = @"G:\SillyTavern";
                Process.Start(psi);
                AppendLog("[launcher] 启动酒馆进程组（前端 8010 + 兼容桥 11436，模型跟大肥鱼 cloud_config）");
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 酒馆启动失败：" + ex.Message);
            }
        }

        void StopTavern()
        {
            if (!File.Exists(TavernScript))
            {
                AppendLog("[launcher] 找不到酒馆脚本 " + TavernScript);
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell\\v1.0\\powershell.exe"),
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + TavernScript + "\" -Stop");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = @"G:\SillyTavern";
                Process.Start(psi);
                AppendLog("[launcher] 正在停止酒馆进程组（start-tavern.ps1 -Stop，停 8010 前端与 11436 桥）");
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 酒馆停止失败：" + ex.Message);
            }
        }

        void OpenTavernPage()
        {
            try { Process.Start(TavernUrl + "/"); } catch { }
        }

        // ---------- 角色卡提取工具（Novalcard 外置版）：只拉起兼容桥 11436 ----------
        void StartNovalCardBridge()
        {
            if (PortOpen("127.0.0.1", TavernBridgePort, 300))
            {
                AppendLog("[launcher] 兼容桥 11436 已在运行，跳过");
                return;
            }
            if (!File.Exists(NovalCardPython) || !File.Exists(NovalCardBridge))
            {
                AppendLog("[launcher] 找不到兼容桥（" + NovalCardPython + " / " + NovalCardBridge + "）");
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(NovalCardPython, "\"" + NovalCardBridge + "\"");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = V2Root;
                Process.Start(psi);
                AppendLog("[launcher] 启动兼容桥 11436（角色卡工具 / 酒馆共用；模型跟大肥鱼 cloud_config）");
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 兼容桥启动失败：" + ex.Message);
            }
        }

        void OpenNovalCardPage()
        {
            try { Process.Start(NovalCardUrl); } catch { }
        }

        // ---------- 林离客户端进程组（v2 独立副本：A 形态 mockserver 8787） ----------
        void StartOliviaClient()
        {
            if (PortOpen("127.0.0.1", OliviaClientPort, 300))
            {
                AppendLog("[launcher] 林离客户端 8787 已在运行，跳过（若占用者是 v1，请先停掉 v1 客户端服务）");
                return;
            }
            if (!File.Exists(OliviaClientScript))
            {
                AppendLog("[launcher] 找不到林离客户端脚本 " + OliviaClientScript);
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell\\v1.0\\powershell.exe"),
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + OliviaClientScript + "\"");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = V2Root;
                Process.Start(psi);
                AppendLog("[launcher] 启动林离客户端进程组（v2 独立副本 mockserver 8787）");
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 林离客户端启动失败：" + ex.Message);
            }
        }

        void StopOliviaClient()
        {
            if (!File.Exists(OliviaClientScript))
            {
                AppendLog("[launcher] 找不到林离客户端脚本 " + OliviaClientScript);
                return;
            }
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(
                    Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell\\v1.0\\powershell.exe"),
                    "-NoProfile -ExecutionPolicy Bypass -File \"" + OliviaClientScript + "\" -Stop");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = V2Root;
                Process.Start(psi);
                AppendLog("[launcher] 正在停止林离客户端进程组（start-client.ps1 -Stop，树杀 v2 mockserver）");
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 林离客户端停止失败：" + ex.Message);
            }
        }

        void RunCheck()
        {
            if (actionBusy) return;
            if (!File.Exists(V2CheckScript))
            {
                AppendLog("[launcher] 找不到自检脚本 " + V2CheckScript);
                return;
            }
            SetActionBusy(true);
            AppendLog("[launcher] 运行 check-v2.ps1 -Deep ...");
            System.Threading.Thread th = new System.Threading.Thread(delegate ()
            {
                try
                {
                    ScriptResult r = RunPsFile(V2CheckScript, " -Deep");
                    if (r.Output.Length > 0) AppendLogLines(r.Output);
                    AppendLog(string.Format("[launcher] 自检结束，退出码 {0}", r.ExitCode));
                }
                catch (Exception ex)
                {
                    AppendLog("[launcher] 自检失败：" + ex.Message);
                }
                try
                {
                    BeginInvoke((MethodInvoker)delegate
                    {
                        SetActionBusy(false);
                        RefreshNow();
                    });
                }
                catch { }
            });
            th.IsBackground = true;
            th.Start();
        }

        [System.Runtime.InteropServices.DllImport("user32.dll")]
        static extern bool SetForegroundWindow(IntPtr h);
        [System.Runtime.InteropServices.DllImport("user32.dll")]
        static extern bool ShowWindow(IntPtr h, int cmd);
        [System.Runtime.InteropServices.DllImport("user32.dll")]
        static extern IntPtr GetForegroundWindow();
        [System.Runtime.InteropServices.DllImport("user32.dll")]
        static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
        [System.Runtime.InteropServices.DllImport("kernel32.dll")]
        static extern uint GetCurrentThreadId();
        [System.Runtime.InteropServices.DllImport("user32.dll")]
        static extern bool AttachThreadInput(uint a, uint b, bool attach);
        [System.Runtime.InteropServices.DllImport("user32.dll")]
        static extern bool BringWindowToTop(IntPtr h);

        void OpenDfy()
        {
            int hit = 0;
            foreach (Process p in Process.GetProcesses())
            {
                try
                {
                    if (p.MainWindowHandle == IntPtr.Zero) continue;
                    string t = p.MainWindowTitle ?? "";
                    if (t.IndexOf("大肥鱼", StringComparison.Ordinal) < 0) continue;
                    IntPtr h = p.MainWindowHandle;
                    ShowWindow(h, 9);
                    uint fpid;
                    uint fgThread = GetWindowThreadProcessId(GetForegroundWindow(), out fpid);
                    uint me = GetCurrentThreadId();
                    AttachThreadInput(fgThread, me, true);
                    BringWindowToTop(h);
                    SetForegroundWindow(h);
                    AttachThreadInput(fgThread, me, false);
                    hit++;
                }
                catch { }
                finally { p.Dispose(); }
            }
            if (hit == 0) AppendLog("[launcher] 没找到大肥鱼窗口（它可能还在启动，或已最小化到托盘）");
            else AppendLog("[launcher] 已把大肥鱼窗口带到前台");
        }

        void OpenDataDir()
        {
            try
            {
                string dir = Path.Combine(V2Root, "data");
                if (!Directory.Exists(dir)) Directory.CreateDirectory(dir);
                Process.Start("explorer.exe", "\"" + dir + "\"");
            }
            catch (Exception ex) { AppendLog("[launcher] 打开数据目录失败：" + ex.Message); }
        }

        void StartAll()
        {
            bool local = IsLocalMode();
            AppendLog("[launcher] === 一键全部启动（" + (local ? "本地模式：先起 Basalt 质量档" : "云端模式：直接起大肥鱼 v2") + "）===");

            if (local)
            {
                if (!PortOpen("127.0.0.1", 8090, 200)) StartProfile("quality");
                else AppendLog("[launcher] Basalt 8090 已在跑，跳过");
            }
            else
            {
                AppendLog("[launcher] 云端模式：Basalt 不自动启动（需要本地模型请到左侧 Basalt 页手动开档）");
            }

            if (DfyPids().Count == 0) StartDfy();
            else AppendLog("[launcher] 大肥鱼 v2 已在运行，跳过");

            StartPet();
            StartOlivia();
            StartOliviaClient();
            StartTavern();

            RefreshNow();
        }

        void StopAll()
        {
            AppendLog("[launcher] === 全部停止 ===");
            StopTavern();
            StopDfy();
            StopPet();
            StopOliviaClient();
            StopOlivia();
            StopServer();
            RefreshNow();
        }

        static void Kill(int pid)
        {
            try
            {
                Process.Start(new ProcessStartInfo("taskkill", "/PID " + pid + " /T /F")
                { UseShellExecute = false, CreateNoWindow = true });
            }
            catch { }
        }

        // ---------- 开机自启 ----------
        static string ReadRunValue()
        {
            try
            {
                using (RegistryKey k = Registry.CurrentUser.OpenSubKey(RunKey, false))
                {
                    if (k == null) return null;
                    object v = k.GetValue(RunValue);
                    return v == null ? null : v.ToString();
                }
            }
            catch { return null; }
        }

        static bool AutoStartOn()
        {
            string v = ReadRunValue();
            return v != null && v.Length > 0;
        }

        static bool AutoStartServices()
        {
            string v = ReadRunValue();
            return v != null && v.IndexOf("--services", StringComparison.OrdinalIgnoreCase) >= 0;
        }

        void ToggleAutoStart()
        {
            try
            {
                using (RegistryKey k = Registry.CurrentUser.OpenSubKey(RunKey, true))
                {
                    if (k == null) return;
                    if (chkAuto.Checked)
                    {
                        string cmd = "\"" + Application.ExecutablePath + "\" --autostart";
                        if (chkAutoServices.Checked) cmd += " --services";
                        k.SetValue(RunValue, cmd);
                        AppendLog("[launcher] 开机自启：开" + (chkAutoServices.Checked ? "（顺带启动服务）" : "（仅托盘待命）"));
                    }
                    else
                    {
                        k.DeleteValue(RunValue, false);
                        AppendLog("[launcher] 开机自启：关");
                    }
                }
            }
            catch (Exception ex)
            {
                AppendLog("[launcher] 自启设置失败：" + ex.Message);
            }
            if (chkAutoServices != null) chkAutoServices.Enabled = chkAuto.Checked;
        }
    }
}