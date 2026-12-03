using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Timer = System.Windows.Forms.Timer;

namespace Eos.Nexus
{
    internal sealed class MissionControl : Form
    {
        private readonly LaunchOptions options;
        private readonly Preferences preferences;
        private readonly SessionArchive archive;
        private readonly InstanceChannel instance;
        private readonly List<string> workspaces = new List<string>();
        private readonly Topology topology = new Topology();
        private readonly Radar radar = new Radar();
        private readonly ComboBox session = new NexusCombo();
        private readonly TextBox search = new TextBox();
        private readonly ComboBox family = new NexusCombo();
        private readonly ListBox timeline = new ListBox();
        private readonly SkillPanel skillsFull, skillsCompact;
        private readonly List<InventoryCard> cardControls = new List<InventoryCard>();
        private readonly LedgerList disciplineLower = new LedgerList();
        private readonly LedgerList brain = new LedgerList();
        private readonly LedgerList gateBox = new LedgerList();
        private readonly LedgerList promotionBox = new LedgerList();
        private readonly Label contextLine = new Label();
        private readonly Label runtimeFooter = new Label();
        private readonly HostTabs hostTabs = new HostTabs();
        private readonly ChipRow chips = new ChipRow();
        private readonly Badge modeBadge = new Badge();
        private readonly HitPanel scroller = new HitPanel();
        private readonly HitPanel page = new HitPanel();
        private readonly HitPanel bottomGrip = new HitPanel();
        private readonly TitleBar titleBar = new TitleBar();
        private readonly Label titleLabel = new Label();
        private readonly Label subtitleLabel = new Label();
        private readonly FlowLayoutPanel controlsFlow = new FlowLayoutPanel();
        private readonly StripBar strip = new StripBar();
        private readonly GlassCard detailCard = new GlassCard();
        private readonly Panel pagesHost = new Panel();
        private readonly Grip topoGrip = new Grip(), panelGrip = new Grip(), ledgerGrip = new Grip();
        private readonly List<GlassCard> panelCards = new List<GlassCard>();
        private readonly List<GlassCard> ledgerCards = new List<GlassCard>();
        private readonly PerfCard perfCpu = new PerfCard(), perfMemory = new PerfCard(), perfRender = new PerfCard(), perfEngine = new PerfCard();
        private readonly RuntimeSampler sampler = new RuntimeSampler();
        private List<CardData> cardData = new List<CardData>();
        private int skillsTab = 1;
        private string hostSelection = "";
        private int renderCount;
        private bool finishing;
        private double renderMaxMs, heartbeatGapMaxMs, lastHeartbeatMs;
        private string activationLatency = "";
        private readonly TreeView agents = new TreeView();
        private readonly RichTextBox inspector = new RichTextBox();
        private readonly RichTextBox runtime = new RichTextBox();
        private readonly RichTextBox discipline = new RichTextBox();
        private readonly List<Control> inspectorPages = new List<Control>();
        private readonly List<Button> inspectorButtons = new List<Button>();
        private readonly Label modeLabel = new Label();
        private readonly Label footer = new Label();
        private readonly Label securityText = new Label();
        private readonly TrackBar seek = new TrackBar();
        private readonly ComboBox speed = new NexusCombo();
        private readonly Button pause = new NexusButton();
        private readonly Button replayButton = new NexusButton();
        private readonly Button play = new NexusButton();
        private readonly Button autoFitButton = new NexusButton();
        private readonly NotifyIcon tray = new NotifyIcon();
        private readonly Timer pulse = new Timer { Interval = 250 };
        private readonly Stopwatch benchmark = Stopwatch.StartNew();
        private double sampleAt, firstCpu, firstObserverCpu;
        private long firstPaintedFrames, firstAnimatedFrames;
        private List<Observation> displayed = new List<Observation>();
        private List<Observation> replayEvents = new List<Observation>();
        private List<SessionInfo> knownArchives = new List<SessionInfo>();
        private List<GraphNode> graph = new List<GraphNode>();
        private Snapshot last = Snapshot.Empty;
        private Snapshot pending;
        private ObserverConnection connection;
        private int version, pendingDisconnect;
        private bool paused, replay, playing, flow, full, exiting, demo, updating, disconnected = true;
        private bool detailsOpen, autoFit, arranging;
        private string disciplineStatus = "UNKNOWN";
        private Size virtualView = Size.Empty;
        private int detailPage = -1, topoOverride, panelOverride, ledgerOverride, topoHeight, panelHeight, ledgerHeight;
        private string selectedNode = "core", selection = "", notified = "";
        private bool followLive = true;
        private DateTime lastArchiveScan = DateTime.MinValue, playbackTime;
        private long maxWorkingSet;
        private long maxCombinedWorkingSet;
        private bool tr { get { return preferences.Language == "tr"; } }

        private const int WmNcCalcSize = 0x83, WmNcHitTest = 0x84, WmGetMinMaxInfo = 0x24;
        private FormWindowState stateBeforeFull = FormWindowState.Normal;
        private Rectangle normalBounds;
        private FormWindowState lastState = FormWindowState.Normal;
        private DateTime settleUntil = DateTime.MinValue;
        private bool sizing;
        private int relayoutDepth;
        private int settleTicks, settleStable;
        private readonly Timer settleTimer = new Timer { Interval = 120 };
        private readonly Timer saveTimer = new Timer { Interval = 700 };
        private const double DesignRatio = 594.0 / 1156.0;

        [StructLayout(LayoutKind.Sequential)]
        private struct MinMaxInfo { public Point Reserved, MaxSize, MaxPosition, MinTrack, MaxTrack; }

        internal MissionControl(LaunchOptions options, Preferences preferences, InstanceChannel instance)
        {
            this.options = options;
            this.preferences = preferences;
            this.instance = instance;
            archive = new SessionArchive(options.Home);
            demo = options.Demo;
            skillsFull = new SkillPanel(false, L);
            skillsCompact = new SkillPanel(true, L);
            AddWorkspace(options.Workspace);
            AutoScaleMode = AutoScaleMode.None;
            FormBorderStyle = FormBorderStyle.None;
            Text = "EOS NEXUS";
            BackColor = Palette.Obsidian;
            ForeColor = Palette.Text;
            Font = Palette.Body;
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath) ?? SystemIcons.Application;
            var area = Screen.PrimaryScreen.WorkingArea;
            // Default: comfortably inside the usable area (never the whole screen) so the window can be moved and resized.
            Size = options.WindowSize.IsEmpty
                ? new Size(Math.Min(UiScale.Px(1680), area.Width * 9 / 10), Math.Min(UiScale.Px(1020), area.Height * 9 / 10))
                : new Size(Math.Min(options.WindowSize.Width, area.Width), Math.Min(options.WindowSize.Height, area.Height));
            // Acceptance runs may ask for a window larger than this screen (for example 2560x1440): the page is then laid
            // out for that virtual viewport and captured whole.
            if (options.SmokeSeconds > 0 && (options.WindowSize.Width > area.Width || options.WindowSize.Height > area.Height))
                virtualView = options.WindowSize;
            MinimumSize = new Size(Math.Min(UiScale.Px(720), area.Width), Math.Min(UiScale.Px(480), area.Height));
            StartPosition = FormStartPosition.CenterScreen;
            RestoreWindow();
            bottomGrip.PassThrough = point => true;
            scroller.PassThrough = point => FrameHit(point) != 1;
            page.PassThrough = point => FrameHit(point) != 1;
            titleBar.PassThrough = point => FrameHit(point) != 1;
            Microsoft.Win32.SystemEvents.DisplaySettingsChanged += (sender, args) => { if (IsHandleCreated) BeginInvoke(new Action(KeepOnScreen)); };
            ResizeEnd += (sender, args) => RememberWindow();
            Move += (sender, args) => { TrackNormalBounds(); saveTimer.Stop(); saveTimer.Start(); };
            saveTimer.Tick += (sender, args) => { saveTimer.Stop(); if (!Settling && !sizing) RememberWindow(); };
            settleTimer.Tick += (sender, args) => SettleRestore();
            KeyPreview = true;
            Build();
            DarkTheme.Apply(this);
            Cue(search, L("filter events", "olay filtrele"));
            Cue(skillsCompact.Search, L("filter skills", "beceri filtrele"));
            Cue(skillsFull.Search, L("filter skills", "beceri filtrele"));
            ActiveControl = hostTabs;

            Shown += (sender, args) =>
            {
                instance.Attach(ReceiveHandoff);
                if ((options.Automatic || options.AtStartup) && preferences.OpenMinimized && options.SmokeSeconds == 0)
                    ToTray();
                else { StartConnection(); pulse.Start(); }
                RefreshSessions();
                RenderState();
            };
            Resize += (sender, args) =>
            {
                // Leaving the maximized state, Windows hands back the frame-inflated rectangle (a custom frame on a
                // WS_THICKFRAME window grows 14 px per cycle). Put back the rectangle the user actually had.
                var state = WindowState;
                if (state == FormWindowState.Normal && lastState == FormWindowState.Maximized && !full)
                {
                    settleUntil = DateTime.UtcNow.AddSeconds(3);
                    settleTicks = 0;
                    settleStable = 0;
                    settleTimer.Start();
                }
                lastState = state;
                TrackNormalBounds();
                saveTimer.Stop();
                saveTimer.Start();
                bottomGrip.Visible = WindowState == FormWindowState.Normal && !full;
                titleBar.SetState(WindowState == FormWindowState.Maximized, full);
                if (WindowState == FormWindowState.Minimized)
                {
                    StopConnection();
                    if (options.SmokeSeconds == 0) pulse.Stop();
                }
                else if (Visible && IsHandleCreated && !exiting) { StartConnection(); pulse.Start(); }
                UpdateRendering();
            };
            scroller.SizeChanged += (sender, args) => LayoutPage();
            FormClosing += WindowClosing;
            pulse.Tick += (sender, args) => Heartbeat();
        }

        protected override CreateParams CreateParams
        {
            get
            {
                var parameters = base.CreateParams;
                // Resizable, snappable and minimisable like a normal window, but with no stock caption.
                parameters.Style |= 0x00040000 | 0x00020000 | 0x00010000 | 0x00080000;
                parameters.ClassStyle |= 0x0008;
                return parameters;
            }
        }

        protected override void WndProc(ref Message message)
        {
            if (message.Msg == 0x231) sizing = true;
            if (message.Msg == 0x232) sizing = false;
            if (message.Msg == WmNcCalcSize && message.WParam != IntPtr.Zero) { message.Result = IntPtr.Zero; return; }
            if (message.Msg == WmNcHitTest)
            {
                message.Result = (IntPtr)FrameHit(FramePassThrough.Screen(message.LParam));
                return;
            }
            if (message.Msg == WmGetMinMaxInfo)
            {
                base.WndProc(ref message);
                var info = (MinMaxInfo)Marshal.PtrToStructure(message.LParam, typeof(MinMaxInfo));
                var screen = Screen.FromHandle(Handle);
                var region = full ? screen.Bounds : screen.WorkingArea;
                info.MaxPosition = new Point(region.Left - screen.Bounds.Left, region.Top - screen.Bounds.Top);
                info.MaxSize = new Point(region.Width, region.Height);
                info.MinTrack = new Point(MinimumSize.Width, MinimumSize.Height);
                info.MaxTrack = new Point(16384, 16384);
                Marshal.StructureToPtr(info, message.LParam, false);
                message.Result = IntPtr.Zero;
                return;
            }
            base.WndProc(ref message);
        }

        // What lies under a screen point in terms of window frame: resize edge/corner, caption (drag, double-click,
        // snap) or plain client (1). Child controls call this through PassThrough so the whole frame stays live.
        private int FrameHit(Point screenPoint)
        {
            if (!IsHandleCreated) return 1;
            var point = PointToClient(screenPoint);
            if (WindowState == FormWindowState.Normal && !full)
            {
                int edge = UiScale.Px(7), corner = UiScale.Px(18);
                int w = ClientSize.Width, h = ClientSize.Height;
                bool top = point.Y < edge, bottom = point.Y >= h - edge, left = point.X < edge, right = point.X >= w - edge;
                bool nearX = point.X < corner || point.X >= w - corner, nearY = point.Y < corner || point.Y >= h - corner;
                if ((top || bottom) && nearX) { left = point.X < corner; right = !left; }
                if ((left || right) && nearY) { top = point.Y < corner; bottom = !top; }
                if (top && left) return 13;
                if (top && right) return 14;
                if (bottom && left) return 16;
                if (bottom && right) return 17;
                if (left) return 10;
                if (right) return 11;
                if (top) return 12;
                if (bottom) return 15;
            }
            bool caption = titleBar.Visible && titleBar.Bounds.Contains(point)
                && !titleBar.OverButton(new Point(point.X - titleBar.Left, point.Y - titleBar.Top));
            return caption ? 2 : 1;
        }

        // Screenshot/perf acceptance runs must neither read nor write the owner's remembered window rectangle.
        private bool Capturing { get { return options.Screenshot != null || options.ScreenshotBottom != null || options.PerfOutput != null; } }

        // WinForms re-applies a frame-inflated size for a moment after a restore; wait it out, then set the real one.
        private void SettleRestore()
        {
            settleTicks++;
            if (WindowState != FormWindowState.Normal || full || normalBounds.IsEmpty) { settleTimer.Stop(); settleUntil = DateTime.MinValue; return; }
            if (!sizing && Bounds.Size != normalBounds.Size) { settleStable = 0; Bounds = Fit(normalBounds); }
            else settleStable++;
            if (settleStable >= 3 || settleTicks > 25) { settleTimer.Stop(); settleUntil = DateTime.MinValue; RememberWindow(); }
        }

        private bool Settling { get { return DateTime.UtcNow < settleUntil; } }

        private void TrackNormalBounds()
        {
            if (Settling && !sizing && !normalBounds.IsEmpty && Bounds.Size != normalBounds.Size) return;
            if (WindowState == FormWindowState.Normal && !full && Visible) normalBounds = Bounds;
        }

        // Last user-chosen window rectangle, kept in physical pixels with the DPI it was saved at.
        private void RememberWindow()
        {
            if (Capturing || demo || full) return;
            var rect = WindowState == FormWindowState.Normal ? Bounds : normalBounds.IsEmpty ? RestoreBounds : normalBounds;
            if (rect.Width < 200 || rect.Height < 150) return;
            if (preferences.WindowX == rect.X && preferences.WindowY == rect.Y && preferences.WindowWidth == rect.Width
                && preferences.WindowHeight == rect.Height && preferences.WindowMaximized == (WindowState == FormWindowState.Maximized)) return;
            preferences.WindowX = rect.X;
            preferences.WindowY = rect.Y;
            preferences.WindowWidth = rect.Width;
            preferences.WindowHeight = rect.Height;
            preferences.WindowScale = UiScale.Factor;
            preferences.WindowMaximized = WindowState == FormWindowState.Maximized;
            try { preferences.Save(); }
            catch (Exception error) { if (!(error is IOException || error is UnauthorizedAccessException)) throw; }
        }

        // Put a rectangle fully inside the working area of the screen it mostly overlaps, keeping the title bar reachable.
        private Rectangle Fit(Rectangle wanted)
        {
            var screen = Screen.FromRectangle(wanted);
            var area = screen.WorkingArea;
            int width = Math.Max(MinimumSize.Width, Math.Min(wanted.Width, area.Width));
            int height = Math.Max(MinimumSize.Height, Math.Min(wanted.Height, area.Height));
            int x = Math.Max(area.Left, Math.Min(wanted.X, area.Right - width));
            int y = Math.Max(area.Top, Math.Min(wanted.Y, area.Bottom - height));
            return new Rectangle(x, y, width, height);
        }

        private bool Reachable(Rectangle rect)
        {
            // At least a usable slice of the title bar must be visible on some monitor.
            var grab = new Rectangle(rect.X + UiScale.Px(60), rect.Y, Math.Max(1, rect.Width - UiScale.Px(240)), UiScale.Px(38));
            return Screen.AllScreens.Any(x => { var v = Rectangle.Intersect(x.WorkingArea, grab); return v.Width >= UiScale.Px(80) && v.Height >= UiScale.Px(20); });
        }

        private void RestoreWindow()
        {
            if (!options.WindowSize.IsEmpty || Capturing || demo || preferences.WindowWidth < 200) return;
            double ratio = preferences.WindowScale > 0 ? UiScale.Factor / preferences.WindowScale : 1;
            var saved = new Rectangle(preferences.WindowX, preferences.WindowY, (int)Math.Round(preferences.WindowWidth * ratio),
                (int)Math.Round(preferences.WindowHeight * ratio));
            if (!Reachable(saved)) return;
            // Keep the remembered position (even partly off a monitor edge); only the size is brought within the screen.
            var area = Screen.FromRectangle(saved).WorkingArea;
            var fitted = new Rectangle(saved.Location, new Size(Math.Max(MinimumSize.Width, Math.Min(saved.Width, area.Width)),
                Math.Max(MinimumSize.Height, Math.Min(saved.Height, area.Height))));
            StartPosition = FormStartPosition.Manual;
            Bounds = fitted;
            normalBounds = fitted;
            if (preferences.WindowMaximized) WindowState = FormWindowState.Maximized;
        }

        // A monitor was unplugged or the resolution changed: bring a stranded window back into view.
        private void KeepOnScreen()
        {
            if (WindowState != FormWindowState.Normal || full || !Visible) return;
            if (!Reachable(Bounds) || !Screen.AllScreens.Any(x => x.WorkingArea.IntersectsWith(Bounds)))
            {
                var area = Screen.PrimaryScreen.WorkingArea;
                var size = new Size(Math.Min(Width, area.Width), Math.Min(Height, area.Height));
                Bounds = new Rectangle(area.Left + (area.Width - size.Width) / 2, area.Top + (area.Height - size.Height) / 2, size.Width, size.Height);
            }
            else Bounds = Fit(Bounds);
            RememberWindow();
        }

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern IntPtr SendMessage(IntPtr window, int message, IntPtr wParam, string text);

        private static void Cue(TextBox box, string text)
        {
            Action apply = () => SendMessage(box.Handle, 0x1501, (IntPtr)1, text);
            if (box.IsHandleCreated) apply(); else box.HandleCreated += (sender, args) => apply();
        }

        private string L(string english, string turkish) { return tr ? turkish : english; }

        private void Build()
        {
            scroller.Dock = DockStyle.Fill;
            scroller.AutoScroll = true;
            scroller.BackColor = Palette.Obsidian;
            page.BackColor = Palette.Obsidian;
            scroller.Controls.Add(page);
            Controls.Add(scroller);
            titleBar.Dock = DockStyle.Top;
            titleBar.Height = UiScale.Px(38);
            titleBar.Pressed += kind =>
            {
                if (kind == TitleBar.Close) Close();
                else if (kind == TitleBar.Minimize) WindowState = FormWindowState.Minimized;
                else if (kind == TitleBar.Maximize) WindowState = WindowState == FormWindowState.Maximized ? FormWindowState.Normal : FormWindowState.Maximized;
                else FullScreen();
            };
            Controls.Add(titleBar);
            // A thin strip that always belongs to the window frame: page content can scroll right up to the bottom edge,
            // and without this the bottom resize border would sit under a card or the scrollbar.
            bottomGrip.Dock = DockStyle.Bottom;
            bottomGrip.Height = UiScale.Px(6);
            bottomGrip.BackColor = Palette.Obsidian;
            bottomGrip.TabStop = false;
            Controls.Add(bottomGrip);

            BuildHeader();
            page.Controls.Add(titleLabel);
            page.Controls.Add(subtitleLabel);
            page.Controls.Add(modeBadge);
            page.Controls.Add(chips);
            page.Controls.Add(hostTabs);
            page.Controls.Add(controlsFlow);

            for (int index = 0; index < 8; index++)
            {
                var card = new InventoryCard();
                card.Activated += OpenCard;
                cardControls.Add(card);
                page.Controls.Add(card);
            }

            page.Controls.Add(topology);
            topology.Selected += SelectNode;
            topoGrip.Dragged += dy => { topoOverride = Math.Max(UiScale.Px(300), topoHeight + dy); LayoutPage(); };
            page.Controls.Add(topoGrip);

            page.Controls.Add(strip);
            page.Controls.Add(detailCard);
            detailCard.Title = L("INSPECTOR · DETAIL", "İNCELEME · AYRINTI");
            detailCard.Accent = Palette.Cyan;
            pagesHost.Dock = DockStyle.None;
            detailCard.Controls.Add(BuildInspectors());

            disciplineLower.AccessibleName = "EOS Discipline Intelligence panel";
            skillsCompact.Picked += PickSkill;
            skillsFull.Picked += PickSkill;
            skillsCompact.ScopeChanged += () => RenderSkills();
            skillsFull.ScopeChanged += () => RenderSkills();
            panelCards.Add(Glass(L("DISCIPLINE INTELLIGENCE", "DİSİPLİN İSTİHBARATI"), Palette.Green, disciplineLower));
            panelCards.Add(Glass(L("SKILL INTELLIGENCE", "BECERİ İSTİHBARATI"), Palette.Violet, skillsCompact));
            panelCards.Add(BuildTimeline());
            panelCards.Add(BuildSecurity());
            foreach (var card in panelCards) page.Controls.Add(card);
            panelGrip.Dragged += dy => { panelOverride = Math.Max(UiScale.Px(200), panelHeight + dy); LayoutPage(); };
            page.Controls.Add(panelGrip);

            brain.AccessibleName = "Project Brain and Work Ledger";
            gateBox.AccessibleName = "Quality Gate and Evidence";
            promotionBox.AccessibleName = "Promotion and Recovery";
            ledgerCards.Add(Glass(L("PROJECT BRAIN / WORK LEDGER", "PROJE BEYNİ / İŞ DEFTERİ"), Palette.Cyan, brain));
            ledgerCards.Add(Glass(L("QUALITY GATE / EVIDENCE", "KALİTE KAPISI / KANIT"), Palette.Green, gateBox));
            ledgerCards.Add(Glass(L("PROMOTION / RECOVERY", "TERFİ / KURTARMA"), Palette.Violet, promotionBox));
            foreach (var card in ledgerCards) page.Controls.Add(card);
            ledgerGrip.Dragged += dy => { ledgerOverride = Math.Max(UiScale.Px(140), ledgerHeight + dy); LayoutPage(); };
            page.Controls.Add(ledgerGrip);

            foreach (var perf in new[] { perfCpu, perfMemory, perfRender, perfEngine }) page.Controls.Add(perf);
            foreach (var label in new[] { runtimeFooter, footer })
            {
                label.TextAlign = ContentAlignment.TopLeft;
                label.Font = Palette.Small;
                label.ForeColor = Palette.Muted;
                label.AutoEllipsis = false;
                label.AutoSize = false;
                page.Controls.Add(label);
            }
            runtimeFooter.AccessibleName = "Measured runtime";

            tray.Text = "EOS NEXUS";
            tray.Icon = Icon;
            tray.DoubleClick += (sender, args) => Reopen();
            var menu = new ContextMenuStrip();
            menu.Items.Add(L("Open NEXUS", "NEXUS'u aç"), null, (sender, args) => Reopen());
            menu.Items.Add(L("Pause / resume", "Duraklat / sürdür"), null, (sender, args) => TogglePause());
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add(L("Exit NEXUS", "NEXUS'tan çık"), null, (sender, args) => Exit());
            tray.ContextMenuStrip = menu;
            LayoutPage();
        }

        // Adaptive page: one scrolling column whose sections follow the width; the topology keeps the reference proportions.
        private void LayoutPage()
        {
            if (arranging || page.Controls.Count == 0) return;
            int viewW = scroller.ClientSize.Width, viewH = scroller.ClientSize.Height;
            if (!virtualView.IsEmpty) { viewW = virtualView.Width; viewH = virtualView.Height - titleBar.Height; }
            if (viewW < 200 || viewH < 100) return;
            arranging = true;
            try
            {
                int minWidth = UiScale.Px(680);
                int width = Math.Max(minWidth, viewW);
                int total = ArrangePage(width, viewH);
                if (!virtualView.IsEmpty) { page.SetBounds(0, 0, width, total); return; }
                if (total > viewH && !scroller.VerticalScroll.Visible && width == viewW)
                {
                    width = Math.Max(minWidth, viewW - SystemInformation.VerticalScrollBarWidth);
                    total = ArrangePage(width, viewH);
                }
                var offset = scroller.AutoScrollPosition;
                // Size the page first, then tell the scroller: otherwise it judges the new minimum against the old
                // (wider) page and keeps a stray horizontal scrollbar at the smallest window sizes.
                page.SetBounds(offset.X, offset.Y, width, total);
                var minimum = new Size(width <= viewW ? 0 : width, total);
                if (minimum.Width == 0 && scroller.HorizontalScroll.Visible) scroller.AutoScrollMinSize = Size.Empty;
                scroller.AutoScrollMinSize = minimum;
            }
            finally { arranging = false; }
            // A scrollbar appearing or disappearing while arranging changes the width; settle on the final one.
            if (virtualView.IsEmpty && scroller.ClientSize.Width != viewW && relayoutDepth < 3)
            {
                relayoutDepth++;
                try { LayoutPage(); } finally { relayoutDepth--; }
            }
        }

        private static void Place(Control control, int x, int y, int width, int height)
        {
            if (control.Left != x || control.Top != y || control.Width != width || control.Height != height)
                control.SetBounds(x, y, Math.Max(0, width), Math.Max(0, height));
        }

        private int ArrangePage(int width, int viewH)
        {
            int m = UiScale.Px(16), gap = UiScale.Px(10), grip = UiScale.Px(10);
            int inner = width - m * 2;
            bool wide = inner >= UiScale.Px(1500);
            bool medium = inner >= UiScale.Px(1000);
            int y = m;
            int titleW = TextRenderer.MeasureText("EOS NEXUS", Palette.Huge, Size.Empty, TextFormatFlags.NoPadding).Width + UiScale.Px(8);
            int titleH = Palette.Huge.Height;
            Place(titleLabel, m, y - UiScale.Px(2), titleW, titleH);
            Place(subtitleLabel, m + UiScale.Px(3), y + titleH, UiScale.Px(520), Palette.Small.Height + UiScale.Px(4));
            int badgeW = UiScale.Px(210), badgeH = UiScale.Px(34);
            Place(modeBadge, m + inner - badgeW, y + UiScale.Px(4), badgeW, badgeH);
            int headerBottom = y + titleH + Palette.Small.Height + UiScale.Px(6);
            int chipH = UiScale.Px(36);
            if (wide)
            {
                int cx = m + titleW + UiScale.Px(60);
                int comboW = UiScale.Px(330);
                Place(session, m + inner - badgeW - gap - comboW, y + UiScale.Px(5), comboW, UiScale.Px(34));
                Place(chips, cx, y + UiScale.Px(4), session.Left - gap - cx, chipH);
                y = headerBottom + gap;
            }
            else
            {
                y = headerBottom + gap;
                Place(chips, m, y, inner, chipH);
                y += chipH + gap;
            }
            int tabH = UiScale.Px(46);
            HostSession(wide);
            if (wide)
            {
                int tabsW = inner * 9 / 20;
                Place(hostTabs, m, y, tabsW, tabH);
                int flowW = inner - tabsW - gap;
                controlsFlow.Width = flowW;
                int flowH = Math.Max(tabH, controlsFlow.GetPreferredSize(new Size(flowW, 0)).Height);
                Place(controlsFlow, m + tabsW + gap, y, flowW, flowH);
                y += flowH + gap;
            }
            else
            {
                Place(hostTabs, m, y, inner, tabH);
                y += tabH + gap;
                controlsFlow.Width = inner;
                int flowH = controlsFlow.GetPreferredSize(new Size(inner, 0)).Height;
                Place(controlsFlow, m, y, inner, flowH);
                y += flowH + gap;
            }

            int columns = inner >= UiScale.Px(1100) ? 4 : 2;
            int cardH = InventoryCard.RequiredHeight() + UiScale.Px(6);
            int cardW = (inner - gap * (columns - 1)) / columns;
            for (int i = 0; i < cardControls.Count; i++)
                Place(cardControls[i], m + (i % columns) * (cardW + gap), y + (i / columns) * (cardH + gap), cardW, cardH);
            y += ((cardControls.Count + columns - 1) / columns) * (cardH + gap);

            bool stacked = inner < UiScale.Px(1000);
            int stripH = stacked ? UiScale.Px(96) : UiScale.Px(54);
            int detailH = detailsOpen ? UiScale.Px(wide ? 400 : 340) : 0;
            int panelRowH = autoFit ? UiScale.Px(250) : panelOverride > 0 ? panelOverride : UiScale.Px(270);
            int panelRows = wide ? 1 : 2;
            int ledgerRowH = autoFit ? UiScale.Px(180) : ledgerOverride > 0 ? ledgerOverride : UiScale.Px(210);
            int ledgerRows = inner >= UiScale.Px(1100) ? 1 : 3;
            int perfH = UiScale.Px(84);
            int perfRows = inner >= UiScale.Px(1000) ? 1 : 2;
            int footerH = Palette.Small.Height * (medium ? 4 : 7) + UiScale.Px(8);
            int below = grip + stripH + gap + (detailsOpen ? detailH + gap : 0) + panelRows * (panelRowH + gap) + grip
                + ledgerRows * (ledgerRowH + gap) + grip + perfRows * (perfH + gap) + footerH + m;
            int minTopology = UiScale.Px(autoFit ? 380 : 620);
            int natural = (int)(inner * DesignRatio);
            int topoH;
            if (autoFit) topoH = Math.Max(minTopology, viewH - y - below);
            else if (topoOverride > 0) topoH = topoOverride;
            else topoH = Math.Max(minTopology, Math.Min(natural, Math.Max(viewH - y - UiScale.Px(90), minTopology)));
            topoHeight = topoH;
            Place(topology, m, y, inner, topoH);
            y += topoH;
            Place(topoGrip, m, y, inner, grip);
            y += grip;

            Place(strip, m, y, inner, stripH);
            y += stripH + gap;
            detailCard.Visible = detailsOpen;
            if (detailsOpen)
            {
                Place(detailCard, m, y, inner, detailH);
                y += detailH + gap;
            }

            panelHeight = panelRowH;
            if (wide)
            {
                int[] shares = { 21, 28, 31, 20 };
                int x = m, usable = inner - gap * 3;
                for (int i = 0; i < 4; i++)
                {
                    int w = i == 3 ? m + inner - x : usable * shares[i] / 100;
                    Place(panelCards[i], x, y, w, panelRowH);
                    x += w + gap;
                }
                y += panelRowH + gap;
            }
            else
            {
                int half = (inner - gap) / 2;
                for (int i = 0; i < 4; i++)
                    Place(panelCards[i], m + (i % 2) * (half + gap), y + (i / 2) * (panelRowH + gap), i % 2 == 1 ? inner - half - gap : half, panelRowH);
                y += 2 * (panelRowH + gap);
            }
            Place(panelGrip, m, y - gap, inner, grip);
            y += grip - gap;

            ledgerHeight = ledgerRowH;
            if (ledgerRows == 1)
            {
                int[] shares = { 38, 34, 28 };
                int x = m, usable = inner - gap * 2;
                for (int i = 0; i < 3; i++)
                {
                    int w = i == 2 ? m + inner - x : usable * shares[i] / 100;
                    Place(ledgerCards[i], x, y, w, ledgerRowH);
                    x += w + gap;
                }
                y += ledgerRowH + gap;
            }
            else
            {
                for (int i = 0; i < 3; i++) Place(ledgerCards[i], m, y + i * (ledgerRowH + gap), inner, ledgerRowH);
                y += 3 * (ledgerRowH + gap);
            }
            Place(ledgerGrip, m, y - gap, inner, grip);
            y += grip - gap;

            var perfs = new[] { perfCpu, perfMemory, perfRender, perfEngine };
            int perfColumns = inner >= UiScale.Px(1000) ? 4 : 2;
            int perfW = (inner - gap * (perfColumns - 1)) / perfColumns;
            for (int i = 0; i < 4; i++)
                Place(perfs[i], m + (i % perfColumns) * (perfW + gap), y + (i / perfColumns) * (perfH + gap), perfW, perfH);
            y += perfRows * (perfH + gap);

            Place(runtimeFooter, m, y, inner, Palette.Small.Height * (medium ? 2 : 5) + UiScale.Px(4));
            y += runtimeFooter.Height;
            Place(footer, m, y, inner, Palette.Small.Height * 2 + UiScale.Px(4));
            y += footer.Height + m;
            return y;
        }

        private void BuildHeader()
        {
            titleLabel.Text = "EOS NEXUS";
            titleLabel.AutoSize = false;
            titleLabel.ForeColor = Palette.Text;
            titleLabel.Font = Palette.Huge;
            titleLabel.TextAlign = ContentAlignment.MiddleLeft;
            titleLabel.AccessibleName = "EOS NEXUS";
            subtitleLabel.Text = L("ENGINEERING INTELLIGENCE · MISSION CONTROL", "MÜHENDİSLİK ZEKÂSI · KONTROL MERKEZİ");
            subtitleLabel.AutoSize = false;
            subtitleLabel.ForeColor = Palette.Muted;
            subtitleLabel.Font = Palette.Small;
            modeBadge.Font = Palette.Label;
            modeBadge.AccessibleName = L("Connection mode", "Bağlantı modu");
            hostTabs.Changed += key =>
            {
                if (updating) return;
                hostSelection = key;
                RefreshSessions();
                RenderState();
            };

            controlsFlow.WrapContents = true;
            controlsFlow.Margin = new Padding(0);
            controlsFlow.Padding = new Padding(0, UiScale.Px(6), 0, 0);
            controlsFlow.BackColor = Palette.Obsidian;
            SetupCombo(session, 300, L("Project and session", "Proje ve oturum"));
            session.Margin = UiScale.Px(0, 6, 8, 0);
            session.SelectedIndexChanged += (sender, args) =>
            {
                if (updating) return;
                selection = (session.SelectedItem as Choice ?? Choice.Overview).Key;
                followLive = false;
                options.Session = null;
                EndReplay();
                selectedNode = "core";
                RenderState();
            };
            controlsFlow.Controls.Add(session);
            controlsFlow.Controls.Add(ButtonFor(L("Add project", "Proje ekle"), AddProject));
            controlsFlow.Controls.Add(ButtonFor(L("Fit", "Sığdır"), () => topology.Fit(), L("Reset topology view", "Topoloji görünümünü sıfırla")));
            controlsFlow.Controls.Add(ButtonFor("−", () => topology.Zoom(.85f), L("Zoom out", "Uzaklaştır")));
            controlsFlow.Controls.Add(ButtonFor("+", () => topology.Zoom(1.18f), L("Zoom in", "Yakınlaştır")));
            controlsFlow.Controls.Add(ButtonFor(L("Workflow", "İş akışı"), () => { flow = !flow; topology.Fit(); UpdateRendering(); }));
            SetupButton(autoFitButton, L("Auto fit", "Otomatik sığdır"), ToggleAutoFit, L("Fit the page to the window", "Sayfayı pencereye sığdır"));
            controlsFlow.Controls.Add(autoFitButton);
            controlsFlow.Controls.Add(ButtonFor(L("Fullscreen", "Tam ekran"), FullScreen));
            SetupButton(pause, L("Pause", "Duraklat"), TogglePause, null);
            controlsFlow.Controls.Add(pause);
            controlsFlow.Controls.Add(ButtonFor(L("Tray", "Tepsi"), ToTray));
            controlsFlow.Controls.Add(ButtonFor(L("Settings", "Ayarlar"), ChangePreferences));
            controlsFlow.Controls.Add(ButtonFor(L("Exit", "Çıkış"), Exit));
        }

        private void HostSession(bool inPage)
        {
            if (inPage && session.Parent != page)
            {
                controlsFlow.Controls.Remove(session);
                page.Controls.Add(session);
            }
            else if (!inPage && session.Parent != controlsFlow)
            {
                page.Controls.Remove(session);
                controlsFlow.Controls.Add(session);
                controlsFlow.Controls.SetChildIndex(session, 0);
            }
        }

        private void ToggleAutoFit()
        {
            autoFit = !autoFit;
            autoFitButton.ForeColor = autoFit ? Palette.Cyan : Palette.Text;
            autoFitButton.Invalidate();
            if (autoFit) { detailsOpen = false; UpdateStripButtons(); }
            LayoutPage();
        }

        private Control BuildInspectors()
        {
            pagesHost.BackColor = Palette.Panel;
            ConfigureText(inspector);
            ConfigureText(runtime);
            ConfigureText(discipline);
            discipline.AccessibleName = "EOS Discipline Intelligence";
            agents.BackColor = Palette.Panel;
            agents.ForeColor = Palette.Text;
            agents.BorderStyle = BorderStyle.None;
            agents.ItemHeight = Palette.Body.Height + UiScale.Px(4);
            agents.AccessibleName = L("Discovered and observed agents", "Bulunan ve gözlemlenen ajanlar");
            agents.AfterSelect += (sender, args) => { if (args.Node.Tag is string) SelectNode((string)args.Node.Tag); };
            pagesHost.Resize += (sender, args) => { foreach (var content in inspectorPages) content.Bounds = new Rectangle(Point.Empty, pagesHost.ClientSize); };
            AddInspectorPage(strip, pagesHost, L("Inspector", "İncele"), inspector);
            AddInspectorPage(strip, pagesHost, L("Skills", "Beceriler"), skillsFull);
            AddInspectorPage(strip, pagesHost, L("Agents", "Ajanlar"), agents);
            AddInspectorPage(strip, pagesHost, L("Runtime", "Çalışma"), runtime);
            AddInspectorPage(strip, pagesHost, L("Discipline", "Disiplin"), discipline);
            SelectInspector(0);
            strip.Set(L("CEO / CHIEF ARCHITECT", "CEO / BAŞ MİMAR"), L("Select a node or counter to inspect it.", "İncelemek için bir düğüm veya sayaç seçin."), Palette.Cyan);
            return pagesHost;
        }

        private void AddInspectorPage(Panel buttons, Panel pages, string title, Control content)
        {
            int index = inspectorPages.Count;
            var button = ButtonFor(title, () => ToggleDetail(index));
            content.Dock = DockStyle.None;
            inspectorPages.Add(content);
            inspectorButtons.Add(button);
            pages.Controls.Add(content);
            buttons.Controls.Add(button);
        }

        private void ToggleDetail(int index)
        {
            if (detailsOpen && detailPage == index) detailsOpen = false;
            else { detailsOpen = true; SelectInspector(index); }
            if (detailsOpen && autoFit) { autoFit = false; autoFitButton.ForeColor = Palette.Text; }
            UpdateStripButtons();
            LayoutPage();
            if (detailsOpen) scroller.ScrollControlIntoView(detailCard);
        }

        private void UpdateStripButtons()
        {
            for (int i = 0; i < inspectorButtons.Count; i++)
            {
                bool on = detailsOpen && i == detailPage;
                inspectorButtons[i].ForeColor = on ? Palette.Cyan : Palette.Text;
                inspectorButtons[i].FlatAppearance.BorderColor = on ? Palette.Cyan : Palette.Edge;
                inspectorButtons[i].Invalidate();
            }
        }

        private void SelectInspector(int index)
        {
            detailPage = index;
            for (int i = 0; i < inspectorPages.Count; i++) inspectorPages[i].Visible = i == index;
            UpdateStripButtons();
        }

        private void OpenDetail(int index)
        {
            if (!detailsOpen) { detailsOpen = true; if (autoFit) { autoFit = false; autoFitButton.ForeColor = Palette.Text; } }
            SelectInspector(index);
            LayoutPage();
        }

        private GlassCard BuildTimeline()
        {
            var layout = new TableLayoutPanel { RowCount = 3, ColumnCount = 1, BackColor = Palette.Panel, Margin = new Padding(0) };
            layout.RowStyles.Add(new RowStyle(SizeType.Absolute, UiScale.Px(36)));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            layout.RowStyles.Add(new RowStyle(SizeType.Absolute, UiScale.Px(38)));
            var filters = new FlowLayoutPanel { Dock = DockStyle.Fill, Margin = new Padding(0), WrapContents = false, BackColor = Palette.Panel };
            SetupCombo(family, 120, L("Event family", "Olay türü"));
            family.Items.Add(new Choice("", L("All events", "Tümü")));
            family.SelectedIndex = 0;
            family.SelectedIndexChanged += (sender, args) => { if (!updating) RenderTimeline(); };
            filters.Controls.Add(family);
            search.Width = UiScale.Px(120);
            search.BorderStyle = BorderStyle.FixedSingle;
            search.BackColor = Palette.Obsidian;
            search.ForeColor = Palette.Text;
            search.Margin = UiScale.Px(0, 5, 6, 0);
            search.AccessibleName = L("Search events", "Olaylarda ara");
            search.TextChanged += (sender, args) => RenderTimeline();
            filters.Controls.Add(search);
            SetupButton(replayButton, L("Replay", "Yeniden oynat"), ToggleReplay, null);
            filters.Controls.Add(replayButton);
            filters.Controls.Add(ButtonFor(L("Export", "Dışa aktar"), Export));
            layout.Controls.Add(filters, 0, 0);
            SetupList(timeline, L("Timeline", "Zaman çizelgesi"));
            timeline.SelectedIndexChanged += (sender, args) =>
            {
                var selected = timeline.SelectedItem as EventRow;
                if (!updating && selected != null) InspectEvent(selected.Event);
            };
            layout.Controls.Add(timeline, 0, 1);
            var player = new FlowLayoutPanel { Dock = DockStyle.Fill, Margin = new Padding(0), WrapContents = false, BackColor = Palette.Panel };
            SetupButton(play, L("Play", "Oynat"), PlayPause, null);
            play.Enabled = false;
            player.Controls.Add(play);
            seek.Minimum = 0;
            seek.Maximum = 1;
            seek.Width = UiScale.Px(130);
            seek.AutoSize = false;
            seek.Height = UiScale.Px(25);
            seek.TickStyle = TickStyle.None;
            seek.Enabled = false;
            seek.AccessibleName = L("Replay position", "Oynatma konumu");
            seek.ValueChanged += (sender, args) =>
            {
                if (!updating && replay && replayEvents.Count > 0)
                {
                    playbackTime = replayEvents[seek.Value - 1 < 0 ? 0 : seek.Value - 1].Timestamp;
                    RenderState();
                }
            };
            player.Controls.Add(seek);
            SetupCombo(speed, 64, L("Replay speed", "Oynatma hızı"));
            speed.Items.AddRange(new object[] { "0.5×", "1×", "2×", "4×" });
            speed.SelectedIndex = 1;
            speed.Enabled = false;
            player.Controls.Add(speed);
            layout.Controls.Add(player, 0, 2);
            return Glass(L("LIVE OPERATION STREAM", "CANLI İŞLEM AKIŞI"), Palette.Cyan, layout);
        }

        private GlassCard BuildSecurity()
        {
            securityText.Font = Palette.Body;
            return Glass(L("SECURITY RADAR", "GÜVENLİK RADARI"), Palette.Green, radar);
        }

        private static GlassCard Glass(string caption, Color accent, Control body)
        {
            var card = new GlassCard { Title = caption, Accent = accent };
            body.Dock = DockStyle.None;
            card.Controls.Add(body);
            return card;
        }

        private static void ConfigureText(RichTextBox box)
        {
            box.ReadOnly = true;
            box.BackColor = Palette.Panel;
            box.ForeColor = Palette.Text;
            box.Font = Palette.Body;
            box.DetectUrls = false;
            box.BorderStyle = BorderStyle.None;
        }

        private static void SetupList(ListBox list, string accessible)
        {
            list.Dock = DockStyle.Fill;
            list.BackColor = Palette.Panel;
            list.ForeColor = Palette.Text;
            list.BorderStyle = BorderStyle.None;
            list.IntegralHeight = false;
            list.AccessibleName = accessible;
            list.DrawMode = DrawMode.OwnerDrawFixed;
            list.ItemHeight = Palette.Mono.Height + UiScale.Px(4);
            list.DrawItem += (sender, args) =>
            {
                if (args.Index < 0 || args.Index >= list.Items.Count) return;
                var value = list.Items[args.Index];
                var row = value as EventRow;
                var color = row != null ? Palette.Status(row.Event.Verdict.Length > 0 ? row.Event.Verdict : row.Event.Status)
                    : Palette.Muted;
                using (var fill = new SolidBrush((args.State & DrawItemState.Selected) != 0
                    ? Color.FromArgb(28, 53, 70) : Palette.Panel))
                    args.Graphics.FillRectangle(fill, args.Bounds);
                var bounds = new Rectangle(args.Bounds.Left + UiScale.Px(4), args.Bounds.Top, args.Bounds.Width - UiScale.Px(6), args.Bounds.Height);
                TextRenderer.DrawText(args.Graphics, value.ToString(), Palette.Mono, bounds, color,
                    TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix);
                args.DrawFocusRectangle();
            };
        }

        private static void SetupCombo(ComboBox box, int width, string accessible)
        {
            box.FormattingEnabled = true;
            box.DropDownStyle = ComboBoxStyle.DropDownList;
            box.FlatStyle = FlatStyle.Flat;
            box.DrawMode = DrawMode.OwnerDrawFixed;
            box.Width = UiScale.Px(width);
            box.Margin = UiScale.Px(3, 3, 6, 0);
            box.ItemHeight = Palette.Body.Height + UiScale.Px(2);
            box.AccessibleName = accessible;
            box.BackColor = Palette.Panel;
            box.ForeColor = Palette.Text;
            box.Font = Palette.Body;
            box.DrawItem += (sender, args) =>
            {
                if (args.Index < 0 || args.Index >= box.Items.Count) return;
                bool selected = (args.State & DrawItemState.Selected) != 0;
                using (var fill = new SolidBrush(selected ? Color.FromArgb(26, 52, 72) : Palette.Panel))
                    args.Graphics.FillRectangle(fill, args.Bounds);
                TextRenderer.DrawText(args.Graphics, box.Items[args.Index].ToString(), Palette.Body, args.Bounds,
                    Palette.Text, TextFormatFlags.EndEllipsis | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix);
            };
        }

        private static Button ButtonFor(string caption, Action click, string accessibility = null)
        {
            var button = new NexusButton();
            SetupButton(button, caption, click, accessibility);
            return button;
        }

        private static void SetupButton(Button button, string caption, Action click, string accessibility)
        {
            button.AutoSize = true;
            button.AutoSizeMode = AutoSizeMode.GrowAndShrink;
            button.MinimumSize = UiScale.Px(36, 32);
            button.Margin = UiScale.Px(2, 1, 3, 1);
            button.Padding = UiScale.Px(7, 0, 7, 0);
            button.FlatStyle = FlatStyle.Flat;
            button.FlatAppearance.BorderColor = Palette.Edge;
            button.FlatAppearance.MouseOverBackColor = Color.FromArgb(20, 42, 59);
            button.BackColor = Palette.Panel;
            button.ForeColor = Palette.Text;
            button.Font = Palette.Body;
            button.Text = caption;
            button.AccessibleName = accessibility ?? caption;
            button.Click += (sender, args) => click();
        }

        private bool CanObserve { get { return Visible && WindowState != FormWindowState.Minimized && !demo && !exiting; } }

        private void StartConnection()
        {
            if (!CanObserve || connection != null || !IsHandleCreated) return;
            int generation = Interlocked.Increment(ref version);
            connection = new ObserverConnection(options, workspaces, preferences.LowResource, snapshot =>
            {
                if (generation != Interlocked.CompareExchange(ref version, 0, 0)) return;
                if (snapshot == null) Interlocked.Exchange(ref pendingDisconnect, 1);
                else
                {
                    Interlocked.Exchange(ref pendingDisconnect, 0);
                    Interlocked.Exchange(ref pending, snapshot);
                }
            });
            connection.Start();
        }

        private void StopConnection()
        {
            Interlocked.Increment(ref version);
            if (connection != null) { connection.Dispose(); connection = null; }
            Interlocked.Exchange(ref pending, null);
            Interlocked.Exchange(ref pendingDisconnect, 0);
        }

        private void ReceiveHandoff(Dictionary<string, object> message)
        {
            if (!IsHandleCreated || IsDisposed || exiting) return;
            try
            {
                BeginInvoke(new Action(() =>
                {
                    var request = new LaunchOptions { Workspace = Wire.String(message, "workspace"),
                        Automatic = Wire.Bool(message, "auto"), Session = Wire.String(message, "session"),
                        Host = Wire.String(message, "host") };
                    bool added = AddWorkspace(request.Workspace);
                    if (request.Session.Length > 0)
                    {
                        if (replay) EndReplay();
                        options.Session = request.Session;
                        options.Host = request.Host;
                        options.Workspace = request.Workspace;
                        selection = "";
                        followLive = true;
                    }
                    if (added && CanObserve) { StopConnection(); StartConnection(); }
                    bool open = !request.Automatic || preferences.ClaimActivation(request);
                    if (open && (!request.Automatic || !preferences.OpenMinimized)) Reopen();
                    RefreshSessions();
                    RenderState();
                }));
            }
            catch (InvalidOperationException) { }
        }

        private bool AddWorkspace(string path)
        {
            if (String.IsNullOrWhiteSpace(path)) return false;
            if (!Path.IsPathRooted(path) || path.StartsWith(@"\\", StringComparison.Ordinal)) return false;
            try { path = Path.GetFullPath(path); }
            catch (ArgumentException) { return false; }
            catch (NotSupportedException) { return false; }
            catch (PathTooLongException) { return false; }
            if (workspaces.Contains(path, StringComparer.OrdinalIgnoreCase) || !Directory.Exists(path)) return false;
            if (workspaces.Count >= 16) workspaces.RemoveAt(workspaces.Count - 1);
            workspaces.Insert(0, path);
            return true;
        }

        private void AddProject()
        {
            using (var picker = new FolderBrowserDialog { Description = L("Select an EOS workspace", "EOS çalışma alanı seçin"),
                ShowNewFolderButton = false })
            {
                if (picker.ShowDialog(this) == DialogResult.OK && AddWorkspace(picker.SelectedPath))
                {
                    demo = false;
                    StopConnection();
                    StartConnection();
                }
            }
        }

        private void Heartbeat()
        {
            double nowMs = benchmark.Elapsed.TotalMilliseconds;
            if (lastHeartbeatMs > 0) heartbeatGapMaxMs = Math.Max(heartbeatGapMaxMs, nowMs - lastHeartbeatMs);
            lastHeartbeatMs = nowMs;
            var update = Interlocked.Exchange(ref pending, null);
            bool dropped = Interlocked.Exchange(ref pendingDisconnect, 0) == 1;
            if (demo && last.Mode != "demo") update = Snapshot.Demo();
            if (update != null)
            {
                last = update;
                disconnected = false;
                archive.Store(last, preferences.RetentionDays);
                archive.Flush(preferences.RetentionDays, false);
                RefreshSessions();
                RenderState();
                NotifySecurity();
            }
            else if (dropped && !demo) { disconnected = true; RenderState(); }
            else if (playing) AdvancePlayback();
            else if (!disconnected && topology.Visible && last.Mode == "live"
                && DateTime.UtcNow - last.Received > TimeSpan.FromSeconds(9))
            {
                disconnected = true;
                RenderState();
            }

            if (sampler.Due(preferences.LowResource))
            {
                sampler.Sample(topology.PaintedFrames, connection == null ? new KeyValuePair<double, long>() : connection.Metrics());
                UpdateRuntimeFooter();
            }
            if (options.SmokeSeconds <= 0) return;
            using (var process = Process.GetCurrentProcess())
            {
                long workingSet = ProcessMemory.WorkingSet(process);
                maxWorkingSet = Math.Max(maxWorkingSet, workingSet);
                var observer = connection == null ? new KeyValuePair<double, long>() : connection.Metrics();
                maxCombinedWorkingSet = Math.Max(maxCombinedWorkingSet, workingSet + observer.Value);
                if (sampleAt == 0 && benchmark.Elapsed.TotalSeconds >= Math.Min(3, options.SmokeSeconds / 3.0))
                {
                    sampleAt = benchmark.Elapsed.TotalSeconds;
                    firstCpu = process.TotalProcessorTime.TotalSeconds;
                    firstObserverCpu = observer.Key;
                    firstPaintedFrames = topology.PaintedFrames;
                    firstAnimatedFrames = topology.AnimatedFrames;
                }
            }
            if (benchmark.Elapsed.TotalSeconds >= options.SmokeSeconds) FinishSmoke();
        }

        private void RefreshSessions()
        {
            if (DateTime.UtcNow - lastArchiveScan >= TimeSpan.FromSeconds(15))
            {
                lastArchiveScan = DateTime.UtcNow;
                knownArchives = demo ? new List<SessionInfo>() : archive.Sessions(preferences.RetentionDays).ToList();
            }
            var liveKeys = new HashSet<string>(last.Sessions.Select(x => x.Key));
            var choices = new List<Choice> { new Choice("", L("All projects · overview", "Tüm projeler · genel görünüm")) };
            var allSessions = last.Sessions.Concat(knownArchives.Where(x => !liveKeys.Contains(x.Key))).ToList();
            var hostNames = allSessions.Select(x => x.Host).Where(x => x.Length > 0).Distinct(StringComparer.Ordinal)
                .OrderBy(x => x, StringComparer.Ordinal).ToList();
                        choices.AddRange(allSessions.Where(x => hostSelection.Length == 0 || HostTabs.Group(x.Host) == hostSelection)
                .OrderByDescending(x => x.LastSeen).Select(x =>
                {
                    string project;
                    if (!last.Projects.TryGetValue(x.Project, out project) || project.Length == 0) project = x.Project;
                    string host = x.Host.Length == 0 ? L("unknown", "bilinmiyor") : x.Host;
                    string shortSession = x.Id.Length > 14 ? x.Id.Substring(0, 14) + "…" : x.Id;
                    return new Choice(x.Key, project + " · " + host + " · " + shortSession, x);
                }));
            if (followLive && options.Session != null)
            {
                string projected = options.ProjectedSession();
                var initial = choices.FirstOrDefault(x => x.Info != null && liveKeys.Contains(x.Key) && x.Info.Id == projected
                    && (options.Host == null || options.Host.Equals(x.Info.Host, StringComparison.OrdinalIgnoreCase)));
                if (initial != null) { selection = initial.Key; options.Session = null; }
            }
            if (followLive && options.Session == null)
            {
                var current = last.Sessions.FirstOrDefault(x => x.Key == selection);
                if (current == null || current.Mode != "live")
                {
                    var active = last.Sessions.Where(x => x.Mode == "live").OrderByDescending(x => x.LastSeen).FirstOrDefault();
                    if (active != null) selection = active.Key;
                }
            }
            if (demo && followLive && selection.Length == 0)
            {
                var sample = last.Sessions.FirstOrDefault(x => x.Mode == "demo");
                if (sample != null) selection = sample.Key;
            }
            if (!choices.Any(x => x.Key == selection)) selection = "";
            updating = true;
            session.BeginUpdate();
            session.Items.Clear();
            session.Items.AddRange(choices.Cast<object>().ToArray());
            session.SelectedIndex = Math.Max(0, choices.FindIndex(x => x.Key == selection));
            session.EndUpdate();
            hostTabs.Selected = hostSelection;
            var shown = allSessions.FirstOrDefault(x => x.Key == selection) ?? choices.Select(x => x.Info).FirstOrDefault(x => x != null);
            hostTabs.Current = shown == null ? "" : HostTabs.Group(shown.Host);
            hostTabs.SetCounts(allSessions.GroupBy(x => HostTabs.Group(x.Host)).ToDictionary(g => g.Key, g => g.Count()));
            updating = false;
        }

        private SessionInfo SelectedSession { get { return (session.SelectedItem as Choice ?? Choice.Overview).Info; } }

        private string CurrentMode()
        {
            if (replay) return "REPLAY";
            if (demo) return "DEMO";
            if (!CanObserve || connection == null) return "DISCONNECTED";
            if (disconnected || last == Snapshot.Empty) return "DISCONNECTED";
            if (DateTime.UtcNow - last.Received > TimeSpan.FromSeconds(9)) return "DISCONNECTED";
            var info = SelectedSession;
            var state = info == null ? null : last.Sessions.FirstOrDefault(x => x.Key == info.Key);
            string mode = info == null ? last.Mode : state == null ? "stale" : state.Mode;
            return mode == "live" ? "LIVE" : mode == "stale" ? "STALE" : "DISCONNECTED";
        }

        private void RenderState()
        {
            long began = Stopwatch.GetTimestamp();
            RenderStateCore();
            double milliseconds = (Stopwatch.GetTimestamp() - began) * 1000.0 / Stopwatch.Frequency;
            renderCount++;
            renderMaxMs = Math.Max(renderMaxMs, milliseconds);
            if (renderCount > 1) renderSteadyMaxMs = Math.Max(renderSteadyMaxMs, milliseconds); // the first call pays JIT
        }

        // Where the time of a full state render goes: worst single call per section, reported in the perf output.
        private double renderSteadyMaxMs;
        private readonly Dictionary<string, double> sectionMaxMs = new Dictionary<string, double>();

        private void Timed(string name, Action work)
        {
            long began = Stopwatch.GetTimestamp();
            work();
            double ms = (Stopwatch.GetTimestamp() - began) * 1000.0 / Stopwatch.Frequency;
            double previous;
            if (!sectionMaxMs.TryGetValue(name, out previous) || ms > previous) sectionMaxMs[name] = ms;
        }

        private void RenderStateCore()
        {
            string mode = CurrentMode();
            modeLabel.Text = "●  " + ModeName(mode) + (paused ? L("  ·  PAUSED", "  ·  DURAKLATILDI") : "");
            modeBadge.Text = modeLabel.Text;
            modeLabel.ForeColor = mode == "LIVE" ? Palette.Cyan : mode == "DEMO" || mode == "REPLAY"
                ? Palette.Violet : mode == "STALE" ? Palette.Amber : Palette.Muted;
            modeBadge.ForeColor = modeLabel.ForeColor;
            var info = SelectedSession;
            if (replay) displayed = replayEvents.Take(seek.Value).ToList();
            else if (info == null)
            {
                var active = new HashSet<string>(last.Sessions.Where(x => x.Mode == "live").Select(x => x.Key));
                displayed = last.Events.Where(x => active.Contains(x.Project + "\0" + x.Host + "\0" + x.Session)).ToList();
            }
            else displayed = last.Events.Where(info.Contains).ToList();
            Timed("discipline", () => RenderDiscipline(mode));
            Timed("graph", () => graph = BuildGraph(displayed, mode));
            Timed("skills", RenderSkills);
            Timed("agents", PopulateAgents);
            Timed("runtime", RenderRuntime);
            Timed("timeline", RenderTimeline);
            Timed("selection", () => RenderSelection(false));
            var security = displayed.Where(x => x.IsSecurity).ToList();
            Func<Observation, string> outcome = x => x.Verdict.Length > 0 ? x.Verdict : x.Status == "DENIED" ? "DENY" : x.Status;
            int allow = security.Count(x => outcome(x) == "ALLOW" || outcome(x) == "NO_OBJECTION");
            int ask = security.Count(x => outcome(x) == "ASK");
            int deny = security.Count(x => outcome(x) == "DENY");
            radar.Update(security, allow, ask, deny, security.Count == 0 ? L("No security evidence in view", "Görünümde güvenlik kanıtı yok") : "");
            securityText.Text = security.Count == 0 ? L("No security evidence in view", "Görünümde güvenlik kanıtı yok")
                : L("Observed decisions", "Gözlemlenen kararlar") + "  " + security.Count + "\nALLOW " + allow + "  ASK " + ask
                    + "  DENY " + deny + (security.Count - allow - ask - deny > 0
                        ? "\n" + L("Other", "Diğer") + " " + (security.Count - allow - ask - deny) : "");
            cardData = Inventory.Build(last, info, mode, L);
            for (int n = 0; n < cardControls.Count && n < cardData.Count; n++) cardControls[n].Show(cardData[n]);
            SetText(brain, LedgerView.Brain(last, info, L));
            SetText(gateBox, LedgerView.Gates(last, info, cardData, L));
            SetText(promotionBox, LedgerView.Promotion(last, info, L));
            contextLine.Text = ContextText(mode, info);
            Color[] chipTones;
            var chipData = ChipData(mode, info, out chipTones);
            chips.Show(chipData, chipTones);
            activationLatency = ActivationLatency();
            string endpoint = info == null ? L("Select a session to inspect events", "Olayları incelemek için oturum seçin")
                : L("Read-only local observation", "Salt okunur yerel gözlem");
            footer.Text = (demo ? L("DESIGN SIMULATION · ALL NUMBERS AND STATES ARE EXAMPLES · NOT CONNECTED TO LIVE EOS", "TASARIM SİMÜLASYONU · TÜM SAYILAR ÖRNEKTİR · CANLI EOS'A BAĞLI DEĞİL") + "  ·  " : "") + endpoint + "  ·  " + last.Sessions.Count.ToString(CultureInfo.InvariantCulture)
                + L(" sessions", " oturum") + (last.Issues.Count > 0
                    ? "  ·  " + L("Source issues", "Kaynak sorunları") + " " + String.Join(", ", last.Issues
                        .Select(x => x + " " + DisplayValue(Wire.Get(last.IssueCounts, x)))) : "");
            UpdateRendering();
            UpdateRuntimeFooter();
        }

        private string[][] ChipData(string mode, SessionInfo info, out Color[] tones)
        {
            string label = "";
            if (info != null && !last.Projects.TryGetValue(info.Project, out label)) label = "";
            string project = info == null ? L("All projects", "Tüm projeler") : label.Length > 0 ? label : Inventory.Short(info.Project);
            string sessionText = info == null ? L("overview", "genel görünüm") : Inventory.Short(info.Id);
            string engine = Wire.String(last.Engine, "version").Length == 0 ? Inventory.Unknown : Wire.String(last.Engine, "version");
            tones = new[] { Palette.Cyan, Palette.Violet, modeLabel.ForeColor, Palette.Text };
            return new[]
            {
                new[] { "PROJECT", project }, new[] { "ENGINE", engine },
                new[] { "MODE", ModeName(mode) }, new[] { "SESSION", sessionText },
            };
        }

        private string ContextText(string mode, SessionInfo info)
        {
            string label = "";
            if (info != null && !last.Projects.TryGetValue(info.Project, out label)) label = "";
            string project = info == null ? L("All projects", "Tüm projeler") : label.Length > 0 ? label : Inventory.Short(info.Project);
            string host = info == null ? L("all hosts", "tüm hostlar") : info.Host.Length == 0 ? Inventory.Unknown : info.Host;
            string sessionText = info == null ? L("overview", "genel görünüm") : Inventory.Short(info.Id);
            string engine = Wire.String(last.Engine, "version").Length == 0 ? Inventory.Unknown
                : Wire.String(last.Engine, "version") + " (" + Wire.String(last.Engine, "layout") + ")";
            string model = Unknown(LastField("model")), provider = Unknown(LastField("provider"));
            var scope = Inventory.Scope(last, info);
            if (scope.Single && scope.Available)
            {
                string fromStats = Wire.String(scope.Sessions[0].Stats, "model");
                if (fromStats.Length > 0) model = fromStats;
                string providerStats = Wire.String(scope.Sessions[0].Stats, "provider");
                if (providerStats.Length > 0) provider = providerStats;
            }
            return "PROJECT " + project + "  ·  HOST " + host + "  ·  SESSION " + sessionText + "  ·  ENGINE " + engine
                + "  ·  MODE " + ModeName(mode) + "  ·  MODEL " + model + " / " + provider
                + (replay ? "  ·  " + L("REPLAY: inventory cards show the live snapshot", "TEKRAR: envanter kartları canlı görüntüyü gösterir") : "");
        }

        private string ActivationLatency()
        {
            var item = displayed.LastOrDefault(x => (x.Family == "discipline" || x.Kind == "context.resolved" || x.Kind == "query.routed")
                && Wire.Get(x.Fields, "duration_seconds") != null);
            if (item == null) return L("UNKNOWN (no host-reported activation duration)", "UNKNOWN (host etkinleştirme süresi bildirmedi)");
            return DisplayValue(Wire.Get(item.Fields, "duration_seconds")) + " s " + L("(host-reported, latest activation)", "(host bildirimi, son etkinleştirme)");
        }

        private void UpdateRuntimeFooter()
        {
            bool animating = topology.Visible && !paused && preferences.Animations && !preferences.ReducedMotion
                && graph.Any(x => x.Active) && CurrentMode() != "DISCONNECTED";
            runtimeFooter.Text = sampler.Text(animating, activationLatency.Length == 0 ? Inventory.Unknown : activationLatency, L);
            var inv = CultureInfo.InvariantCulture;
            double ceiling = animating ? 3.0 : 0.5;
            perfCpu.Set(L("CPU · NEXUS PROCESS", "CPU · NEXUS SÜRECİ"), sampler.CpuOfMachine < 0 ? "—" : sampler.CpuOfMachine.ToString("0.0", inv) + "%",
                (sampler.ObserverCpu >= 0 ? L("observer ", "gözlemci ") + sampler.ObserverCpu.ToString("0.0", inv) + "%" : L("of machine", "makine")),
                sampler.CpuOfMachine < 0 ? Palette.Muted : sampler.CpuOfMachine <= ceiling ? Palette.Cyan : Palette.Amber);
            double megabytes = sampler.WorkingSet / 1048576.0;
            perfMemory.Set(L("MEMORY · NEXUS PROCESS", "BELLEK · NEXUS SÜRECİ"), sampler.WorkingSet < 0 ? "—" : megabytes.ToString("0", inv) + " MB",
                sampler.ObserverWorkingSet < 0 ? L("working set", "çalışma kümesi") : L("+ observer ", "+ gözlemci ") + (sampler.ObserverWorkingSet / 1048576.0).ToString("0", inv) + " MB",
                sampler.WorkingSet < 0 ? Palette.Muted : megabytes < 200 ? Palette.Green : Palette.Amber);
            perfRender.Set(L("RENDER", "ÇİZİM"), sampler.Fps < 0 ? "—" : sampler.Fps.ToString("0", inv) + " FPS",
                animating ? L("animating", "animasyonlu") : L("static scene", "durağan sahne"), sampler.Fps < 0 ? Palette.Muted : Palette.Cyan);
            string latency = activationLatency.Length == 0 || activationLatency.StartsWith(Inventory.Unknown, StringComparison.Ordinal) ? "—"
                : activationLatency.Split(' ')[0] + " s";
            perfEngine.Set(L("ENGINE", "MOTOR"), latency, L("activation (host-reported)", "etkinleştirme (host bildirimi)"), latency == "—" ? Palette.Muted : Palette.Cyan);
        }

        private string ModeName(string mode)
        {
            if (!tr) return mode;
            switch (mode)
            {
                case "LIVE": return "CANLI";
                case "STALE": return "GÜNCEL DEĞİL";
                case "REPLAY": return "TEKRAR";
                case "DEMO": return "DEMO · SİMÜLASYON";
                default: return "BAĞLANTI YOK";
            }
        }

        private void UpdateRendering()
        {
            if (!Visible || WindowState == FormWindowState.Minimized) { topology.SuspendMotion(); return; }
            string mode = CurrentMode();
            bool animate = !paused && preferences.Animations && !preferences.ReducedMotion
                && (mode == "LIVE" || mode == "DEMO" || (mode == "REPLAY" && playing));
            topology.Render(graph, animate, preferences.LowResource, flow,
                L("Drag to pan  ·  Ctrl + wheel to zoom  ·  F11 fullscreen", "Sürükle: kaydır  ·  Ctrl + tekerlek: yakınlaştır  ·  F11: tam ekran"));
        }

        private Dictionary<string, string> AgentStates()
        {
            var states = new Dictionary<string, string>(StringComparer.Ordinal);
            if (replay) return states;
            var scope = Inventory.Scope(last, SelectedSession);
            foreach (var session in scope.Sessions.OrderBy(x => x.LastSeen))
                foreach (var row in Wire.Array(session.Stats, "agents").Select(Wire.Map))
                {
                    string id = Wire.String(row, "id"), state = Wire.String(row, "state");
                    if (id.Length > 0 && state.Length > 0) states[id] = state;
                }
            return states;
        }

        private List<GraphNode> BuildGraph(List<Observation> items, string mode)
        {
            var result = new List<GraphNode>();
            var lifecycle = AgentStates();
            var agentIds = last.Items("AGENT_REGISTRY").Concat(items.Select(x => x.Agent)).Concat(lifecycle.Keys)
                .Where(x => x.Length > 0).Distinct(StringComparer.Ordinal).OrderBy(x => x).ToList();
            var core = items.Where(x => x.Agent == "chief-architect" || x.Kind == "context.resolved" || x.Kind == "query.routed").ToList();
            var coreNode = Node("core", "CEO", Palette.Cyan, core,
                agentIds.Contains("chief-architect") ? "DISCOVERED" : "UNKNOWN", mode);
            result.Add(coreNode);
            result.Add(Node("router", L("EOS ROUTER", "EOS YÖNLENDİRİCİ"), Palette.Cyan,
                items.Where(x => Matches(x, "router", "route", "query", "activation")).ToList(), "UNKNOWN", mode));
            var disciplineNode = Node("discipline", L("DISCIPLINE INTELLIGENCE", "DİSİPLİN İSTİHBARATI"), Palette.Violet,
                items.Where(x => x.Family == "discipline").ToList(), disciplineStatus, mode);
            if (disciplineStatus != "UNKNOWN") disciplineNode.Status = disciplineStatus;
            result.Add(disciplineNode);
            result.Add(Node("skill", L("SKILL INTELLIGENCE", "BECERİ İSTİHBARATI"), Palette.Violet,
                items.Where(x => x.Skill.Length > 0).ToList(),
                last.Items("SKILL_INDEX").Any() ? "DISCOVERED" : "UNKNOWN", mode));
            result.Add(Node("tools", L("MCP / TOOLS", "MCP / ARAÇLAR"), Palette.Violet,
                items.Where(x => x.Tool.Length > 0 || Matches(x, "mcp", "query")).ToList(), "UNKNOWN", mode));
            result.Add(Node("model", L("MODEL / PROVIDER", "MODEL / SAĞLAYICI"), Palette.Violet,
                items.Where(x => x.Read("model").Length > 0 || x.Read("provider").Length > 0).ToList(), "UNKNOWN", mode));
            result.Add(Node("security", L("GUARDIAN / EDR", "GUARDIAN / EDR"), Palette.Green,
                items.Where(x => x.IsSecurity).ToList(), "UNKNOWN", mode));
            result.Add(Node("gate", L("QUALITY GATE / EVIDENCE", "KALİTE KAPISI / KANIT"), Palette.Green,
                items.Where(x => Matches(x, "gate", "quality_gate", "evidence")).ToList(), "UNKNOWN", mode));
            result.Add(Node("projects", L("PROJECT CONTEXT", "PROJE BAĞLAMI"), Palette.Violet,
                items.Where(x => Matches(x, "context", "project", "activation")).ToList(),
                last.Projects.Count > 0 ? "DISCOVERED" : "UNKNOWN", mode));
            var graphEvidence = items.Where(x => Matches(x, "graph", "graphify")).ToList();
            string graphProject = SelectedSession == null && last.Projects.Count == 1
                ? last.Projects.Keys.First() : SelectedSession == null ? "" : SelectedSession.Project;
            Observation graphBuild;
            if (!replay && last.Graphify.TryGetValue(graphProject, out graphBuild)) graphEvidence.Add(graphBuild);
            result.Add(Node("graphify", "GRAPHIFY", Palette.Violet, graphEvidence.OrderBy(x => x.Timestamp).ToList(), "UNKNOWN", mode));
            var orchestrators = last.Items("ORCHESTRATORS").ToList();
            var adapters = new HashSet<string>(last.AdapterOnly("ORCHESTRATORS"), StringComparer.Ordinal);
            string orchestratorState = orchestrators.Count == 0 ? "UNKNOWN"
                : orchestrators.All(adapters.Contains) ? "ADAPTER_ONLY" : "DISCOVERED";
            result.Add(Node("orchestrators", L("ORCHESTRATORS", "ORKESTRATÖRLER"), Palette.Violet,
                items.Where(x => Matches(x, "orchestrator", "orchestration", "delegation")).ToList(),
                orchestratorState, mode));
            result.Add(Node("recovery", L("RECOVERY / PROMOTION", "KURTARMA / TERFİ"), Palette.Violet,
                items.Where(x => Matches(x, "recovery", "promotion", "rollback", "ledger")).ToList(), "UNKNOWN", mode));

            Func<string, bool> running = id =>
            {
                string st;
                return (lifecycle.TryGetValue(id, out st) && (st == "STARTED" || st == "RUNNING")) || items.Any(e => e.Agent == id && e.Status == "ACTIVE");
            };
            var canonical = new[] { "architect", "explorer", "implementer", "test-engineer", "logic-reviewer", "security-auditor", "verifier", "performance-engineer" };
            var ordered = agentIds.Where(x => x != "chief-architect").ToList();
            var chosen = canonical.Where(ordered.Contains).ToList();
            var others = ordered.Except(chosen).OrderByDescending(running).ThenByDescending(x => items.Any(e => e.Agent == x)).ToList();
            foreach (string extra in others.Where(running).ToList())
            {
                if (chosen.Count < 8) chosen.Add(extra);
                else
                {
                    int idle = chosen.FindLastIndex(a => !running(a));
                    if (idle >= 0) chosen[idle] = extra;
                }
            }
            foreach (string extra in others) if (chosen.Count < 8 && !chosen.Contains(extra)) chosen.Add(extra);
            foreach (string agent in chosen)
            {
                var evidence = items.Where(x => x.Agent == agent).ToList();
                var node = Node("agent:" + agent, agent.Replace('-', ' ').ToUpperInvariant(), Palette.Cyan, evidence,
                    last.Items("AGENT_REGISTRY").Contains(agent) ? "DISCOVERED" : "UNKNOWN", mode);
                string parent = evidence.Select(x => x.Parent).LastOrDefault(x => x.Length > 0 && x != agent);
                if (parent != null && parent != "chief-architect") node.Parent = "agent:" + parent;
                string state;
                if (lifecycle.TryGetValue(agent, out state))
                {
                    node.Status = state;
                    node.Active = (mode == "LIVE" || mode == "DEMO") && (state == "STARTED" || state == "RUNNING");
                }
                result.Add(node);
            }
            var hidden = ordered.Where(x => !chosen.Contains(x)).ToList();
            if (hidden.Count > 0)
            {
                int hiddenRunning = hidden.Count(running);
                var more = new GraphNode { Key = "more", Accent = Palette.Cyan, Evidence = new List<Observation>(),
                    Name = "+" + hidden.Count + " " + L("MORE AGENTS", "AJAN DAHA"),
                    Status = hiddenRunning > 0 ? hiddenRunning + " RUNNING" : "OPEN AGENTS TAB", Active = hiddenRunning > 0 && (mode == "LIVE" || mode == "DEMO") };
                result.Add(more);
            }
            if (result.Any(x => x.Active && x.Key.StartsWith("agent:", StringComparison.Ordinal)))
            {
                coreNode.Active = true;
                coreNode.Status = "COORDINATING";
            }
            else if (coreNode.Status == "OBSERVED") coreNode.Status = "CONTEXT_RESOLVED";
            foreach (var node in result)
                if (node.Parent != null && !result.Any(x => x.Key == node.Parent)) node.Parent = null;
            return result;
        }

        private static bool Matches(Observation item, params string[] families)
        {
            return families.Any(x => item.Family.Equals(x, StringComparison.OrdinalIgnoreCase)
                || item.Kind.Equals(x, StringComparison.OrdinalIgnoreCase)
                || item.Kind.StartsWith(x + ".", StringComparison.OrdinalIgnoreCase));
        }

        private static GraphNode Node(string key, string title, Color accent, List<Observation> items,
            string initial, string mode)
        {
            string status = initial;
            bool active = false;
            if (items.Count > 0)
            {
                var latest = items.LastOrDefault(x => x.Status != "UNKNOWN") ?? items.Last();
                status = latest.Verdict.Length != 0 && latest.Verdict != "UNKNOWN" ? latest.Verdict : latest.Status;
                if (status.Length == 0) status = initial;
                active = (mode == "LIVE" || mode == "DEMO" || mode == "REPLAY")
                    && items.GroupBy(x => x.Correlation.Length > 0 ? x.Correlation : x.Subject)
                        .Any(x => x.Last().Status == "ACTIVE" || x.Last().Status == "IN_USE");
                if (!active && (status == "ACTIVE" || status == "IN_USE")) status = "STALE";
            }
            return new GraphNode { Key = key, Name = title, Accent = accent, Status = status, Active = active, Evidence = items };
        }

        private void RenderSkills()
        {
            skillsCompact.Update(SkillModel.Build(last, SelectedSession, skillsCompact.ScopeKey));
            skillsFull.Update(SkillModel.Build(last, SelectedSession, skillsFull.ScopeKey));
        }

        private void PickSkill(SkillItem item, bool fromCompact)
        {
            skillsFull.ShowDetail(item);
            if (fromCompact) OpenDetail(skillsTab);
        }

        private void OpenCard(string key)
        {
            var card = cardData.FirstOrDefault(x => x.Key == key);
            if (card == null) return;
            SetText(inspector, card.Detail);
            OpenDetail(key == "skills" ? skillsTab : key == "agents" ? 2 : 0);
        }

        private void RenderDiscipline(string mode)
        {
            var installed = Wire.Map(Wire.Get(last.Registries, "DISCIPLINE"));
            var scope = Inventory.Scope(last, SelectedSession);
            var evidence = SelectedSession == null || mode == "DISCONNECTED" ? null
                : displayed.LastOrDefault(x => x.Family == "discipline");
            Dictionary<string, object> reported = null;
            if (evidence == null && scope.Single && scope.Available && mode != "DISCONNECTED")
                reported = Wire.Get(scope.Sessions[0].Stats, "discipline") as Dictionary<string, object>;
            string hostState = evidence != null ? evidence.Status : reported != null ? Wire.String(reported, "state") : "";
            string hostHash = evidence != null ? evidence.Read("content_sha256") : reported != null ? Wire.String(reported, "content_sha256") : "";
            string hostVersion = evidence != null ? evidence.Read("version") : reported != null ? Wire.String(reported, "version") : "";
            string installedHash = Wire.String(installed, "content_sha256");
            string availability = Wire.String(installed, "state");
            string status;
            if (hostState == "INJECTED" && hostHash.Length > 0 && hostHash == installedHash) status = "VERIFIED";
            else if (hostState.Length > 0) status = hostState;
            else status = mode == "DISCONNECTED" || availability.Length == 0 ? "UNKNOWN" : availability.ToUpperInvariant();
            disciplineStatus = status;
            var sb = new StringBuilder().AppendLine("EOS DISCIPLINE INTELLIGENCE").AppendLine()
                .AppendLine("EOS Unified Engineering Discipline").AppendLine(status).AppendLine();
            sb.AppendLine(L("Installed", "Kurulu") + "  " + (availability == "available"
                ? Wire.String(installed, "version") : Inventory.Unknown));
            if (installedHash.Length > 0) sb.AppendLine("SHA-256").AppendLine(installedHash);
            if (hostState.Length > 0)
            {
                sb.AppendLine().AppendLine(L("Host receipt", "Host makbuzu") + "  " + hostState);
                if (hostVersion.Length > 0) sb.AppendLine(hostVersion);
                if (evidence != null)
                {
                    sb.AppendLine("Host  " + evidence.Host);
                    sb.AppendLine("Model  " + Unknown(evidence.Read("model")));
                    sb.AppendLine("Context  " + evidence.Read("mechanism"));
                    sb.AppendLine("Evidence  " + evidence.Read("evidence"));
                }
                if (hostHash.Length > 0)
                    sb.AppendLine(L("Receipt SHA-256", "Makbuz SHA-256")).AppendLine(hostHash)
                        .AppendLine(L("Matches installed digest", "Kurulu özetle eşleşir") + "  " + (hostHash == installedHash ? "YES" : "NO"));
            }
            else sb.AppendLine().AppendLine(L("No host receipt in this scope. A selection or install alone is not injection.",
                "Bu kapsamda host makbuzu yok. Seçim veya kurulum tek başına enjeksiyon değildir."));
            foreach (var entry in Wire.Array(installed, "components"))
            {
                var component = Wire.Map(entry);
                sb.AppendLine().AppendLine(Wire.String(component, "name"))
                    .AppendLine(Wire.String(component, "source"))
                    .AppendLine(Wire.String(component, "version"))
                    .AppendLine(Wire.String(component, "content_sha256"));
                if (hostHash.Length > 0 && hostHash == installedHash)
                    sb.AppendLine(L("Host receipt", "Host makbuzu") + "  " + hostState);
            }
            SetText(discipline, sb.ToString());
            var rows = new StringBuilder();
            bool accepted = hostState == "INJECTED" && hostHash.Length > 0 && hostHash == installedHash;
            rows.AppendLine("  EOS UNIFIED ENGINEERING DISCIPLINE  " + (availability == "available" ? Wire.String(installed, "version") : Inventory.Unknown));
            foreach (var entry in Wire.Array(installed, "components"))
            {
                var component = Wire.Map(entry);
                string core = Wire.String(component, "name");
                rows.AppendLine("  " + core.ToUpperInvariant() + "  " + (hostState.Length > 0 ? hostState : "AVAILABLE"));
                rows.AppendLine("    " + L("Core engineering methodology", "Çekirdek mühendislik metodolojisi") + "  " + Wire.String(component, "version"));
                rows.AppendLine("    " + L("Bootstrap", "Başlangıç") + "  MANDATORY");
                rows.AppendLine("    " + L("Host acceptance", "Host kabulü") + "  " + (accepted ? "VERIFIED" : "UNVERIFIED"));
            }
            rows.AppendLine("  " + L("Host receipt", "Host makbuzu") + "  " + (hostState.Length > 0 ? hostState : L("none in this scope", "bu kapsamda yok")));
            if (installedHash.Length > 0) rows.AppendLine("  SHA-256  " + installedHash.Substring(0, Math.Min(16, installedHash.Length)) + "…");
            if (hostHash.Length > 0) rows.AppendLine("  " + L("Receipt matches installed", "Makbuz kurulu ile eşleşir") + "  " + (hostHash == installedHash ? "YES" : "NO"));
            if (evidence != null) rows.AppendLine("  " + L("Context mechanism", "Bağlam mekanizması") + "  " + evidence.Read("mechanism"));
            rows.AppendLine("  " + L("MODEL INDEPENDENT · ALWAYS-ON CORE · SESSION SCOPED", "MODELDEN BAĞIMSIZ · HER ZAMAN AÇIK ÇEKİRDEK · OTURUM KAPSAMLI"));
            SetText(disciplineLower, rows.ToString());
        }

        private void PopulateAgents()
        {
            var expanded = new HashSet<string>();
            CollectExpanded(agents.Nodes, expanded);
            var nodes = new Dictionary<string, TreeNode>();
            var evidence = displayed.Where(x => x.Agent.Length > 0).GroupBy(x => x.Agent)
                .ToDictionary(x => x.Key, x => x.ToList(), StringComparer.Ordinal);
            var lifecycle = AgentStates();
            var ids = last.Items("AGENT_REGISTRY").Concat(evidence.Keys).Concat(lifecycle.Keys)
                .Distinct(StringComparer.Ordinal).OrderBy(x => x).ToList();
            foreach (string id in ids)
            {
                List<Observation> items;
                evidence.TryGetValue(id, out items);
                string tag = id == "chief-architect" ? "core" : "agent:" + id;
                var model = Node(tag, id, Palette.Cyan, items ?? new List<Observation>(),
                    "DISCOVERED", CurrentMode());
                string shown;
                if (!lifecycle.TryGetValue(id, out shown)) shown = model.Status;
                nodes[id] = new TreeNode((id == "chief-architect" ? "CEO  /  " : "") + id + "  ·  " + shown)
                    { Name = id, Tag = tag, ForeColor = Palette.Status(shown) };
            }
            agents.BeginUpdate();
            agents.Nodes.Clear();
            var parents = evidence.ToDictionary(x => x.Key,
                x => x.Value.Select(y => y.Parent).LastOrDefault(y => y.Length > 0));
            foreach (string id in ids)
            {
                string parent;
                parents.TryGetValue(id, out parent);
                if (parent != null && nodes.ContainsKey(parent) && !HasCycle(id, parents))
                    nodes[parent].Nodes.Add(nodes[id]);
                else agents.Nodes.Add(nodes[id]);
            }
            foreach (string id in ids.Where(expanded.Contains)) nodes[id].Expand();
            agents.EndUpdate();
        }

        private static void CollectExpanded(TreeNodeCollection nodes, HashSet<string> expanded)
        {
            foreach (TreeNode node in nodes)
            {
                if (node.IsExpanded) expanded.Add(node.Name);
                if (node.Nodes.Count > 0) CollectExpanded(node.Nodes, expanded);
            }
        }

        private static bool HasCycle(string child, Dictionary<string, string> parents)
        {
            var seen = new HashSet<string>();
            string current = child;
            while (current != null && parents.ContainsKey(current))
            {
                if (!seen.Add(current)) return true;
                current = parents[current];
            }
            return false;
        }

        private void RenderRuntime()
        {
            var info = SelectedSession;
            var sb = new StringBuilder();
            sb.AppendLine(L("RUNTIME INTELLIGENCE", "ÇALIŞMA ZAMANI İSTİHBARATI"));
            sb.AppendLine(L("Engine", "Motor") + "  " + (Wire.String(last.Engine, "version").Length == 0 ? Inventory.Unknown
                : Wire.String(last.Engine, "version") + " · " + Wire.String(last.Engine, "layout")
                  + (Wire.String(last.Engine, "manifestSha256").Length > 0 ? " · manifest " + Wire.String(last.Engine, "manifestSha256") : "")));
            sb.AppendLine(L("Host", "Host") + "  " + Unknown(info == null ? "" : info.Host));
            sb.AppendLine(L("Model", "Model") + "  " + Unknown(LastField("model")));
            sb.AppendLine(L("Provider", "Sağlayıcı") + "  " + Unknown(LastField("provider")));
            foreach (string key in new[] { "input_tokens", "output_tokens", "cost", "duration_seconds" })
            {
                var item = displayed.LastOrDefault(x => Wire.Get(x.Fields, key) != null);
                sb.AppendLine(FieldName(key) + "  " + (item == null ? Unknown("") : DisplayValue(Wire.Get(item.Fields, key))));
            }

            sb.AppendLine();
            sb.AppendLine(L("PROJECT CONTEXT", "PROJE BAĞLAMI"));
            if (info == null)
            {
                foreach (var project in last.Projects.Take(48))
                {
                    var sessions = last.Sessions.Where(x => x.Project == project.Key).ToList();
                    string state = sessions.Any(x => x.Mode == "live") ? "LIVE"
                        : sessions.Any(x => x.Mode == "stale") ? "STALE" : "DISCONNECTED";
                    sb.AppendLine((project.Value.Length > 0 ? project.Value : project.Key) + "  ·  " + ModeName(state));
                }
                if (last.Projects.Count == 0) sb.AppendLine(Unknown(""));
            }
            else
            {
                string label;
                sb.AppendLine(last.Projects.TryGetValue(info.Project, out label) ? label : info.Project);
                sb.AppendLine(L("Session", "Oturum") + "  " + info.Id);
                if (info.LastSeen != DateTime.MinValue)
                    sb.AppendLine(L("Last event", "Son olay") + "  " + info.LastSeen.ToLocalTime().ToString("G"));
            }

            sb.AppendLine();
            sb.AppendLine(L("DISCOVERED CAPABILITIES", "BULUNAN YETENEKLER"));
            foreach (var entry in last.Registries.Take(32))
            {
                string state = Wire.String(Wire.Map(entry.Value), "state");
                sb.AppendLine(entry.Key + "  /  " + Unknown(state));
                var adapters = new HashSet<string>(last.AdapterOnly(entry.Key), StringComparer.Ordinal);
                foreach (string id in last.Items(entry.Key).Take(12))
                    sb.AppendLine("  " + id + (adapters.Contains(id) ? "  ·  ADAPTER_ONLY" : ""));
            }
            if (last.Registries.Count == 0) sb.AppendLine(Unknown(""));
            SetText(runtime, sb.ToString());
        }

        private void RenderTimeline()
        {
            string selectedFamily = (family.SelectedItem as Choice ?? Choice.Overview).Key;
            string[] names = displayed.Select(x => x.Family).Where(x => x.Length > 0)
                .Distinct(StringComparer.Ordinal).OrderBy(x => x).ToArray();
            if (family.Items.Count != names.Length + 1 ||
                !names.SequenceEqual(family.Items.Cast<Choice>().Skip(1).Select(x => x.Key)))
            {
                updating = true;
                family.BeginUpdate();
                family.Items.Clear();
                family.Items.Add(new Choice("", L("All events", "Tümü")));
                foreach (string name in names) family.Items.Add(new Choice(name, name));
                family.SelectedIndex = Math.Max(0, Array.IndexOf(names, selectedFamily) + 1);
                family.EndUpdate();
                updating = false;
            }

            var prior = timeline.SelectedItem as EventRow;
            updating = true;
            timeline.BeginUpdate();
            timeline.Items.Clear();
            string query = search.Text.Trim();
            bool overview = SelectedSession == null && !replay;
            if (overview && query.Length == 0 && selectedFamily.Length == 0)
                foreach (var project in last.Projects)
                {
                    var sessions = last.Sessions.Where(x => x.Project == project.Key).ToList();
                    string state = sessions.Any(x => x.Mode == "live") ? "LIVE"
                        : sessions.Any(x => x.Mode == "stale") ? "STALE" : "DISCONNECTED";
                    timeline.Items.Add(project.Value + "  ·  " + ModeName(state));
                }
            foreach (var item in displayed.AsEnumerable().Reverse().Where(x =>
                (selectedFamily.Length == 0 || x.Family == selectedFamily) && (query.Length == 0 ||
                (x.Subject + " " + x.Status + " " + x.Family + " " + x.Kind + " " + x.Agent + " " + x.Tool)
                .IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0)))
            {
                string projectName;
                last.Projects.TryGetValue(item.Project, out projectName);
                var row = new EventRow(item, overview ? projectName : null);
                timeline.Items.Add(row);
                if (prior != null && prior.Event.Id == item.Id) timeline.SelectedItem = row;
            }
            if (timeline.Items.Count == 0)
                timeline.Items.Add(SelectedSession == null ? L("Choose a project session above", "Yukarıdan bir proje oturumu seçin")
                    : L("No matching observations", "Eşleşen gözlem yok"));
            timeline.EndUpdate();
            updating = false;
        }

        private void SelectNode(string key)
        {
            if (key == "more") { OpenDetail(2); return; }
            selectedNode = key;
            topology.FocusNode(key);
            RenderSelection(true);
        }

        private void RenderSelection(bool activateTab)
        {
            GraphNode model = graph.FirstOrDefault(x => x.Key == selectedNode);
            if (model == null && selectedNode.StartsWith("agent:", StringComparison.Ordinal))
            {
                string id = selectedNode.Substring(6);
                var events = displayed.Where(x => x.Agent == id).ToList();
                bool found = last.Items("AGENT_REGISTRY").Contains(id);
                model = Node(selectedNode, id, Palette.Cyan, events, found ? "DISCOVERED" : "UNKNOWN", CurrentMode());
                string state;
                if (AgentStates().TryGetValue(id, out state)) model.Status = state;
            }
            if (model == null) return;

            var sb = new StringBuilder();
            sb.AppendLine(model.Name);
            sb.AppendLine(L("State", "Durum") + "  " + model.Status);
            if (model.Parent != null) sb.AppendLine(L("Parent", "Üst öğe") + "  " + model.Parent);
            if (model.Key == "skill" || model.Key == "orchestrators")
            {
                var ids = last.Items(model.Key == "skill" ? "SKILL_INDEX" : "ORCHESTRATORS").Take(30).ToArray();
                if (ids.Length > 0) sb.AppendLine(L("Discovered", "Bulunan") + "  " + String.Join(", ", ids));
            }
            if (model.Evidence.Count > 0)
            {
                sb.AppendLine();
                sb.AppendLine(L("LATEST OBSERVATION", "SON GÖZLEM"));
                AppendEvent(sb, model.Evidence.Last());
            }
            else
            {
                sb.AppendLine();
                sb.AppendLine(L("No session evidence for this node", "Bu düğüm için oturum kanıtı yok"));
            }
            SetText(inspector, sb.ToString());
            string evidenceNote = model.Evidence.Count > 0
                ? model.Evidence.Count + " " + L("observations", "gözlem") + "  ·  " + L("latest", "son") + " " + model.Evidence.Last().Timestamp.ToLocalTime().ToString("HH:mm:ss")
                : L("No session evidence for this node", "Bu düğüm için oturum kanıtı yok");
            strip.Set(model.Key == "core" ? L("CEO / CHIEF ARCHITECT", "CEO / BAŞ MİMAR") : model.Name,
                L("State", "Durum") + " " + model.Status + "  ·  " + evidenceNote + "  ·  " + L("Click a node or counter to open its detail.", "Ayrıntı için düğüm veya sayaca tıklayın."),
                model.Accent);
            if (activateTab) OpenDetail(0);
        }

        private void InspectEvent(Observation entry)
        {
            var sb = new StringBuilder(entry.Subject).AppendLine().AppendLine();
            AppendEvent(sb, entry);
            SetText(inspector, sb.ToString());
            OpenDetail(0);
        }

        private void AppendEvent(StringBuilder sb, Observation item)
        {
            sb.AppendLine(L("Time", "Zaman") + "  " + item.Timestamp.ToLocalTime().ToString("G"));
            foreach (string key in new[] { "kind", "status", "verdict", "severity", "project", "task", "session", "host",
                "agent", "parent", "skill", "tool", "server", "query", "source", "evidence", "correlation", "provider",
                "model", "version", "input_tokens", "output_tokens", "cost", "currency", "duration_seconds", "input_bytes",
                "output_bytes", "argument_count", "mechanism", "artifact_sha256" })
            {
                object data = Wire.Get(item.Fields, key);
                if (data != null && DisplayValue(data).Length > 0)
                    sb.AppendLine(FieldName(key) + "  " + DisplayValue(data));
            }
        }

        private string FieldName(string key)
        {
            if (!tr) return CultureInfo.InvariantCulture.TextInfo.ToTitleCase(key.Replace('_', ' '));
            switch (key)
            {
                case "kind": return "Olay";
                case "status": return "Durum";
                case "verdict": return "Karar";
                case "severity": return "Önem";
                case "project": return "Proje";
                case "task": return "Görev";
                case "session": return "Oturum";
                case "agent": return "Ajan";
                case "parent": return "Üst öğe";
                case "skill": return "Beceri";
                case "tool": return "Araç";
                case "source": return "Kaynak";
                case "evidence": return "Kanıt";
                case "correlation": return "Korelasyon";
                case "provider": return "Sağlayıcı";
                case "reason": return "Gerekçe";
                case "input_tokens": return "Girdi token";
                case "output_tokens": return "Çıktı token";
                case "cost": return "Maliyet";
                case "duration_seconds": return "Süre (sn)";
                case "tool_input": return "Araç girdisi";
                case "tool_result": return "Araç çıktısı";
                default: return key;
            }
        }

        private static string DisplayValue(object data)
        {
            if (!(data is string || data is int || data is long || data is double || data is decimal || data is bool))
                return "";
            string text = Convert.ToString(data, CultureInfo.InvariantCulture);
            return text.Length > 1024 ? text.Substring(0, 1024) + "…" : text;
        }

        private string LastField(string key)
        {
            var item = displayed.LastOrDefault(x => x.Read(key).Length > 0);
            return item == null ? "" : item.Read(key);
        }

        private string Unknown(string value) { return value.Length == 0 ? L("Unknown", "Bilinmiyor") : value; }
        private static void SetText(RichTextBox box, string value) { if (box.Text != value) box.Text = value; }
        private static void SetText(LedgerList box, string value) { box.SetText(value); }

        private void ToggleReplay()
        {
            if (replay) { EndReplay(); RenderState(); return; }
            var info = SelectedSession;
            if (info == null) return;
            replayEvents = archive.Load(info, preferences.RetentionDays).Concat(last.Events.Where(info.Contains))
                .GroupBy(x => x.Id).Select(x => x.Last()).OrderBy(x => x.Timestamp).Take(500).ToList();
            if (replayEvents.Count == 0) return;
            replay = true;
            playing = false;
            updating = true;
            seek.Enabled = play.Enabled = speed.Enabled = true;
            seek.Maximum = replayEvents.Count;
            seek.Value = 1;
            playbackTime = replayEvents[0].Timestamp;
            replayButton.Text = L("End replay", "Tekrarı bitir");
            updating = false;
            RenderState();
        }

        private void EndReplay()
        {
            replay = playing = false;
            seek.Enabled = play.Enabled = speed.Enabled = false;
            seek.Value = 0;
            play.Text = L("Play", "Oynat");
            replayButton.Text = L("Replay", "Yeniden oynat");
        }

        private void PlayPause()
        {
            if (!replay || replayEvents.Count == 0) return;
            if (!playing && seek.Value >= replayEvents.Count) seek.Value = 1;
            playing = !playing;
            play.Text = playing ? L("Pause", "Duraklat") : L("Play", "Oynat");
            UpdateRendering();
        }

        private void AdvancePlayback()
        {
            double multiplier = new[] { .5, 1, 2, 4 }[Math.Max(0, speed.SelectedIndex)];
            playbackTime = playbackTime.AddMilliseconds(pulse.Interval * multiplier);
            int index = replayEvents.FindLastIndex(x => x.Timestamp <= playbackTime) + 1;
            if (seek.Value != index)
            {
                updating = true;
                seek.Value = index;
                updating = false;
                RenderState();
            }
            if (index >= replayEvents.Count) PlayPause();
        }

        private void Export()
        {
            if (SelectedSession == null || displayed.Count == 0) return;
            using (var save = new SaveFileDialog { FileName = "eos-nexus-session.json", DefaultExt = "json",
                Filter = "JSON (*.json)|*.json", Title = L("Export current session", "Oturumu dışa aktar") })
            {
                if (save.ShowDialog(this) != DialogResult.OK) return;
                try
                {
                    Wire.WriteAtomic(save.FileName, Wire.Json().Serialize(new Dictionary<string, object>
                    {
                        { "schema", 1 }, { "mode", demo ? "demo" : "recorded" },
                        { "events", displayed.Select(x => x.Fields).ToArray() }
                    }));
                }
                catch (Exception error)
                {
                    if (!(error is UnauthorizedAccessException || error is IOException ||
                        error is InvalidOperationException)) throw;
                    DisplayError(L("The session could not be exported.", "Oturum dışa aktarılamadı."));
                }
            }
        }

        private void TogglePause()
        {
            paused = !paused;
            pause.Text = paused ? L("Resume", "Sürdür") : L("Pause", "Duraklat");
            RenderState();
        }

        private void FullScreen()
        {
            if (!full) { stateBeforeFull = WindowState == FormWindowState.Maximized ? FormWindowState.Maximized : FormWindowState.Normal; if (stateBeforeFull == FormWindowState.Normal) normalBounds = Bounds; }
            full = !full;
            titleBar.Visible = !full;
            bottomGrip.Visible = false;
            if (WindowState == FormWindowState.Maximized) WindowState = FormWindowState.Normal;
            WindowState = full ? FormWindowState.Maximized : stateBeforeFull;
            if (!full && stateBeforeFull == FormWindowState.Normal && !normalBounds.IsEmpty) Bounds = Fit(normalBounds);
            titleBar.SetState(WindowState == FormWindowState.Maximized, full);
            LayoutPage();
        }

        protected override bool ProcessCmdKey(ref Message message, Keys key)
        {
            if (key == Keys.F11 || (full && key == Keys.Escape)) { FullScreen(); return true; }
            if (key == (Keys.Control | Keys.F)) { search.Focus(); return true; }
            if (key == (Keys.Control | Keys.D0)) { topology.Fit(); return true; }
            return base.ProcessCmdKey(ref message, key);
        }

        private void ToTray()
        {
            RememberWindow();
            Hide();
            if (playing) PlayPause();
            pulse.Stop();
            topology.SuspendMotion();
            StopConnection();
            tray.Visible = true;
        }

        private void Reopen()
        {
            Show();
            if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
            tray.Visible = false;
            Activate();
            StartConnection();
            pulse.Start();
            RenderState();
        }

        private void Exit()
        {
            exiting = true;
            Close();
        }

        private void WindowClosing(object sender, FormClosingEventArgs args)
        {
            if (!exiting && args.CloseReason == CloseReason.UserClosing && preferences.CloseToTray &&
                options.SmokeSeconds == 0)
            {
                args.Cancel = true;
                ToTray();
                return;
            }
            RememberWindow();
            exiting = true;
            pulse.Stop();
            topology.SuspendMotion();
            StopConnection();
            archive.Flush(preferences.RetentionDays, true);
            tray.Visible = false;
        }

        private void NotifySecurity()
        {
            if (!preferences.Notifications || preferences.Quiet || CurrentMode() != "LIVE") return;
            var denial = displayed.LastOrDefault(x => x.IsSecurity && (x.Verdict == "DENY" || x.Status == "DENIED"));
            if (denial == null || denial.Id == notified || DateTime.UtcNow - denial.Timestamp > TimeSpan.FromSeconds(7)) return;
            notified = denial.Id;
            // Keep sensitive event content out of shell notification history.
            tray.Visible = true;
            tray.ShowBalloonTip(3500, "EOS NEXUS", L("EOS reported a security denial in this session.",
                "EOS bu oturumda bir güvenlik reddi bildirdi."), ToolTipIcon.Warning);
        }

        private void DisplayError(string message)
        {
            MessageBox.Show(this, message, "EOS NEXUS", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }

        private void ChangePreferences()
        {
            using (var form = new Form
            {
                Text = L("NEXUS settings", "NEXUS ayarları"), StartPosition = FormStartPosition.CenterParent,
                ClientSize = UiScale.Px(440, 500), FormBorderStyle = FormBorderStyle.FixedDialog, BackColor = Palette.Obsidian,
                ForeColor = Palette.Text, Font = Palette.Body, MinimizeBox = false, MaximizeBox = false, ShowInTaskbar = false
            })
            {
                var items = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown,
                    WrapContents = false, Padding = new Padding(UiScale.Px(14)), AutoScroll = true };
                form.Controls.Add(items);
                var auto = Option(items, L("Open on EOS activation", "EOS etkinleştiğinde aç"), preferences.AutoOpen);
                var mini = Option(items, L("Open automatically in tray", "Otomatik açılışı tepside başlat"), preferences.OpenMinimized);
                var close = Option(items, L("Closing the window keeps NEXUS in tray", "Pencereyi kapatınca NEXUS'u tepside tut"), preferences.CloseToTray);
                var animation = Option(items, L("Enable animations", "Animasyonları etkinleştir"), preferences.Animations);
                var reduced = Option(items, L("Reduced motion", "Azaltılmış hareket"), preferences.ReducedMotion);
                var low = Option(items, L("Low-resource mode", "Düşük kaynak modu"), preferences.LowResource);
                var quiet = Option(items, L("Quiet mode", "Sessiz mod"), preferences.Quiet);
                var notes = Option(items, L("Security denial notifications", "Güvenlik reddi bildirimleri"), preferences.Notifications);
                var startup = Option(items, L("Start NEXUS with Windows", "NEXUS'u Windows ile başlat"), preferences.StartWithWindows);
                var lang = new ComboBox();
                SetupCombo(lang, 140, L("Interface language", "Arayüz dili"));
                lang.Items.AddRange(new object[] { "English", "Türkçe" });
                lang.SelectedIndex = tr ? 1 : 0;
                items.Controls.Add(lang);
                var prompt = new Label { AutoSize = true, Text = L("Replay archive retention in days (0 disables storage)",
                    "Oturum arşivi saklama süresi, gün (0: kayıt kapalı)") };
                items.Controls.Add(prompt);
                var retention = new NumericUpDown { Minimum = 0, Maximum = 30, Value = preferences.RetentionDays, Width = 80,
                    AccessibleName = prompt.Text };
                items.Controls.Add(retention);
                var actions = new FlowLayoutPanel { AutoSize = true };
                var save = ButtonFor(L("Save", "Kaydet"), () => form.DialogResult = DialogResult.OK);
                actions.Controls.Add(save);
                actions.Controls.Add(ButtonFor(L("Cancel", "İptal"), () => form.DialogResult = DialogResult.Cancel));
                items.Controls.Add(actions);
                form.AcceptButton = save;
                if (form.ShowDialog(this) != DialogResult.OK) return;
                bool languageChanged = (lang.SelectedIndex == 1) != tr;
                bool restartObserver = low.Checked != preferences.LowResource;
                try
                {
                    if (startup.Checked != preferences.StartWithWindows)
                        Preferences.ApplyStartup(startup.Checked, options.Home);
                    preferences.AutoOpen = auto.Checked;
                    preferences.OpenMinimized = mini.Checked;
                    preferences.CloseToTray = close.Checked;
                    preferences.Animations = animation.Checked;
                    preferences.ReducedMotion = reduced.Checked;
                    preferences.LowResource = low.Checked;
                    preferences.Quiet = quiet.Checked;
                    preferences.Notifications = notes.Checked;
                    preferences.StartWithWindows = startup.Checked;
                    preferences.Language = lang.SelectedIndex == 1 ? "tr" : "en";
                    preferences.RetentionDays = (int)retention.Value;
                    preferences.Save();
                    archive.Flush(preferences.RetentionDays, true);
                    lastArchiveScan = DateTime.MinValue;
                    if (restartObserver) { StopConnection(); StartConnection(); }
                    RefreshSessions();
                    RenderState();
                    if (languageChanged) MessageBox.Show(this, L("Reopen NEXUS to apply the interface language everywhere.",
                        "Arayüz dilini tüm ekrana uygulamak için NEXUS'u yeniden açın."), "EOS NEXUS",
                        MessageBoxButtons.OK, MessageBoxIcon.Information);
                }
                catch (Exception error)
                {
                    if (!(error is IOException || error is UnauthorizedAccessException || error is InvalidOperationException
                        || error is System.Security.SecurityException)) throw;
                    DisplayError(L("The settings could not be saved.", "Ayarlar kaydedilemedi."));
                }
            }
        }

        private static CheckBox Option(FlowLayoutPanel panel, string name, bool value)
        {
            var box = new CheckBox { Text = name, Checked = value, AutoSize = true, Margin = new Padding(0, 2, 0, 3) };
            panel.Controls.Add(box);
            return box;
        }

        private void CaptureScreen(string path)
        {
            if (!virtualView.IsEmpty)
            {
                LayoutPage();
                Application.DoEvents();
                using (var whole = new Bitmap(page.Width, page.Height))
                {
                    page.DrawToBitmap(whole, new Rectangle(Point.Empty, page.Size));
                    whole.Save(path, ImageFormat.Png);
                }
                return;
            }
            using (var image = new Bitmap(Width, Height))
            {
                bool copied = false;
                bool onScreen = Screen.PrimaryScreen.Bounds.Contains(Bounds);
                try
                {
                    if (!onScreen) throw new ArgumentException("larger than the screen");
                    TopMost = true;
                    Activate();
                    Application.DoEvents();
                    Thread.Sleep(300);
                    using (var graphics = Graphics.FromImage(image))
                        graphics.CopyFromScreen(Location, Point.Empty, Size);
                    copied = true;
                }
                catch (Exception error)
                {
                    if (!(error is System.ComponentModel.Win32Exception || error is ArgumentException
                        || error is InvalidOperationException)) throw;
                }
                finally { TopMost = false; }
                if (!copied) DrawToBitmap(image, new Rectangle(Point.Empty, Size));
                image.Save(path, ImageFormat.Png);
            }
        }

        // Structural acceptance check: every placed region stays inside the page and nothing overlaps its neighbour.
        private string[] LayoutIssues()
        {
            var issues = new List<string>();
            var items = page.Controls.Cast<Control>().Where(x => x.Visible && x.Width > 0 && x.Height > 0).ToList();
            foreach (var item in items)
                if (item.Left < 0 || item.Right > page.Width + 1 || item.Top < 0 || item.Bottom > page.Height + 1)
                    issues.Add("outside page: " + item.GetType().Name + " " + item.Bounds);
            for (int i = 0; i < items.Count; i++)
                for (int j = i + 1; j < items.Count; j++)
                {
                    var overlap = Rectangle.Intersect(items[i].Bounds, items[j].Bounds);
                    if (overlap.Width > 2 && overlap.Height > 2) issues.Add("overlap: " + items[i].GetType().Name + " / " + items[j].GetType().Name + " " + overlap);
                }
            return issues.ToArray();
        }

        private void FinishSmoke()
        {
            if (finishing) return;
            finishing = true;
            string finalMode = CurrentMode();
            pulse.Stop();
            scroller.AutoScrollPosition = Point.Empty;
            if (options.Show == "overview")
            {
                followLive = false;
                selection = "";
                RefreshSessions();
                RenderState();
            }
            if (options.Show != null && options.Show.StartsWith("skills", StringComparison.Ordinal))
            {
                OpenDetail(skillsTab);
                string wanted = options.Show.Contains(":") ? options.Show.Substring(options.Show.IndexOf(':') + 1) : "";
                if (wanted.Length > 0) skillsFull.SelectItem(wanted);
            }
            if (options.Screenshot != null) CaptureScreen(options.Screenshot);
            if (options.ScreenshotBottom != null)
            {
                scroller.AutoScrollPosition = new Point(0, 100000);
                Application.DoEvents();
                CaptureScreen(options.ScreenshotBottom);
            }
            if (options.PerfOutput != null)
            {
                using (var process = Process.GetCurrentProcess())
                {
                    double elapsed = benchmark.Elapsed.TotalSeconds;
                    double measured = Math.Max(.01, elapsed - sampleAt);
                    var observer = connection == null ? new KeyValuePair<double, long>() : connection.Metrics();
                    double desktopCpu = process.TotalProcessorTime.TotalSeconds - firstCpu;
                    double observerCpu = Math.Max(0, observer.Key - firstObserverCpu);
                    var probe = new Dictionary<string, object>();
                    string typed = skillsFull.Search.Text;
                    skillsFull.Search.Text = "code-quality";
                    probe["searchRows"] = skillsFull.VisibleCount;
                    skillsFull.Search.Text = typed;
                    var data = new Dictionary<string, object> { { "elapsedSeconds", elapsed },
                        { "measurementSeconds", measured },
                        { "cpuOfMachinePercent", desktopCpu * 100 / measured / Environment.ProcessorCount },
                        { "combinedCpuOfMachinePercent", (desktopCpu + observerCpu) * 100 / measured / Environment.ProcessorCount },
                        { "paintedFramesDuringMeasurement", topology.PaintedFrames - firstPaintedFrames },
                        { "animatedFramesDuringMeasurement", topology.AnimatedFrames - firstAnimatedFrames },
                        { "maxWorkingSetBytes", maxWorkingSet }, { "paintedFrames", topology.PaintedFrames },
                        { "maxCombinedWorkingSetBytes", maxCombinedWorkingSet },
                        { "animatedFrames", topology.AnimatedFrames }, { "observedSessions", last.Sessions.Count },
                        { "observedEvents", last.Events.Count }, { "mode", finalMode },
                        { "selectedEvents", displayed.Count }, { "selectedSession", SelectedSession == null ? null : SelectedSession.Id },
                        { "securityDenials", displayed.Count(x => x.IsSecurity && (x.Verdict == "DENY" || x.Status == "DENIED")) },
                        { "activeNodesAtExit", graph.Count(x => x.Active) },
                        { "logicalCpus", Environment.ProcessorCount },
                        { "renderStateCount", renderCount }, { "renderStateMaxMs", renderMaxMs }, { "renderStateSteadyMaxMs", renderSteadyMaxMs }, { "renderSectionMaxMs", new Dictionary<string, object>(sectionMaxMs.ToDictionary(x => x.Key, x => (object)x.Value)) },
                        { "heartbeatGapMaxMs", heartbeatGapMaxMs },
                        { "uiScale", UiScale.Factor }, { "clientWidth", ClientSize.Width }, { "clientHeight", ClientSize.Height },
                        { "scrollMinHeight", scroller.AutoScrollMinSize.Height }, { "scrollMinWidth", scroller.AutoScrollMinSize.Width },
                        { "cardCount", cardControls.Count },
                        { "pageWidth", page.Width }, { "pageHeight", page.Height }, { "windowBounds", Bounds.ToString() + " " + WindowState + " max=" + MaximumSize },
                        { "topologyBounds", topology.Bounds.ToString() }, { "cardBounds", cardControls.Select(x => x.Bounds.ToString()).ToArray() },
                        { "layoutIssues", LayoutIssues() },
                        { "cards", cardData.Select(x => new Dictionary<string, object> { { "key", x.Key }, { "title", x.Title },
                            { "scope", x.Scope }, { "lines", x.Lines.Select(l => l.Tag + "|" + l.Label + "|" + l.Value).ToArray() } }).ToArray() },
                        { "skillHeader", skillsFull.Header }, { "skillRows", skillsFull.VisibleCount },
                        { "skillEmpty", skillsFull.EmptyState }, { "skillFilter", skillsFull.FilterKey },
                        { "skillProbe", probe }, { "skillDetail", skillsFull.DetailText },
                        { "cardClippedLines", cardControls.Sum(x => x.ClippedLines) },
                        { "cardClippedText", String.Join(" ", cardControls.Select(x => x.ClippedText)) },
                        { "cardsFocusable", cardControls.Count(x => x.TabStop && x.CanFocus && x.AccessibleName.Length > 0) },
                        { "reducedMotion", preferences.ReducedMotion }, { "lowResource", preferences.LowResource },
                        { "skillTop", skillsFull.List.Items.Cast<object>().Take(6).Select(x => x.ToString()).ToArray() },
                        { "contextLine", contextLine.Text }, { "runtimeFooter", runtimeFooter.Text },
                        { "brain", brain.RawText }, { "gates", gateBox.RawText }, { "promotion", promotionBox.RawText },
                        { "discipline", discipline.Text }, { "disciplineRows", disciplineLower.RawText }, { "security", securityText.Text },
                        { "agents", agents.Nodes.Cast<TreeNode>().Select(x => x.Text).ToArray() },
                        { "samplerCpuOfMachine", sampler.CpuOfMachine }, { "samplerFps", sampler.Fps },
                        { "samplerWorkingSetBytes", sampler.WorkingSet },
                        { "coreStatus", graph.Where(x => x.Key == "core").Select(x => x.Status).FirstOrDefault() } };
                    Wire.WriteAtomic(options.PerfOutput, Wire.Json().Serialize(data));
                }
            }
            Exit();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                pulse.Dispose();
                tray.Dispose();
                StopConnection();
            }
            base.Dispose(disposing);
        }

        private sealed class Choice
        {
            internal static readonly Choice Overview = new Choice("", "");
            internal readonly string Key;
            internal readonly SessionInfo Info;
            private readonly string label;
            internal Choice(string key, string label, SessionInfo info = null) { Key = key; this.label = label; Info = info; }
            public override string ToString() { return label; }
        }

        private sealed class EventRow
        {
            internal readonly Observation Event;
            private readonly string project;
            internal EventRow(Observation item, string project = null) { Event = item; this.project = project; }
            public override string ToString() { return Event.Timestamp.ToLocalTime().ToString("HH:mm:ss")
                + (String.IsNullOrEmpty(project) ? "" : "  " + project)
                + "  " + Event.Family.ToUpperInvariant() + "  " + Event.Subject + "  " + Event.Status; }
        }

    }
}
