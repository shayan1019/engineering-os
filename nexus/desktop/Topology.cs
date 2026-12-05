using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Linq;
using System.Windows.Forms;

namespace Eos.Nexus
{
    internal static class Palette
    {
        internal static readonly Color Obsidian = Color.FromArgb(7, 12, 22);
        internal static readonly Color Panel = Color.FromArgb(13, 23, 37);
        internal static readonly Color Edge = Color.FromArgb(38, 58, 77);
        internal static readonly Color Text = Color.FromArgb(220, 235, 247);
        internal static readonly Color Muted = Color.FromArgb(154, 176, 195);
        internal static readonly Color Cyan = Color.FromArgb(75, 214, 240);
        internal static readonly Color Violet = Color.FromArgb(181, 145, 249);
        internal static readonly Color Green = Color.FromArgb(99, 230, 174);
        internal static readonly Color Red = Color.FromArgb(255, 117, 134);
        internal static readonly Color Amber = Color.FromArgb(255, 205, 119);
        internal static Font Body = new Font("Segoe UI", 9.5f);
        internal static Font Small = new Font("Segoe UI", 8.5f);
        internal static Font Label = new Font("Segoe UI Semibold", 9.5f);
        internal static Font Mono = new Font("Consolas", 9.5f);
        internal static Font Title = new Font("Segoe UI Semibold", 13.0f);
        internal static Font Core = new Font("Segoe UI Semibold", 36.0f);
        internal static Font Big = new Font("Segoe UI Semibold", 26.0f);
        internal static Font Huge = new Font("Segoe UI Semibold", 34.0f);

        internal static Color With(Color color, int alpha) { return Color.FromArgb(alpha, color); }
        internal static Color Status(string status)
        {
            if (status == "DENIED" || status == "DENY" || status == "FAIL" || status == "FAILED") return Red;
            if (status == "PASS" || status == "VERIFIED" || status == "COMPLETED" || status == "ALLOW") return Green;
            if (status == "BLOCKED" || status == "STALE" || status == "REJECTED" || status == "REPORTED_PASS" || status == "UNAVAILABLE"
                || status == "CONTEXT_EMITTED" || status == "ASK" || status == "UNVERIFIED") return Amber;
            if (status == "ACTIVE" || status == "IN_USE" || status == "LIVE" || status == "STARTED"
                || status == "RUNNING" || status == "INJECTED" || status == "COORDINATING") return Cyan;
            if (status == "LOADED" || status == "SELECTED") return Violet;
            return Muted;
        }
    }

    internal sealed class GraphNode
    {
        internal string Key, Name, Status, Parent;
        internal Color Accent;
        internal bool Active;
        internal List<Observation> Evidence;
    }

    // The scene lives in the coordinate space of the approved reference (1156 x 594 around the CEO core)
    // and is scaled uniformly; a wider control pushes the two node columns outward instead of shrinking them.
    internal sealed class Topology : Control
    {
        private const float DesignWidth = 1156f, DesignHeight = 594f, YShift = -5f;
        private const float NodeWidth = 294f, CoreRadius = 125f;
        private static readonly string[] LeftOrder = { "discipline", "skill", "tools", "model", "projects", "graphify", "security", "orchestrators" };
        private static Font nodeTitle, nodeStatus, coreBig, coreSmall, coreCaption;

        private readonly Stopwatch time = Stopwatch.StartNew();
        private readonly Dictionary<string, PointF> moved = new Dictionary<string, PointF>();
        private readonly Dictionary<string, RectangleF> hits = new Dictionary<string, RectangleF>();
        private readonly Dictionary<string, SizeF> sizes = new Dictionary<string, SizeF>();
        private readonly Dictionary<string, PointF[]> edges = new Dictionary<string, PointF[]>();
        private readonly Timer clock;
        private List<GraphNode> nodes = new List<GraphNode>();
        private PointF pan;
        private Point last;
        private string dragging;
        private Point mouseDown;
        private float zoom = 1;
        private bool motion, lowResource, flow, active;
        private string selected = "core";
        private string subtitle = "";
        private Bitmap background;
        private Dictionary<string, PointF> anchors;
        private Rectangle lastMotion;
        private bool needsRedraw = true;
        internal long PaintedFrames { get; private set; }
        internal long AnimatedFrames { get; private set; }
        internal event Action<string> Selected;

        internal Topology()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.UserPaint | ControlStyles.ResizeRedraw | ControlStyles.Selectable, true);
            BackColor = Palette.Obsidian;
            ForeColor = Palette.Text;
            TabStop = true;
            AccessibleName = "EOS NEXUS topology";
            if (nodeTitle == null)
            {
                float r = UiScale.FontRatio;
                nodeTitle = new Font("Segoe UI Semibold", 9.75f * r);
                nodeStatus = new Font("Segoe UI", 8.25f * r);
                coreBig = new Font("Segoe UI Semibold", 46f * r);
                coreSmall = new Font("Segoe UI Semibold", 9.5f * r);
                coreCaption = new Font("Segoe UI Semibold", 9.75f * r);
            }
            clock = new Timer { Interval = 15 };
            clock.Tick += (sender, args) => NextFrame();
            VisibleChanged += (sender, args) => UpdateClock();
        }

        internal void Render(List<GraphNode> data, bool animate, bool low, bool workflow, string caption)
        {
            nodes = data;
            motion = animate;
            lowResource = low;
            flow = workflow;
            subtitle = caption;
            active = nodes.Any(x => x.Active);
            UpdateClock();
            RedrawScene();
        }

        internal void SuspendMotion()
        {
            motion = false;
            UpdateClock();
        }

        private void UpdateClock()
        {
            int interval = lowResource ? 50 : 15;
            if (clock.Interval != interval) clock.Interval = interval;
            bool enable = motion && active && Visible;
            if (enable != clock.Enabled)
            {
                clock.Enabled = enable;
                RedrawScene();
            }
        }

        internal void Fit()
        {
            pan = PointF.Empty;
            zoom = 1;
            moved.Clear();
            RedrawScene();
        }

        internal void Zoom(float factor)
        {
            zoom = Math.Max(.55f, Math.Min(2.7f, zoom * factor));
            RedrawScene();
        }

        internal void FocusNode(string key)
        {
            selected = key;
            RedrawScene();
        }

        private readonly List<double> paintCostMs = new List<double>(), paintGapMs = new List<double>();
        private long lastPaintStamp;

        // Frame cost (time inside OnPaint) and the gap between animated paints, kept bounded for percentiles.
        internal double[] FrameStats()
        {
            double[] cost = Percentiles(paintCostMs), gap = Percentiles(paintGapMs);
            return new double[] { cost[0], cost[1], cost[2], gap[0], gap[1], gap[2], paintCostMs.Count };
        }

        private static double[] Percentiles(List<double> values)
        {
            if (values.Count == 0) return new double[] { -1, -1, -1 };
            double[] sorted = values.ToArray();
            Array.Sort(sorted);
            Func<double, double> at = q => sorted[Math.Min(sorted.Length - 1, (int)Math.Ceiling(q * sorted.Length) - 1 < 0 ? 0 : (int)Math.Ceiling(q * sorted.Length) - 1)];
            return new double[] { at(0.50), at(0.95), at(0.99) };
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            long started = Stopwatch.GetTimestamp();
            if (clock.Enabled && lastPaintStamp != 0 && paintGapMs.Count < 20000)
                paintGapMs.Add((started - lastPaintStamp) * 1000.0 / Stopwatch.Frequency);
            lastPaintStamp = started;
            try { PaintFrame(args); }
            finally
            {
                if (paintCostMs.Count < 20000) paintCostMs.Add((Stopwatch.GetTimestamp() - started) * 1000.0 / Stopwatch.Frequency);
            }
        }

        private void PaintFrame(PaintEventArgs args)
        {
            base.OnPaint(args);
            PaintedFrames++;
            if (clock.Enabled) AnimatedFrames++;
            if (Width < 10 || Height < 10) return;
            if (background == null || background.Width != Width || background.Height != Height)
            {
                if (background != null) background.Dispose();
                background = new Bitmap(Width, Height, System.Drawing.Imaging.PixelFormat.Format32bppPArgb);
                needsRedraw = true;
            }
            if (needsRedraw)
            {
                using (var layer = Graphics.FromImage(background)) DrawScene(layer);
                needsRedraw = false;
            }
            var clip = Rectangle.Intersect(args.ClipRectangle, ClientRectangle);
            if (clip.IsEmpty) return;
            args.Graphics.CompositingMode = CompositingMode.SourceCopy;
            args.Graphics.DrawImage(background, clip, clip, GraphicsUnit.Pixel);
            args.Graphics.CompositingMode = CompositingMode.SourceOver;
            if (clock.Enabled && anchors != null) DrawMotion(args.Graphics);
        }

        protected override void OnPaintBackground(PaintEventArgs args) { }

        private void RedrawScene()
        {
            needsRedraw = true;
            lastMotion = Rectangle.Empty;
            Invalidate();
        }

        private float CoreR { get { return flow ? 100f : CoreRadius; } }

        private void NextFrame()
        {
            if (needsRedraw || anchors == null) { Invalidate(); return; }
            var current = ScreenBounds(Circle(anchors["core"], CoreR + 36));
            double seconds = time.Elapsed.TotalSeconds;
            foreach (var node in nodes)
            {
                if (node.Key == "core" || !node.Active) continue;
                PointF packet;
                PointF[] edge;
                if (edges.TryGetValue(node.Key, out edge) && PacketPosition(edge, node, seconds, out packet))
                    current = Rectangle.Union(current, ScreenBounds(Circle(packet, 14)));
            }
            var invalid = lastMotion.IsEmpty ? current : Rectangle.Union(current, lastMotion);
            lastMotion = current;
            Invalidate(Rectangle.Intersect(invalid, ClientRectangle));
        }

        private float BaseScale() { return Math.Max(.1f, Math.Min(Width / DesignWidth, Height / DesignHeight)); }
        private float WorldScale() { return BaseScale() * zoom; }
        private float WorldWidth() { return Width / BaseScale(); }

        private PointF Origin()
        {
            return new PointF(Width / 2f + pan.X, Height / 2f + pan.Y + YShift * WorldScale());
        }

        private Rectangle ScreenBounds(RectangleF area)
        {
            float scale = WorldScale();
            var o = Origin();
            return Rectangle.FromLTRB((int)Math.Floor(o.X + area.Left * scale) - 2,
                (int)Math.Floor(o.Y + area.Top * scale) - 2, (int)Math.Ceiling(o.X + area.Right * scale) + 2,
                (int)Math.Ceiling(o.Y + area.Bottom * scale) + 2);
        }

        private void PrepareWorld(Graphics graphics)
        {
            graphics.SmoothingMode = SmoothingMode.AntiAlias;
            graphics.PixelOffsetMode = PixelOffsetMode.HighQuality;
            var o = Origin();
            graphics.TranslateTransform(o.X, o.Y);
            float scale = WorldScale();
            graphics.ScaleTransform(scale, scale);
        }

        private PointF World(Point point)
        {
            float scale = WorldScale();
            var o = Origin();
            return new PointF((point.X - o.X) / scale, (point.Y - o.Y) / scale);
        }

        private void DrawScene(Graphics graphics)
        {
            graphics.Clear(BackColor);
            DrawGrid(graphics);
            PrepareWorld(graphics);
            hits.Clear();
            edges.Clear();
            anchors = LayoutNodes();
            if (!flow) DrawOrbits(graphics);
            foreach (var node in nodes.Where(x => x.Key != "core"))
                DrawEdge(graphics, node);
            DrawCore(graphics, anchors["core"]);
            foreach (var node in nodes.Where(x => x.Key != "core"))
                DrawNode(graphics, node);
            graphics.ResetTransform();
            using (var muted = new SolidBrush(Palette.Muted))
                graphics.DrawString(subtitle, Palette.Small, muted, UiScale.Px(12), Height - Palette.Small.Height - UiScale.Px(6));
        }

        private void DrawOrbits(Graphics graphics)
        {
            float wide = Math.Max(0f, WorldWidth() - DesignWidth) / 2f;
            using (var orbit = new Pen(Palette.With(Palette.Cyan, 46), 1.2f))
            {
                graphics.DrawEllipse(orbit, -252 - wide * .35f, -224, 504 + wide * .7f, 448);
                orbit.DashStyle = DashStyle.Dot;
                orbit.Color = Palette.With(Palette.Cyan, 36);
                graphics.DrawEllipse(orbit, -290 - wide * .45f, -243, 580 + wide * .9f, 486);
                graphics.DrawEllipse(orbit, -165, -165, 330, 330);
            }
            using (var axis = new Pen(Palette.With(Palette.Cyan, 52), 1f) { DashStyle = DashStyle.Dash })
            {
                var router = anchors["router"];
                graphics.DrawLine(axis, 0, router.Y + 23, 0, -CoreRadius);
                PointF gate;
                if (anchors.TryGetValue("gate", out gate)) graphics.DrawLine(axis, 0, CoreRadius, 0, gate.Y - 22);
            }
        }

        private static bool IsLeft(GraphNode node)
        {
            return node.Key != "core" && node.Key != "router" && node.Key != "gate" && node.Key != "recovery"
                && !node.Key.StartsWith("agent:", StringComparison.Ordinal) && node.Key != "more";
        }

        private Dictionary<string, PointF> LayoutNodes()
        {
            var map = new Dictionary<string, PointF>();
            sizes.Clear();
            float wide = WorldWidth();
            if (flow)
            {
                float coreX = -wide / 2f + 190f;
                map["core"] = new PointF(coreX, 0);
                var rest = nodes.Where(x => x.Key != "core").ToList();
                int perColumn = Math.Max(1, (int)Math.Ceiling(rest.Count / 2.0));
                float step = Math.Min(48f, 500f / perColumn);
                for (int i = 0; i < rest.Count; i++)
                {
                    int column = i / perColumn, row = i % perColumn;
                    int rows = column == 0 ? perColumn : rest.Count - perColumn;
                    float x = coreX + 120 + 170 + column * 320f;
                    float y = (row - (rows - 1) / 2f) * step;
                    map[rest[i].Key] = new PointF(x, y);
                    sizes[rest[i].Key] = new SizeF(290f, Math.Min(40f, step - 7));
                }
            }
            else
            {
                map["core"] = PointF.Empty;
                map["router"] = new PointF(0, -251);
                sizes["router"] = new SizeF(264, 46);
                map["gate"] = new PointF(0, 215);
                sizes["gate"] = new SizeF(330, 44);
                map["recovery"] = new PointF(0, 267);
                sizes["recovery"] = new SizeF(330, 34);
                float columnX = wide / 2f - 19f - NodeWidth / 2f;
                var left = nodes.Where(IsLeft).OrderBy(x => { int i = Array.IndexOf(LeftOrder, x.Key); return i < 0 ? 99 : i; }).ToList();
                var right = nodes.Where(x => x.Key.StartsWith("agent:", StringComparison.Ordinal) || x.Key == "more").ToList();
                Column(map, left, -columnX);
                Column(map, right, columnX);
            }
            foreach (string key in map.Keys.ToList())
            {
                PointF custom;
                if (moved.TryGetValue(key, out custom)) map[key] = custom;
            }
            return map;
        }

        private void Column(Dictionary<string, PointF> map, List<GraphNode> column, float x)
        {
            int rows = Math.Max(8, column.Count);
            float step = Math.Min(49f, 392f / rows);
            for (int i = 0; i < column.Count; i++)
            {
                map[column[i].Key] = new PointF(x, -23.5f + (i - (column.Count - 1) / 2f) * step);
                sizes[column[i].Key] = new SizeF(NodeWidth, Math.Min(40f, step - 8f));
            }
        }

        private SizeF SizeOf(string key)
        {
            SizeF size;
            return sizes.TryGetValue(key, out size) ? size : new SizeF(NodeWidth, 40);
        }

        // Edge geometry: from the core (or the parent agent) to the facing edge of the node.
        private PointF[] EdgeOf(GraphNode node)
        {
            PointF target = anchors[node.Key];
            var size = SizeOf(node.Key);
            PointF start;
            bool childOfAgent = node.Parent != null && node.Parent != node.Key && anchors.TryGetValue(node.Parent, out start);
            PointF core = anchors["core"];
            PointF from, to;
            if (flow)
            {
                from = childOfAgent ? new PointF(anchors[node.Parent].X + SizeOf(node.Parent).Width / 2, anchors[node.Parent].Y) : new PointF(core.X + CoreR, core.Y);
                to = new PointF(target.X - size.Width / 2, target.Y);
            }
            else if (childOfAgent)
            {
                var parent = anchors[node.Parent];
                bool leftSide = target.X < 0;
                from = new PointF(parent.X + (leftSide ? 1 : -1) * SizeOf(node.Parent).Width / 2, parent.Y);
                to = new PointF(target.X + (leftSide ? 1 : -1) * size.Width / 2, target.Y);
            }
            else if (node.Key == "router") { from = new PointF(core.X, core.Y - CoreR); to = new PointF(target.X, target.Y + size.Height / 2); }
            else if (node.Key == "gate") { from = new PointF(core.X, core.Y + CoreR); to = new PointF(target.X, target.Y - size.Height / 2); }
            else if (node.Key == "recovery")
            {
                PointF gate;
                float gateY = anchors.TryGetValue("gate", out gate) ? gate.Y + SizeOf("gate").Height / 2 : core.Y + CoreR;
                from = new PointF(core.X, gateY); to = new PointF(target.X, target.Y - size.Height / 2);
            }
            else if (target.X < core.X) { from = new PointF(core.X - CoreR, core.Y); to = new PointF(target.X + size.Width / 2, target.Y); }
            else { from = new PointF(core.X + CoreR, core.Y); to = new PointF(target.X - size.Width / 2, target.Y); }
            return new[] { from, to };
        }

        private static PointF[] Curve(PointF[] edge)
        {
            float x = edge[1].X - edge[0].X, y = edge[1].Y - edge[0].Y;
            bool vertical = Math.Abs(x) < Math.Abs(y) * .2f;
            if (vertical)
                return new[] { edge[0], new PointF(edge[0].X, edge[0].Y + y * .4f), new PointF(edge[1].X, edge[1].Y - y * .4f), edge[1] };
            return new[] { edge[0], new PointF(edge[0].X + x * .48f, edge[0].Y), new PointF(edge[1].X - x * .48f, edge[1].Y), edge[1] };
        }

        private void DrawEdge(Graphics graphics, GraphNode node)
        {
            var edge = EdgeOf(node);
            edges[node.Key] = edge;
            if (node.Key == "router" || node.Key == "gate" || node.Key == "recovery") return;
            var curve = Curve(edge);
            bool emphasized = node.Active || node.Key == selected;
            if (emphasized)
                using (var glow = new Pen(Palette.With(node.Accent, 36), 6f))
                    graphics.DrawBezier(glow, curve[0], curve[1], curve[2], curve[3]);
            using (var pen = new Pen(Palette.With(node.Accent, emphasized ? 205 : 120), emphasized ? 2f : 1.3f))
                graphics.DrawBezier(pen, curve[0], curve[1], curve[2], curve[3]);
            using (var dot = new SolidBrush(Palette.With(node.Accent, emphasized ? 255 : 190)))
                graphics.FillEllipse(dot, edge[1].X - 3.5f, edge[1].Y - 3.5f, 7, 7);
        }

        private static bool PacketPosition(PointF[] edge, GraphNode node, double seconds, out PointF point)
        {
            var curve = Curve(edge);
            float t = (float)((seconds * .27 + (uint)node.Key.GetHashCode() % 73 / 73.0) % 1);
            point = PointF.Empty;
            float u = 1 - t;
            float px = u * u * u * curve[0].X + 3 * u * u * t * curve[1].X + 3 * u * t * t * curve[2].X + t * t * t * curve[3].X;
            float py = u * u * u * curve[0].Y + 3 * u * u * t * curve[1].Y + 3 * u * t * t * curve[2].Y + t * t * t * curve[3].Y;
            point = new PointF(px, py);
            return true;
        }

        private void DrawMotion(Graphics graphics)
        {
            double seconds = time.Elapsed.TotalSeconds;
            PrepareWorld(graphics);
            var point = anchors["core"];
            float radius = CoreR;
            float angle = (float)(seconds * 40 % 360);
            DrawRing(graphics, point, radius - 12, Palette.Cyan, angle, 52, 3.2f);
            DrawRing(graphics, point, radius - 25, Palette.Violet, -angle * 1.3f, 70, 3.0f);
            if (!lowResource)
            {
                float progress = (float)(seconds % 2.8 / 2.8);
                using (var pulse = new Pen(Palette.With(Palette.Cyan, (int)(120 * (1 - progress))), 1.6f))
                    graphics.DrawEllipse(pulse, Circle(point, radius + progress * 34));
            }
            foreach (var node in nodes)
            {
                PointF[] edge;
                if (node.Key != "core" && node.Active && edges.TryGetValue(node.Key, out edge)) DrawPacket(graphics, edge, node, seconds);
            }
            graphics.ResetTransform();
        }

        private void DrawGrid(Graphics graphics)
        {
            using (var brush = new SolidBrush(Color.FromArgb(30, 48, 66)))
            {
                int step = Math.Max(14, UiScale.Px(20));
                for (int y = step / 2; y < Height; y += step)
                    for (int x = step / 2; x < Width; x += step)
                        graphics.FillRectangle(brush, x, y, 1, 1);
            }
        }

        private static void DrawPacket(Graphics graphics, PointF[] edge, GraphNode node, double seconds)
        {
            PointF point;
            if (!PacketPosition(edge, node, seconds, out point)) return;
            using (var halo = new SolidBrush(Palette.With(node.Accent, 40)))
            using (var glow = new SolidBrush(Palette.With(node.Accent, 90)))
            using (var packet = new SolidBrush(Color.White))
            {
                graphics.FillEllipse(halo, point.X - 11, point.Y - 11, 22, 22);
                graphics.FillEllipse(glow, point.X - 6.5f, point.Y - 6.5f, 13, 13);
                graphics.FillEllipse(packet, point.X - 2.8f, point.Y - 2.8f, 5.6f, 5.6f);
            }
        }

        private void DrawCore(Graphics graphics, PointF point)
        {
            var core = nodes.FirstOrDefault(x => x.Key == "core");
            float radius = CoreR;
            hits["core"] = Circle(point, radius);
            if (!lowResource)
                for (int index = 6; index > 0; index--)
                    using (var glow = new SolidBrush(Palette.With(Palette.Cyan, 5)))
                        graphics.FillEllipse(glow, Circle(point, radius + index * 11));
            using (var outer = new SolidBrush(Color.FromArgb(9, 26, 38)))
            using (var inner = new SolidBrush(Color.FromArgb(11, 38, 52)))
            using (var border = new Pen(Palette.With(Palette.Cyan, 215), 1.8f))
            using (var innerBorder = new Pen(Palette.With(Palette.Cyan, 130), 1.2f))
            {
                graphics.FillEllipse(outer, Circle(point, radius));
                graphics.DrawEllipse(border, Circle(point, radius));
                graphics.FillEllipse(inner, Circle(point, radius * .70f));
                graphics.DrawEllipse(innerBorder, Circle(point, radius * .70f));
            }
            if (!clock.Enabled)
            {
                DrawRing(graphics, point, radius - 12, Palette.Cyan, 20, 52, 3.2f);
                DrawRing(graphics, point, radius - 25, Palette.Violet, 200, 70, 3.0f);
            }
            float s = radius / CoreRadius;
            TextAt(graphics, "EOS CORE", coreCaption, Palette.Muted, point.X, point.Y - 46 * s, 160);
            TextAt(graphics, "CEO", coreBig, Palette.Cyan, point.X, point.Y - 3 * s, 190);
            TextAt(graphics, "CHIEF ARCHITECT", coreSmall, Palette.Text, point.X, point.Y + 44 * s, 170);
            TextAt(graphics, core == null ? "UNKNOWN" : core.Status, coreSmall,
                core == null ? Palette.Muted : Palette.Status(core.Status), point.X, point.Y + 62 * s, 170);
        }

        private static void DrawRing(Graphics graphics, PointF point, float radius, Color color, float angle, float sweep, float width)
        {
            for (int pass = 0; pass < 2; pass++)
                using (var pen = new Pen(pass == 0 ? Palette.With(color, 48) : color, pass == 0 ? width * 2.6f : width))
                {
                    pen.StartCap = LineCap.Round;
                    pen.EndCap = LineCap.Round;
                    graphics.DrawArc(pen, Circle(point, radius), angle, sweep);
                    graphics.DrawArc(pen, Circle(point, radius), angle + 180, sweep * .62f);
                }
        }

        private void DrawNode(Graphics graphics, GraphNode node)
        {
            PointF point = anchors[node.Key];
            var size = SizeOf(node.Key);
            bool emphasized = node.Active || node.Key == selected;
            var bounds = new RectangleF(point.X - size.Width / 2, point.Y - size.Height / 2, size.Width, size.Height);
            hits[node.Key] = bounds;
            bool gate = node.Key == "gate";
            Color accent = gate ? Palette.Green : node.Accent;
            using (var path = Rounded(bounds, 6))
            {
                if (emphasized)
                    using (var glow = new Pen(Palette.With(accent, 40), 5f))
                        graphics.DrawPath(glow, path);
                using (var fill = new LinearGradientBrush(bounds, gate ? Color.FromArgb(13, 41, 36) : Color.FromArgb(17, 38, 56),
                    gate ? Color.FromArgb(10, 31, 28) : Color.FromArgb(11, 26, 41), 90f))
                using (var pen = new Pen(Palette.With(accent, emphasized ? 240 : 150), emphasized ? 1.8f : 1.2f))
                {
                    graphics.FillPath(fill, path);
                    graphics.DrawPath(pen, path);
                }
            }
            if (node.Key != "router" && node.Key != "gate" && node.Key != "recovery")
                using (var dot = new SolidBrush(node.Active ? Palette.Cyan : Palette.With(accent, 170)))
                    graphics.FillEllipse(dot, bounds.Left + 11, point.Y - 3, 6, 6);
            bool tall = size.Height >= 36;
            string sub = node.Key == "router" ? "TASK · RISK · PROJECT" : gate && node.Status == "UNKNOWN" ? "VERIFY · REVIEW · PROVE"
                : node.Key == "recovery" ? null : node.Status;
            Color subTone = node.Key == "router" ? Palette.Green : gate && node.Status == "UNKNOWN" ? Palette.Muted : Palette.Status(node.Status);
            if (sub == null)
                TextAt(graphics, node.Name, nodeTitle, Palette.Text, point.X, point.Y, size.Width - 30);
            else
            {
                float lift = tall ? 7.5f : 6.5f;
                TextAt(graphics, node.Name, nodeTitle, gate ? Palette.Green : Palette.Text, point.X, point.Y - lift, size.Width - 40);
                TextAt(graphics, sub, nodeStatus, subTone, point.X, point.Y + lift + 1f, size.Width - 40);
            }
        }

        private static GraphicsPath Rounded(RectangleF rectangle, float radius)
        {
            float diameter = radius * 2;
            var path = new GraphicsPath();
            path.AddArc(rectangle.Left, rectangle.Top, diameter, diameter, 180, 90);
            path.AddArc(rectangle.Right - diameter, rectangle.Top, diameter, diameter, 270, 90);
            path.AddArc(rectangle.Right - diameter, rectangle.Bottom - diameter, diameter, diameter, 0, 90);
            path.AddArc(rectangle.Left, rectangle.Bottom - diameter, diameter, diameter, 90, 90);
            path.CloseFigure();
            return path;
        }

        private static readonly Dictionary<string, Font> WorldFonts = new Dictionary<string, Font>();

        private static Font WorldFont(Font font, float factor)
        {
            string key = font.FontFamily.Name + "|" + font.Size.ToString("0.###") + "|" + (int)font.Style + "|" + factor.ToString("0.####");
            Font cached;
            if (!WorldFonts.TryGetValue(key, out cached))
            {
                if (WorldFonts.Count > 32) { foreach (var old in WorldFonts.Values) old.Dispose(); WorldFonts.Clear(); }
                cached = WorldFonts[key] = new Font(font.FontFamily, font.Size * factor, font.Style);
            }
            return cached;
        }

        private static void TextAt(Graphics graphics, string value, Font font, Color color, float x, float y, float width)
        {
            var world = WorldFont(font, UiScale.WorldFont(graphics));
            using (var brush = new SolidBrush(color))
            using (var style = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center,
                Trimming = StringTrimming.EllipsisCharacter, FormatFlags = StringFormatFlags.NoWrap })
                graphics.DrawString(value, world, brush, new RectangleF(x - width / 2, y - 24, width, 48), style);
        }

        private static RectangleF Circle(PointF point, float radius)
        {
            return new RectangleF(point.X - radius, point.Y - radius, radius * 2, radius * 2);
        }

        protected override void OnMouseDown(MouseEventArgs args)
        {
            base.OnMouseDown(args);
            Focus();
            last = mouseDown = args.Location;
            var point = World(args.Location);
            dragging = args.Button == MouseButtons.Left
                ? hits.LastOrDefault(x => x.Value.Contains(point)).Key : null;
            if (args.Button == MouseButtons.Left || args.Button == MouseButtons.Middle) Capture = true;
            if (dragging != null && Selected != null) Selected(dragging);
            else if (args.Button == MouseButtons.Left && Selected != null)
            {
                foreach (var node in nodes.Where(x => x.Key != "core"))
                {
                    PointF[] edge;
                    if (!edges.TryGetValue(node.Key, out edge)) continue;
                    var curve = Curve(edge);
                    using (var path = new GraphicsPath())
                    using (var outline = new Pen(Color.Black, 12))
                    {
                        path.AddBezier(curve[0], curve[1], curve[2], curve[3]);
                        if (path.IsOutlineVisible(point, outline)) { Selected(node.Key); break; }
                    }
                }
            }
        }

        protected override void OnMouseMove(MouseEventArgs args)
        {
            base.OnMouseMove(args);
            if (!Capture) return;
            if (dragging == null)
            {
                pan.X += args.X - last.X;
                pan.Y += args.Y - last.Y;
            }
            else if (Math.Abs(args.X - mouseDown.X) + Math.Abs(args.Y - mouseDown.Y) > 4)
                moved[dragging] = World(args.Location);
            last = args.Location;
            RedrawScene();
        }

        protected override void OnMouseUp(MouseEventArgs args)
        {
            base.OnMouseUp(args);
            Capture = false;
            dragging = null;
        }

        protected override void OnMouseWheel(MouseEventArgs args)
        {
            base.OnMouseWheel(args);
            if ((ModifierKeys & Keys.Control) != 0) { Zoom(args.Delta > 0 ? 1.14f : 1 / 1.14f); return; }
            // Plain wheel scrolls the page; the topology only zooms with Ctrl held.
            var host = Parent == null ? null : Parent.Parent as ScrollableControl;
            if (host != null)
                host.AutoScrollPosition = new Point(-host.AutoScrollPosition.X, -host.AutoScrollPosition.Y - args.Delta);
        }

        protected override bool IsInputKey(Keys keyData)
        {
            return keyData == Keys.Left || keyData == Keys.Right || keyData == Keys.Up || keyData == Keys.Down
                || base.IsInputKey(keyData);
        }

        protected override void OnKeyDown(KeyEventArgs args)
        {
            if (args.KeyCode == Keys.Left) pan.X -= 22;
            else if (args.KeyCode == Keys.Right) pan.X += 22;
            else if (args.KeyCode == Keys.Up) pan.Y -= 22;
            else if (args.KeyCode == Keys.Down) pan.Y += 22;
            else { base.OnKeyDown(args); return; }
            args.Handled = true;
            RedrawScene();
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                clock.Dispose();
                if (background != null) background.Dispose();
            }
            base.Dispose(disposing);
        }
    }

    internal sealed class Radar : Control
    {
        private List<Observation> observations = new List<Observation>();
        private int allow, ask, deny;
        private string caption = "";

        internal Radar()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer |
                ControlStyles.ResizeRedraw | ControlStyles.UserPaint, true);
            BackColor = Palette.Panel;
            AccessibleName = "Security event radar";
        }

        internal void Update(List<Observation> events, int allowed, int asked, int denied, string text)
        {
            observations = events;
            allow = allowed; ask = asked; deny = denied; caption = text;
            AccessibleName = "Security event radar. " + text;
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            base.OnPaint(args);
            var graphics = args.Graphics;
            graphics.Clear(BackColor);
            graphics.SmoothingMode = SmoothingMode.AntiAlias;
            int footer = Palette.Body.Height * 2 + UiScale.Px(10);
            float radius = Math.Max(2, Math.Min(Width / 2f - 4, (Height - footer) / 2f - 2));
            float x = Width / 2f, y = radius + 2;
            using (var fill = new SolidBrush(Color.FromArgb(8, 27, 25)))
            using (var tick = new Pen(Palette.With(Palette.Green, 80)))
            using (var rim = new Pen(Palette.With(Palette.Green, 150), 1.4f))
            {
                graphics.FillEllipse(fill, x - radius, y - radius, radius * 2, radius * 2);
                graphics.DrawEllipse(rim, x - radius, y - radius, radius * 2, radius * 2);
                for (int index = 1; index <= 2; index++)
                {
                    float r = radius * index / 3;
                    graphics.DrawEllipse(tick, x - r, y - r, 2 * r, 2 * r);
                }
                graphics.DrawLine(tick, x - radius, y, x + radius, y);
                graphics.DrawLine(tick, x, y - radius, x, y + radius);
                using (var sweep = new SolidBrush(Palette.With(Palette.Green, 46)))
                    graphics.FillPie(sweep, x - radius, y - radius, radius * 2, radius * 2, 8, 58);
                using (var edge = new Pen(Palette.With(Palette.Green, 190), 1.4f))
                    graphics.DrawLine(edge, x, y, x + (float)Math.Cos(8 * Math.PI / 180) * radius, y + (float)Math.Sin(8 * Math.PI / 180) * radius);
            }
            var recent = observations.Reverse<Observation>().Take(30).ToArray();
            for (int i = 0; i < recent.Length; i++)
            {
                var status = recent[i].Verdict.Length > 0 ? recent[i].Verdict : recent[i].Status;
                double angle = (uint)recent[i].Id.GetHashCode() % 360 * Math.PI / 180;
                float r = radius * ((i % 3) + 1) / 4;
                float dot = UiScale.Px(3);
                using (var signal = new SolidBrush(Palette.Status(status)))
                    graphics.FillEllipse(signal, x + (float)Math.Cos(angle) * r - dot, y + (float)Math.Sin(angle) * r - dot, dot * 2, dot * 2);
            }
            var flags = TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.EndEllipsis | TextFormatFlags.VerticalCenter;
            int top = (int)(y + radius) + UiScale.Px(6);
            if (observations.Count == 0)
            {
                TextRenderer.DrawText(graphics, caption, Palette.Small, new Rectangle(0, top, Width, Height - top), Palette.Muted,
                    flags | TextFormatFlags.HorizontalCenter | TextFormatFlags.WordBreak);
                return;
            }
            int third = Width / 3;
            string[] labels = { "ALLOW " + allow, "ASK " + ask, "DENY " + deny };
            Color[] tones = { Palette.Green, Palette.Amber, Palette.Red };
            for (int i = 0; i < 3; i++)
                TextRenderer.DrawText(graphics, labels[i], Palette.Label, new Rectangle(i * third, top, third, Palette.Body.Height + UiScale.Px(4)),
                    tones[i], flags | TextFormatFlags.HorizontalCenter);
        }
    }
}
