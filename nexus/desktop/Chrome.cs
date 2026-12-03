using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Linq;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace Eos.Nexus
{
    // Custom-painted controls that replace the stock Windows look with the approved design language:
    // obsidian panels, hairline cyan/violet edges, rounded corners, uppercase captions.
    internal static class Shape
    {
        internal static GraphicsPath Round(Rectangle bounds, int radius)
        {
            var path = new GraphicsPath();
            int d = Math.Max(1, Math.Min(radius * 2, Math.Min(bounds.Width, bounds.Height)));
            path.AddArc(bounds.Left, bounds.Top, d, d, 180, 90);
            path.AddArc(bounds.Right - d, bounds.Top, d, d, 270, 90);
            path.AddArc(bounds.Right - d, bounds.Bottom - d, d, d, 0, 90);
            path.AddArc(bounds.Left, bounds.Bottom - d, d, d, 90, 90);
            path.CloseFigure();
            return path;
        }

        internal static void Panel(Graphics g, Rectangle bounds, Color fill, Color edge, int radius, float width = 1f)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            var inner = new Rectangle(bounds.Left, bounds.Top, bounds.Width - 1, bounds.Height - 1);
            using (var path = Round(inner, radius))
            {
                using (var brush = new SolidBrush(fill)) g.FillPath(brush, path);
                using (var pen = new Pen(edge, width)) g.DrawPath(pen, path);
            }
            g.SmoothingMode = SmoothingMode.Default;
        }

        internal static int Radius { get { return UiScale.Px(6); } }
    }

    internal sealed class NexusButton : Button
    {
        private bool hover, pressed;

        internal NexusButton()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw, true);
            FlatStyle = FlatStyle.Flat;
            FlatAppearance.BorderSize = 0;
            Cursor = Cursors.Hand;
        }

        protected override void OnMouseEnter(EventArgs e) { hover = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { hover = pressed = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnMouseDown(MouseEventArgs e) { pressed = true; Invalidate(); base.OnMouseDown(e); }
        protected override void OnMouseUp(MouseEventArgs e) { pressed = false; Invalidate(); base.OnMouseUp(e); }
        protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
        protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }
        protected override void OnEnabledChanged(EventArgs e) { Invalidate(); base.OnEnabledChanged(e); }
        protected override void OnTextChanged(EventArgs e) { Invalidate(); base.OnTextChanged(e); }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(Parent != null ? Parent.BackColor : Palette.Obsidian);
            var fill = !Enabled ? Palette.Panel : pressed ? Color.FromArgb(24, 58, 80) : hover ? Color.FromArgb(20, 42, 59) : Palette.Panel;
            var edge = Focused ? Palette.Cyan : hover ? Palette.With(Palette.Cyan, 150) : Palette.Edge;
            Shape.Panel(g, ClientRectangle, fill, edge, Shape.Radius, Focused ? 2f : 1f);
            TextRenderer.DrawText(g, Text, Font, ClientRectangle, Enabled ? Palette.Text : Palette.Muted,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis);
        }
    }

    // Drop-down list drawn in the design language (the stock combo paints a white button and arrow).
    internal sealed class NexusCombo : ComboBox
    {
        private bool hover;

        internal NexusCombo()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw, true);
            DropDownStyle = ComboBoxStyle.DropDownList;
            Cursor = Cursors.Hand;
        }

        protected override void OnMouseEnter(EventArgs e) { hover = true; Invalidate(); base.OnMouseEnter(e); }
        protected override void OnMouseLeave(EventArgs e) { hover = false; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
        protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }
        protected override void OnSelectedIndexChanged(EventArgs e) { Invalidate(); base.OnSelectedIndexChanged(e); }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(Parent != null ? Parent.BackColor : Palette.Obsidian);
            var edge = Focused ? Palette.Cyan : hover || DroppedDown ? Palette.With(Palette.Cyan, 150) : Palette.Edge;
            Shape.Panel(g, ClientRectangle, Palette.Panel, edge, Shape.Radius, Focused ? 2f : 1f);
            int chevron = UiScale.Px(26);
            var text = new Rectangle(UiScale.Px(10), 0, Width - chevron - UiScale.Px(12), Height);
            string value = SelectedItem == null ? "" : SelectedItem.ToString();
            TextRenderer.DrawText(g, value, Font, text, Palette.Text,
                TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix | TextFormatFlags.Left);
            g.SmoothingMode = SmoothingMode.AntiAlias;
            float cx = Width - chevron / 2f - 2, cy = Height / 2f, s = UiScale.Px(4);
            using (var pen = new Pen(Palette.Cyan, 1.6f) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round })
                g.DrawLines(pen, new[] { new PointF(cx - s, cy - s / 2), new PointF(cx, cy + s / 2), new PointF(cx + s, cy - s / 2) });
            g.SmoothingMode = SmoothingMode.Default;
        }
    }

    // OPENCODE / CLAUDE CODE / CODEX / OTHER HOSTS selector from the reference design.
    internal sealed class HostTabs : Control
    {
        internal static readonly string[][] Tabs =
        {
            new[] { "opencode", "OPENCODE" }, new[] { "claude", "CLAUDE CODE" },
            new[] { "codex", "CODEX" }, new[] { "other", "OTHER HOSTS" },
        };
        internal static string Group(string host)
        {
            string h = (host ?? "").ToLowerInvariant();
            return h.Contains("opencode") ? "opencode" : h.Contains("claude") ? "claude" : h.Contains("codex") ? "codex" : "other";
        }

        private readonly Dictionary<string, int> counts = new Dictionary<string, int>();
        private string selected = "", current = "";
        private int hot = -1;
        internal event Action<string> Changed;

        // Host group of the session being shown; marked even when no tab filter is chosen ("all hosts").
        internal string Current
        {
            get { return current; }
            set { value = value ?? ""; if (current != value) { current = value; Invalidate(); } }
        }

        internal HostTabs()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw | ControlStyles.Selectable | ControlStyles.StandardClick, true);
            TabStop = true;
            Cursor = Cursors.Hand;
            BackColor = Palette.Obsidian;
            AccessibleName = "Host selector";
            AccessibleRole = AccessibleRole.PageTabList;
        }

        internal string Selected
        {
            get { return selected; }
            set { if (selected != value) { selected = value; Invalidate(); } }
        }

        internal void SetCounts(IDictionary<string, int> next)
        {
            bool same = counts.Count == next.Count && next.All(x => counts.ContainsKey(x.Key) && counts[x.Key] == x.Value);
            if (same) return;
            counts.Clear();
            foreach (var pair in next) counts[pair.Key] = pair.Value;
            Invalidate();
        }

        private Rectangle TabBounds(int index)
        {
            int gap = UiScale.Px(8);
            int width = (Width - gap * (Tabs.Length - 1)) / Tabs.Length;
            return new Rectangle(index * (width + gap), 0, width, Height);
        }

        private int Hit(Point point)
        {
            for (int i = 0; i < Tabs.Length; i++) if (TabBounds(i).Contains(point)) return i;
            return -1;
        }

        private void Choose(int index)
        {
            if (index < 0) return;
            // Choosing the active tab again returns to "all hosts".
            string next = selected == Tabs[index][0] ? "" : Tabs[index][0];
            selected = next;
            Invalidate();
            if (Changed != null) Changed(next);
        }

        protected override void OnMouseMove(MouseEventArgs e) { int h = Hit(e.Location); if (h != hot) { hot = h; Invalidate(); } base.OnMouseMove(e); }
        protected override void OnMouseLeave(EventArgs e) { hot = -1; Invalidate(); base.OnMouseLeave(e); }
        protected override void OnMouseClick(MouseEventArgs e) { Focus(); Choose(Hit(e.Location)); base.OnMouseClick(e); }
        protected override void OnGotFocus(EventArgs e) { Invalidate(); base.OnGotFocus(e); }
        protected override void OnLostFocus(EventArgs e) { Invalidate(); base.OnLostFocus(e); }

        protected override bool IsInputKey(Keys keyData)
        {
            return keyData == Keys.Left || keyData == Keys.Right || keyData == Keys.Enter || keyData == Keys.Space || base.IsInputKey(keyData);
        }

        protected override void OnKeyDown(KeyEventArgs e)
        {
            int current = Math.Max(0, Array.FindIndex(Tabs, x => x[0] == selected));
            if (e.KeyCode == Keys.Right) { e.Handled = true; Choose(Math.Min(Tabs.Length - 1, selected.Length == 0 ? 0 : current + 1)); }
            else if (e.KeyCode == Keys.Left) { e.Handled = true; Choose(Math.Max(0, selected.Length == 0 ? 0 : current - 1)); }
            else if (e.KeyCode == Keys.Enter || e.KeyCode == Keys.Space) { e.Handled = true; Choose(current); }
            base.OnKeyDown(e);
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(BackColor);
            for (int i = 0; i < Tabs.Length; i++)
            {
                var bounds = TabBounds(i);
                bool active = selected == Tabs[i][0];
                bool live = !active && current == Tabs[i][0];
                int count;
                counts.TryGetValue(Tabs[i][0], out count);
                var edge = active ? Palette.Cyan : live ? Palette.With(Palette.Cyan, 150) : i == hot ? Palette.With(Palette.Cyan, 130) : Palette.Edge;
                var fill = active ? Color.FromArgb(16, 49, 62) : i == hot ? Color.FromArgb(15, 30, 46) : Palette.Panel;
                Shape.Panel(g, bounds, fill, edge, Shape.Radius, active || (Focused && i == Math.Max(0, Array.FindIndex(Tabs, x => x[0] == selected))) ? 1.6f : 1f);
                if (active || live)
                    using (var bar = new SolidBrush(active ? Palette.Cyan : Palette.With(Palette.Cyan, 150)))
                        g.FillRectangle(bar, bounds.Left + UiScale.Px(14), bounds.Bottom - UiScale.Px(active ? 4 : 3), Math.Max(0, bounds.Width - UiScale.Px(28)), UiScale.Px(active ? 3 : 2));
                string label = (active ? "● " : live ? "○ " : "") + Tabs[i][1];
                var tone = active ? Palette.Cyan : live ? Color.FromArgb(150, 225, 240) : count > 0 ? Palette.Text : Palette.Muted;
                var flags = TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis;
                TextRenderer.DrawText(g, label, Palette.Label, bounds, tone, flags);
                if (count > 0)
                {
                    var badge = new Rectangle(bounds.Right - UiScale.Px(46), bounds.Top, UiScale.Px(40), bounds.Height);
                    TextRenderer.DrawText(g, count.ToString(), Palette.Small, badge, Palette.Muted,
                        TextFormatFlags.Right | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix);
                }
            }
        }
    }

    // PROJECT / ENGINE / MODE / SESSION chips from the reference design.
    internal sealed class ChipRow : Control
    {
        private string[][] chips = new string[0][];
        private Color[] tones = new Color[0];

        internal ChipRow()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw, true);
            BackColor = Palette.Obsidian;
            AccessibleRole = AccessibleRole.StaticText;
        }

        internal void Show(string[][] next, Color[] tone)
        {
            bool same = chips.Length == next.Length && Enumerable.Range(0, next.Length)
                .All(i => chips[i][0] == next[i][0] && chips[i][1] == next[i][1] && tones[i] == tone[i]);
            if (same) return;
            chips = next;
            tones = tone;
            AccessibleName = string.Join(", ", next.Select(x => x[0] + " " + x[1]));
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(BackColor);
            int gap = UiScale.Px(8), x = 0;
            int total = chips.Length;
            if (total == 0) return;
            int available = Width - gap * (total - 1);
            int fair = available / total;
            var wants = chips.Select(c => TextRenderer.MeasureText(g, c[0] + ": " + c[1], Palette.Small, Size.Empty, TextFormatFlags.NoPadding).Width + UiScale.Px(56)).ToArray();
            // Each chip gets what it needs up to a fair share; unused room goes to the chips that need more.
            var widths = wants.Select(w => Math.Min(w, fair)).ToArray();
            int spare = available - widths.Sum();
            for (int pass = 0; pass < total && spare > 0; pass++)
            {
                var hungry = Enumerable.Range(0, total).Where(i => widths[i] < wants[i]).ToList();
                if (hungry.Count == 0) break;
                int share = Math.Max(1, spare / hungry.Count);
                foreach (int i in hungry)
                {
                    int add = Math.Min(share, Math.Min(spare, wants[i] - widths[i]));
                    widths[i] += add;
                    spare -= add;
                }
            }
            for (int i = 0; i < total; i++)
            {
                var bounds = new Rectangle(x, 0, widths[i], Height);
                Shape.Panel(g, bounds, Palette.Panel, Palette.Edge, Shape.Radius);
                var inner = new Rectangle(bounds.Left + UiScale.Px(12), bounds.Top, bounds.Width - UiScale.Px(20), bounds.Height);
                var flags = TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis | TextFormatFlags.Left;
                int keyWidth = TextRenderer.MeasureText(g, chips[i][0] + ":", Palette.Small, Size.Empty, TextFormatFlags.NoPadding).Width + UiScale.Px(6);
                TextRenderer.DrawText(g, chips[i][0] + ":", Palette.Small, inner, Palette.Muted, flags);
                var valueBox = new Rectangle(inner.Left + keyWidth, inner.Top, Math.Max(0, inner.Width - keyWidth), inner.Height);
                TextRenderer.DrawText(g, chips[i][1], Palette.Small, valueBox, tones[i], flags);
                x += widths[i] + gap;
            }
        }
    }

    // Connection-mode badge (LIVE / STALE / DEMO / REPLAY ...), right aligned in the title row.
    internal sealed class Badge : Label
    {
        internal Badge()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            AutoSize = false;
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(Parent != null ? Parent.BackColor : Palette.Obsidian);
            Shape.Panel(g, ClientRectangle, Palette.With(ForeColor, 34), Palette.With(ForeColor, 190), Shape.Radius);
            TextRenderer.DrawText(g, Text, Font, ClientRectangle, ForeColor,
                TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis);
        }
    }

    // Dark scrollbars and edit-control chrome (the stock light scrollbars are the most visible
    // leftover of the default Windows look). Applied to every control as it is created.
    internal static class DarkTheme
    {
        [DllImport("uxtheme.dll", CharSet = CharSet.Unicode)]
        private static extern int SetWindowTheme(IntPtr handle, string app, string list);

        internal static void Apply(Control control)
        {
            Hook(control);
            foreach (Control child in control.Controls) Apply(child);
        }

        private static void Hook(Control control)
        {
            control.ControlAdded -= Added;
            control.ControlAdded += Added;
            control.HandleCreated -= Created;
            control.HandleCreated += Created;
            if (control.IsHandleCreated) Theme(control);
        }

        private static void Added(object sender, ControlEventArgs args) { Apply(args.Control); }
        private static void Created(object sender, EventArgs args) { Theme((Control)sender); }

        private static void Theme(Control control)
        {
            if (control is ListBox || control is RichTextBox || control is TextBox || control is TreeView
                || control is TrackBar || control is ComboBox || control is ScrollableControl)
                try { SetWindowTheme(control.Handle, "DarkMode_Explorer", null); } catch (Exception) { }
        }
    }
}
