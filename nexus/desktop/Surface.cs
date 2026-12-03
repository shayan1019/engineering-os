using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Linq;
using System.Windows.Forms;

namespace Eos.Nexus
{
    // The form's whole client area is covered by child windows, so Windows asks THEM what is under the
    // cursor and never reaches the form's own caption and border logic. Returning HTTRANSPARENT for the
    // parts that belong to the frame hands the decision back to the form (drag, resize, snap, double-click).
    internal static class FramePassThrough
    {
        internal const int HitTest = 0x84;
        internal static readonly IntPtr Transparent = (IntPtr)(-1);

        internal static Point Screen(IntPtr lParam)
        {
            long packed = lParam.ToInt64();
            return new Point((short)(packed & 0xFFFF), (short)((packed >> 16) & 0xFFFF));
        }
    }

    internal sealed class HitPanel : Panel
    {
        internal Func<Point, bool> PassThrough;

        protected override void WndProc(ref Message message)
        {
            if (message.Msg == FramePassThrough.HitTest && PassThrough != null && PassThrough(FramePassThrough.Screen(message.LParam)))
            {
                message.Result = FramePassThrough.Transparent;
                return;
            }
            base.WndProc(ref message);
        }
    }

    // Rounded glass panel with a coloured caption; the single child fills the content area.
    internal sealed class GlassCard : Panel
    {
        internal string Title = "";
        internal Color Accent = Palette.Cyan;

        internal GlassCard()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw, true);
            BackColor = Palette.Obsidian;
        }

        internal Rectangle Content
        {
            get
            {
                int pad = UiScale.Px(14), top = UiScale.Px(36), bottom = UiScale.Px(10);
                return new Rectangle(pad, top, Math.Max(0, Width - pad * 2), Math.Max(0, Height - top - bottom));
            }
        }

        protected override void OnLayout(LayoutEventArgs args)
        {
            base.OnLayout(args);
            foreach (Control child in Controls) child.Bounds = Content;
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(Parent != null ? Parent.BackColor : Palette.Obsidian);
            Shape.Panel(g, ClientRectangle, Palette.Panel, Palette.With(Accent, 70), Shape.Radius);
            using (var bar = new SolidBrush(Palette.With(Accent, 200)))
                g.FillRectangle(bar, UiScale.Px(14), UiScale.Px(12), UiScale.Px(3), UiScale.Px(14));
            TextRenderer.DrawText(g, Title, Palette.Label, new Rectangle(UiScale.Px(24), UiScale.Px(6), Math.Max(0, Width - UiScale.Px(34)), UiScale.Px(26)),
                Accent, TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis | TextFormatFlags.Left);
        }
    }

    // Custom title bar: replaces the stock Windows caption entirely.
    internal sealed class TitleBar : Control
    {
        internal const int Close = 0, Maximize = 1, Minimize = 2, Fullscreen = 3;
        private int hot = -1;
        private bool maximized, fullscreen;
        internal event Action<int> Pressed;
        internal Func<Point, bool> PassThrough;

        protected override void WndProc(ref Message message)
        {
            if (message.Msg == FramePassThrough.HitTest && PassThrough != null && PassThrough(FramePassThrough.Screen(message.LParam)))
            {
                message.Result = FramePassThrough.Transparent;
                return;
            }
            base.WndProc(ref message);
        }

        internal TitleBar()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw, true);
            BackColor = Color.FromArgb(5, 9, 17);
            Cursor = Cursors.Default;
            AccessibleName = "Window controls";
        }

        internal void SetState(bool isMaximized, bool isFullscreen)
        {
            if (maximized == isMaximized && fullscreen == isFullscreen) return;
            maximized = isMaximized;
            fullscreen = isFullscreen;
            Invalidate();
        }

        private Rectangle ButtonBounds(int kind)
        {
            int w = UiScale.Px(46);
            int slot = kind == Close ? 0 : kind == Maximize ? 1 : kind == Minimize ? 2 : 3;
            return new Rectangle(Width - w * (slot + 1), 0, w, Height);
        }

        internal bool OverButton(Point point)
        {
            return Enumerable.Range(0, 4).Any(k => ButtonBounds(k).Contains(point));
        }

        private int Hit(Point point)
        {
            for (int k = 0; k < 4; k++) if (ButtonBounds(k).Contains(point)) return k;
            return -1;
        }

        protected override void OnMouseMove(MouseEventArgs e) { int h = Hit(e.Location); if (h != hot) { hot = h; Invalidate(); } base.OnMouseMove(e); }
        protected override void OnMouseLeave(EventArgs e) { hot = -1; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnMouseClick(MouseEventArgs e)
        {
            int h = Hit(e.Location);
            if (h >= 0 && e.Button == MouseButtons.Left && Pressed != null) Pressed(h);
            base.OnMouseClick(e);
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(BackColor);
            using (var line = new Pen(Palette.With(Palette.Edge, 160)))
                g.DrawLine(line, 0, Height - 1, Width, Height - 1);
            int icon = UiScale.Px(18);
            var logo = new Rectangle(UiScale.Px(14), (Height - icon) / 2, icon, icon);
            g.SmoothingMode = SmoothingMode.AntiAlias;
            using (var path = Shape.Round(logo, UiScale.Px(4)))
            using (var fill = new LinearGradientBrush(logo, Palette.Cyan, Palette.Violet, 45f))
                g.FillPath(fill, path);
            TextRenderer.DrawText(g, "E", Palette.Small, logo, Palette.Obsidian,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding);
            TextRenderer.DrawText(g, "EOS NEXUS", Palette.Label, new Rectangle(logo.Right + UiScale.Px(10), 0, UiScale.Px(300), Height),
                Palette.Text, TextFormatFlags.VerticalCenter | TextFormatFlags.NoPadding);
            for (int kind = 0; kind < 4; kind++)
            {
                var b = ButtonBounds(kind);
                if (hot == kind)
                    using (var fill = new SolidBrush(kind == Close ? Color.FromArgb(196, 43, 58) : Color.FromArgb(26, 46, 64)))
                        g.FillRectangle(fill, b);
                var tone = hot == kind && kind == Close ? Color.White : hot == kind ? Palette.Cyan : Palette.Muted;
                float cx = b.Left + b.Width / 2f, cy = b.Top + b.Height / 2f, s = UiScale.Px(5);
                using (var pen = new Pen(tone, 1.4f) { LineJoin = LineJoin.Miter })
                {
                    if (kind == Close)
                    {
                        g.DrawLine(pen, cx - s, cy - s, cx + s, cy + s);
                        g.DrawLine(pen, cx - s, cy + s, cx + s, cy - s);
                    }
                    else if (kind == Minimize) g.DrawLine(pen, cx - s, cy + s / 2, cx + s, cy + s / 2);
                    else if (kind == Maximize)
                    {
                        if (maximized)
                        {
                            g.DrawRectangle(pen, cx - s, cy - s + 2, s * 2 - 2, s * 2 - 2);
                            g.DrawLines(pen, new[] { new PointF(cx - s + 2, cy - s + 2), new PointF(cx - s + 2, cy - s),
                                new PointF(cx + s, cy - s), new PointF(cx + s, cy + s - 2), new PointF(cx + s - 2, cy + s - 2) });
                        }
                        else g.DrawRectangle(pen, cx - s, cy - s, s * 2, s * 2);
                    }
                    else
                    {
                        float a = s * .45f;
                        g.DrawLines(pen, new[] { new PointF(cx - s, cy - a), new PointF(cx - s, cy - s), new PointF(cx - a, cy - s) });
                        g.DrawLines(pen, new[] { new PointF(cx + a, cy - s), new PointF(cx + s, cy - s), new PointF(cx + s, cy - a) });
                        g.DrawLines(pen, new[] { new PointF(cx - s, cy + a), new PointF(cx - s, cy + s), new PointF(cx - a, cy + s) });
                        g.DrawLines(pen, new[] { new PointF(cx + a, cy + s), new PointF(cx + s, cy + s), new PointF(cx + s, cy + a) });
                    }
                }
            }
            g.SmoothingMode = SmoothingMode.Default;
        }
    }

    // Horizontal drag handle that resizes the panel above it.
    internal sealed class Grip : Control
    {
        private int startY;
        private bool dragging;
        internal event Action<int> Dragged;

        internal Grip()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw, true);
            Cursor = Cursors.SizeNS;
            BackColor = Palette.Obsidian;
            AccessibleName = "Resize panel";
        }

        protected override void OnMouseDown(MouseEventArgs e) { dragging = e.Button == MouseButtons.Left; startY = e.Y; Capture = dragging; Invalidate(); base.OnMouseDown(e); }
        protected override void OnMouseUp(MouseEventArgs e) { dragging = false; Capture = false; Invalidate(); base.OnMouseUp(e); }
        protected override void OnMouseMove(MouseEventArgs e)
        {
            if (dragging && Dragged != null && e.Y != startY) { int dy = e.Y - startY; Dragged(dy); }
            base.OnMouseMove(e);
        }
        protected override void OnMouseEnter(EventArgs e) { Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { Invalidate(); base.OnMouseLeave(e); }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(BackColor);
            bool active = dragging || ClientRectangle.Contains(PointToClient(Cursor.Position));
            using (var brush = new SolidBrush(active ? Palette.Cyan : Palette.With(Palette.Muted, 110)))
                for (int i = -2; i <= 2; i++)
                    g.FillRectangle(brush, Width / 2 + i * UiScale.Px(9) - 1, Height / 2 - 1, UiScale.Px(4), 2);
        }
    }

    // CPU / MEMORY / RENDER / ENGINE tile of the runtime performance row.
    internal sealed class PerfCard : Control
    {
        private string caption = "", value = "—", sub = "";
        private Color tone = Palette.Cyan;

        internal PerfCard()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw, true);
            BackColor = Palette.Obsidian;
        }

        internal void Set(string nextCaption, string nextValue, string nextSub, Color nextTone)
        {
            if (caption == nextCaption && value == nextValue && sub == nextSub && tone == nextTone) return;
            caption = nextCaption; value = nextValue; sub = nextSub; tone = nextTone;
            AccessibleName = caption + " " + value + " " + sub;
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(Parent != null ? Parent.BackColor : Palette.Obsidian);
            Shape.Panel(g, ClientRectangle, Palette.Panel, Palette.Edge, Shape.Radius);
            int pad = UiScale.Px(14);
            var flags = TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.EndEllipsis | TextFormatFlags.Left;
            TextRenderer.DrawText(g, caption, Palette.Small, new Rectangle(pad, UiScale.Px(9), Width - pad * 2, Palette.Small.Height), Palette.Muted, flags);
            int subWidth = Math.Min(Width / 2, TextRenderer.MeasureText(g, sub, Palette.Small, Size.Empty, TextFormatFlags.NoPadding).Width + 2);
            TextRenderer.DrawText(g, sub, Palette.Small, new Rectangle(Width - pad - subWidth, Height - pad - Palette.Small.Height + UiScale.Px(2), subWidth, Palette.Small.Height),
                Palette.Muted, flags | TextFormatFlags.Right);
            TextRenderer.DrawText(g, value, Palette.Big, new Rectangle(pad, Height - pad - Palette.Big.Height + UiScale.Px(4), Math.Max(0, Width - pad * 2 - subWidth), Palette.Big.Height),
                tone, flags | TextFormatFlags.VerticalCenter);
        }
    }

    // Scrollable, custom-drawn "label ........ VALUE" list used by the ledger, gate, promotion and discipline panels.
    internal sealed class LedgerList : Control
    {
        private sealed class Row
        {
            internal int Kind;   // 0 heading, 1 row, 2 plain text, 3 gap
            internal string Label = "", Value = "";
            internal Color Tone = Palette.Muted;
            internal int Y, Height, ValueLines = 1;
            internal bool Wrapped;
        }

        private readonly List<Row> rows = new List<Row>();
        private string raw = "";
        private int offset, totalHeight, laidOutWidth = -1;

        internal LedgerList()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw, true);
            BackColor = Palette.Panel;
            TabStop = false;
        }

        internal string RawText { get { return raw; } }

        internal void SetText(string text)
        {
            text = text ?? "";
            if (text == raw) return;
            raw = text;
            rows.Clear();
            foreach (string line in text.Replace("\r", "").Split('\n'))
            {
                if (line.Trim().Length == 0) { if (rows.Count > 0 && rows[rows.Count - 1].Kind != 3) rows.Add(new Row { Kind = 3 }); continue; }
                bool indented = line.StartsWith("  ", StringComparison.Ordinal);
                string content = line.Trim();
                if (!indented && line.StartsWith("  ", StringComparison.Ordinal) == false && content.Length > 0 && !HasGap(content))
                {
                    rows.Add(new Row { Kind = rows.Count == 0 ? 2 : 0, Label = content,
                        Tone = rows.Count == 0 ? Palette.Muted : Palette.Cyan });
                    continue;
                }
                int gap = content.IndexOf("  ", StringComparison.Ordinal);
                var row = new Row { Kind = 1 };
                if (gap > 0) { row.Label = content.Substring(0, gap).Trim(); row.Value = content.Substring(gap).Trim(); }
                else row.Label = content;
                row.Tone = ToneOf(row.Value);
                rows.Add(row);
            }
            laidOutWidth = -1;
            AccessibleName = Text;
            Invalidate();
        }

        private static bool HasGap(string content) { return content.IndexOf("  ", StringComparison.Ordinal) > 0; }

        private static Color ToneOf(string value)
        {
            foreach (string token in value.Split(new[] { ' ', '·', ':', '(', ')', ',' }, StringSplitOptions.RemoveEmptyEntries))
            {
                var tone = Palette.Status(token.ToUpperInvariant());
                if (tone != Palette.Muted) return tone;
            }
            return Palette.Muted;
        }

        private void Measure(Graphics g)
        {
            if (laidOutWidth == Width) return;
            laidOutWidth = Width;
            int pad = UiScale.Px(4), gutter = UiScale.Px(12), y = 0;
            int line = Palette.Body.Height + UiScale.Px(7);
            var flags = TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding;
            foreach (var row in rows)
            {
                row.Y = y;
                if (row.Kind == 3) { row.Height = UiScale.Px(6); y += row.Height; continue; }
                row.Wrapped = false;
                row.ValueLines = 1;
                row.Height = line;
                if (row.Kind == 0) row.Height = line + UiScale.Px(4);
                if (row.Kind == 2)
                {
                    int h = TextRenderer.MeasureText(g, row.Label, Palette.Small, new Size(Math.Max(10, Width - gutter - pad * 2), 0), flags | TextFormatFlags.WordBreak).Height;
                    row.Height = h + UiScale.Px(6);
                }
                if (row.Kind == 1 && row.Value.Length > 0)
                {
                    int available = Width - gutter - pad * 2;
                    int labelWidth = TextRenderer.MeasureText(g, row.Label, Palette.Body, Size.Empty, flags).Width;
                    int valueWidth = TextRenderer.MeasureText(g, row.Value, Palette.Small, Size.Empty, flags).Width;
                    if (labelWidth + valueWidth + UiScale.Px(14) > available)
                    {
                        row.Wrapped = true;
                        int h = TextRenderer.MeasureText(g, row.Value, Palette.Small, new Size(Math.Max(10, available - UiScale.Px(10)), 0), flags | TextFormatFlags.WordBreak).Height;
                        row.Height = line + h + UiScale.Px(4);
                    }
                }
                y += row.Height;
            }
            totalHeight = y;
            offset = Math.Max(0, Math.Min(offset, Math.Max(0, totalHeight - Height)));
        }

        protected override void OnMouseWheel(MouseEventArgs e)
        {
            base.OnMouseWheel(e);
            int next = Math.Max(0, Math.Min(Math.Max(0, totalHeight - Height), offset - Math.Sign(e.Delta) * UiScale.Px(40)));
            if (next != offset) { offset = next; Invalidate(); }
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(BackColor);
            Measure(g);
            int pad = UiScale.Px(4), gutter = UiScale.Px(12);
            int right = Width - gutter;
            var flags = TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.EndEllipsis | TextFormatFlags.Left | TextFormatFlags.VerticalCenter;
            int line = Palette.Body.Height + UiScale.Px(7);
            foreach (var row in rows)
            {
                int y = row.Y - offset;
                if (y + row.Height < 0 || y > Height || row.Kind == 3) continue;
                if (row.Kind == 0)
                {
                    TextRenderer.DrawText(g, row.Label, Palette.Label, new Rectangle(pad, y + UiScale.Px(3), right - pad, line), row.Tone, flags);
                    continue;
                }
                if (row.Kind == 2)
                {
                    TextRenderer.DrawText(g, row.Label, Palette.Small, new Rectangle(pad, y, right - pad, row.Height), row.Tone,
                        TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.WordBreak | TextFormatFlags.Left);
                    continue;
                }
                var labelBox = new Rectangle(pad, y, right - pad, line);
                if (!row.Wrapped && row.Value.Length > 0)
                {
                    int valueWidth = TextRenderer.MeasureText(g, row.Value, Palette.Small, Size.Empty, TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding).Width;
                    TextRenderer.DrawText(g, row.Value, Palette.Small, new Rectangle(right - valueWidth - 1, y, valueWidth + 2, line), row.Tone,
                        TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.Right | TextFormatFlags.VerticalCenter);
                    labelBox.Width = right - pad - valueWidth - UiScale.Px(10);
                }
                TextRenderer.DrawText(g, row.Label, Palette.Body, labelBox, Palette.Text, flags);
                if (row.Wrapped)
                    TextRenderer.DrawText(g, row.Value, Palette.Small, new Rectangle(pad + UiScale.Px(10), y + line - UiScale.Px(2), right - pad - UiScale.Px(10), row.Height - line),
                        row.Tone, TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.WordBreak | TextFormatFlags.Left);
                using (var rule = new Pen(Palette.With(Palette.Edge, 130)))
                    g.DrawLine(rule, pad, y + row.Height - 1, right, y + row.Height - 1);
            }
            if (totalHeight > Height)
            {
                int track = Height - 4, thumb = Math.Max(UiScale.Px(24), track * Height / Math.Max(1, totalHeight));
                int top = 2 + (track - thumb) * offset / Math.Max(1, totalHeight - Height);
                using (var brush = new SolidBrush(Palette.With(Palette.Cyan, 90)))
                using (var path = Shape.Round(new Rectangle(Width - UiScale.Px(6), top, UiScale.Px(4), thumb), UiScale.Px(2)))
                {
                    g.SmoothingMode = SmoothingMode.AntiAlias;
                    g.FillPath(brush, path);
                    g.SmoothingMode = SmoothingMode.Default;
                }
            }
        }
    }
}

namespace Eos.Nexus
{
    // Inspector strip: selected node summary on the left, the detail tabs on the right.
    internal sealed class StripBar : Panel
    {
        private string title = "", detail = "";
        private Color accent = Palette.Cyan;

        internal StripBar()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw, true);
            BackColor = Palette.Obsidian;
        }

        internal void Set(string nextTitle, string nextDetail, Color nextAccent)
        {
            if (title == nextTitle && detail == nextDetail && accent == nextAccent) return;
            title = nextTitle; detail = nextDetail; accent = nextAccent;
            AccessibleName = nextTitle + ". " + nextDetail;
            Invalidate();
        }

        private bool TwoRows { get { return Height > UiScale.Px(70); } }

        protected override void OnLayout(LayoutEventArgs args)
        {
            base.OnLayout(args);
            int x = Width - UiScale.Px(10), rowH = TwoRows ? Height / 2 : Height;
            var buttons = Controls.OfType<Button>().ToList();
            if (TwoRows)
            {
                int left = UiScale.Px(12);
                foreach (var button in buttons)
                {
                    button.Location = new Point(left, rowH + (rowH - button.Height) / 2);
                    left += button.Width + UiScale.Px(6);
                }
                return;
            }
            for (int i = buttons.Count - 1; i >= 0; i--)
            {
                x -= buttons[i].Width;
                buttons[i].Location = new Point(x, (Height - buttons[i].Height) / 2);
                x -= UiScale.Px(6);
            }
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(Parent != null ? Parent.BackColor : Palette.Obsidian);
            Shape.Panel(g, ClientRectangle, Palette.Panel, Palette.With(accent, 90), Shape.Radius);
            int rowH = TwoRows ? Height / 2 : Height;
            int left = UiScale.Px(16);
            int buttonsLeft = Width;
            if (!TwoRows)
            {
                var buttons = Controls.OfType<Button>().ToList();
                if (buttons.Count > 0) buttonsLeft = buttons.Min(b => b.Left) - UiScale.Px(12);
            }
            var flags = TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.EndEllipsis | TextFormatFlags.VerticalCenter | TextFormatFlags.Left;
            int titleWidth = Math.Min(TextRenderer.MeasureText(g, title, Palette.Label, Size.Empty, TextFormatFlags.NoPadding).Width + UiScale.Px(18),
                Math.Max(UiScale.Px(120), (buttonsLeft - left) / 2));
            TextRenderer.DrawText(g, title, Palette.Label, new Rectangle(left, 0, titleWidth, rowH), accent, flags);
            TextRenderer.DrawText(g, detail, Palette.Small, new Rectangle(left + titleWidth, 0, Math.Max(0, buttonsLeft - left - titleWidth), rowH), Palette.Muted, flags);
        }
    }
}
