using System.Globalization;
using System.Diagnostics;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public sealed class BoardCanvas : FrameworkElement
{
    private Board? board;
    public Board? Board
    {
        get => board;
        set
        {
            if (ReferenceEquals(board, value)) return;
            board = value; scene = null; RefreshScene();
        }
    }
    public RoutedWire[] PreviewPaths { get; set; } = [];
    public RoutedVia[] PreviewVias { get; set; } = [];
    public bool PreviewCommitted { get; set; }
    public ManualDraft? ManualDraft { get; set; }
    public ManualCheck? ManualCheck { get; set; }
    public string? ManualPathId { get; set; }
    public int? ManualNodeIndex { get; set; }
    public Point2? ManualPointerPosition { get; private set; }
    public event Action<string, Point2>? ManualPointer;
    private bool manualDrag;
    public BoardViewState State { get; set; } = new();
    public string? OnlyLayer { get; set; }
    public double Zoom { get; private set; } = 5;
    public Point2 Center { get; private set; }
    public event Action<string?>? PickComponent;
    public event Action<string?>? PickNet;
    public event Action<string>? Status;
    private Point? dragStart;
    private Point2 dragCenter;
    private bool moved;
    private readonly Dictionary<string, Brush> brushes = [];
    private readonly DispatcherTimer settleTimer;
    private DrawingGroup? scene;
    private bool sceneDirty = true;
    private double sceneZoom;
    private Point2 sceneCenter;
    private Size sceneSize;
    public const int ZoomSettleMilliseconds = 160;
    public bool IsFastRendering { get; private set; }
    public long DetailedRenderCount { get; private set; }
    public long FastFrameCount { get; private set; }
    public double LastDetailedCpuMs { get; private set; }
    public BoardCanvas()
    {
        ClipToBounds = true; Focusable = true;
        settleTimer = new DispatcherTimer(DispatcherPriority.Background, Dispatcher) { Interval = TimeSpan.FromMilliseconds(ZoomSettleMilliseconds) };
        settleTimer.Tick += (_, _) => FinishInteraction();
        SizeChanged += (_, _) => { if (!IsLoaded || Zoom == 5) Fit(); RefreshScene(); };
        Loaded += (_, _) => Fit();
        Unloaded += (_, _) => { settleTimer.Stop(); IsFastRendering = false; };
        MouseWheel += (_, e) => { if (e.Delta != 0) ZoomAt(e.GetPosition(this), Math.Pow(1.2, e.Delta / 120d)); e.Handled = true; };
        MouseDown += (_, e) =>
        {
            Focus();
            if (ManualDraft != null && e.ChangedButton == MouseButton.Left)
            {
                manualDrag = true; CaptureMouse(); ManualPointer?.Invoke("down", ToWorld(e.GetPosition(this))); e.Handled = true; return;
            }
            if (e.ClickCount == 2) { Fit(); return; }
            dragStart = e.GetPosition(this); dragCenter = Center; moved = false; CaptureMouse();
        };
        MouseMove += (_, e) =>
        {
            var p = e.GetPosition(this); var world = ToWorld(p);
            if (ManualDraft != null) { ManualPointerPosition = world; if (manualDrag) ManualPointer?.Invoke("move", world); InvalidateVisual(); }
            if (dragStart is { } start)
            {
                var d = p - start;
                if (d.Length > 3) moved = true;
                if (moved) { Center = new(dragCenter.X - d.X / Zoom, dragCenter.Y + d.Y / Zoom); Cursor = Cursors.SizeAll; InvalidateVisual(); }
            }
            Status?.Invoke($"X {world.X:F2}  ·  Y {world.Y:F2} мм     |     {Zoom:F1} px/мм");
        };
        MouseUp += (_, e) =>
        {
            if (manualDrag && e.ChangedButton == MouseButton.Left) { manualDrag = false; ReleaseMouseCapture(); ManualPointer?.Invoke("up", ToWorld(e.GetPosition(this))); e.Handled = true; return; }
            if (dragStart != null && !moved && e.ChangedButton == MouseButton.Left) Pick(ToWorld(e.GetPosition(this)));
            dragStart = null; ReleaseMouseCapture(); Cursor = Cursors.Arrow;
        };
        KeyDown += (_, e) =>
        {
            if (e.Key is Key.F or Key.Home) Fit();
            if (e.Key == Key.Escape) { PickComponent?.Invoke(null); PickNet?.Invoke(null); }
            if (e.Key is Key.Add or Key.OemPlus) ZoomAt(new(ActualWidth / 2, ActualHeight / 2), 1.3);
            if (e.Key is Key.Subtract or Key.OemMinus) ZoomAt(new(ActualWidth / 2, ActualHeight / 2), 1 / 1.3);
        };
    }
    public Point Screen(Point2 p) => new(ActualWidth / 2 + (p.X - Center.X) * Zoom, ActualHeight / 2 - (p.Y - Center.Y) * Zoom);
    private Point2 ToWorld(Point p) => new(Center.X + (p.X - ActualWidth / 2) / Zoom, Center.Y - (p.Y - ActualHeight / 2) / Zoom);
    public void SetView(Point2 center, double? zoom = null) { Center = center; if (zoom is { } z) Zoom = Math.Clamp(z, .01, 2000); FinishInteraction(); }
    public void Fit(Bounds2? bounds = null)
    {
        if (Board == null) return;
        var b = bounds ?? Board.Bounds;
        Center = b.Center; Zoom = Math.Clamp(Math.Min(Math.Max(ActualWidth - 72, 20) / Math.Max(b.Width, 1), Math.Max(ActualHeight - 72, 20) / Math.Max(b.Height, 1)), .01, 2000);
        FinishInteraction();
    }
    private void ZoomAt(Point p, double factor)
    {
        double next = Math.Clamp(Zoom * factor, .01, 2000);
        if (next == Zoom) return;
        var before = ToWorld(p); Zoom = next; var after = ToWorld(p);
        Center = new(Center.X + before.X - after.X, Center.Y + before.Y - after.Y);
        IsFastRendering = true; settleTimer.Stop(); settleTimer.Start(); InvalidateVisual();
    }
    private void FinishInteraction() { settleTimer.Stop(); IsFastRendering = false; InvalidateVisual(); }
    // Called for copper, layer, display and selection changes, including updates through MCP.
    public void RefreshScene() { sceneDirty = true; FinishInteraction(); }
    public void RenderPrecisely() { FinishInteraction(); UpdateLayout(); }
    protected override void OnDpiChanged(DpiScale oldDpi, DpiScale newDpi)
    {
        base.OnDpiChanged(oldDpi, newDpi); RefreshScene();
    }
    private bool Visible(string layer) => layer is "signal" or "pcb" || (OnlyLayer != null ? layer == OnlyLayer : State.VisibleLayers.Contains(layer));
    private bool ComponentVisible(Component c) => State.Components && Visible(c.Side == "back" ? Board!.Layers[^1].Name : Board!.Layers[0].Name);
    private void Pick(Point2 p)
    {
        if (Board == null) return;
        var pad = Board.Shapes.LastOrDefault(s => s.Role == "pad" && Visible(s.Layer) && s.Bounds.Inflate(2 / Zoom).Contains(p));
        if ((Keyboard.Modifiers & ModifierKeys.Control) != 0) { PickNet?.Invoke(pad?.Net); return; }
        if (pad?.Component is { } c) { PickComponent?.Invoke(c); return; }
        var component = Board.Components.Where(c => ComponentVisible(c) && c.Bounds.Contains(p)).OrderBy(c => c.Bounds.Width * c.Bounds.Height).FirstOrDefault();
        PickComponent?.Invoke(component?.Reference);
    }
    private Brush Brush(string color)
    {
        if (!brushes.TryGetValue(color, out var b)) { b = new SolidColorBrush((Color)ColorConverter.ConvertFromString(color)); b.Freeze(); brushes[color] = b; }
        return b;
    }
    private void Text(DrawingContext dc, string text, Point pos, string color, double size = 12)
    {
        var ft = new FormattedText(text, CultureInfo.CurrentCulture, FlowDirection.LeftToRight, new Typeface("Segoe UI"), size, Brush(color), VisualTreeHelper.GetDpi(this).PixelsPerDip);
        dc.DrawText(ft, pos);
    }
    private Geometry Geometry(Shape shape)
    {
        if (shape.Kind == "circle") return new EllipseGeometry(Screen(shape.Points[0]), shape.Diameter * Zoom / 2, shape.Diameter * Zoom / 2);
        var geometry = new StreamGeometry { FillRule = FillRule.EvenOdd };
        using (var context = geometry.Open())
        {
            void Figure(Point2[] points, bool closed)
            {
                if (points.Length == 0) return;
                context.BeginFigure(Screen(points[0]), true, closed);
                context.PolyLineTo(points.Skip(1).Select(Screen).ToArray(), true, false);
            }
            Figure(shape.Points, shape.Kind == "polygon" || shape.Role is "boundary" or "plane" or "keepout");
            foreach (var hole in shape.Windows) Figure(hole, true);
        }
        geometry.Freeze(); return geometry;
    }
    protected override void OnRender(DrawingContext dc)
    {
        dc.DrawRectangle(Brush("#0D1720"), null, new Rect(0, 0, ActualWidth, ActualHeight));
        if (Board == null)
        {
            Text(dc, "Откройте плату", new(40, 60), "#DCE8F0", 28);
            Text(dc, "Выберите DSN и DO или перетащите файлы в окно.", new(40, 108), "#92AABB", 15);
            Text(dc, "Слои, детали и цепи появятся здесь.", new(40, 138), "#92AABB", 15); return;
        }
        foreach (var b in Board.Boundaries) dc.DrawGeometry(Brush("#12251F"), null, Geometry(b));
        if (State.Grid)
        {
            double step = Math.Pow(10, Math.Floor(Math.Log10(45 / Zoom)));
            if (step * Zoom < 20) step *= 5;
            var a = ToWorld(new(0, ActualHeight)); var b = ToWorld(new(ActualWidth, 0));
            var pen = new Pen(Brush("#20312E"), .5);
            for (double x = Math.Floor(a.X / step) * step; x < b.X; x += step) dc.DrawLine(pen, Screen(new(x, a.Y)), Screen(new(x, b.Y)));
            for (double y = Math.Floor(a.Y / step) * step; y < b.Y; y += step) dc.DrawLine(pen, Screen(new(a.X, y)), Screen(new(b.X, y)));
        }
        // Cache an unclipped vector scene, so fast zoom-out can reveal geometry beyond the old viewport.
        // Only the final frame recreates screen-sized labels, stroke widths and their layout.
        bool sameView = sceneZoom == Zoom && sceneCenter == Center && sceneSize == RenderSize;
        if (scene == null || sceneDirty || !IsFastRendering && !sameView)
        {
            long started = Stopwatch.GetTimestamp();
            var prepared = new DrawingGroup();
            using (var context = prepared.Open()) DrawScene(context);
            prepared.Freeze(); scene = prepared; sceneDirty = false;
            sceneZoom = Zoom; sceneCenter = Center; sceneSize = RenderSize;
            DetailedRenderCount++; LastDetailedCpuMs = Stopwatch.GetElapsedTime(started).TotalMilliseconds;
        }
        double scale = Zoom / sceneZoom;
        var matrix = new Matrix(scale, 0, 0, scale,
            ActualWidth / 2 - sceneSize.Width * scale / 2 + (sceneCenter.X - Center.X) * Zoom,
            ActualHeight / 2 - sceneSize.Height * scale / 2 + (Center.Y - sceneCenter.Y) * Zoom);
        dc.PushTransform(new MatrixTransform(matrix)); dc.DrawDrawing(scene); dc.Pop();
        if (IsFastRendering) FastFrameCount++;
        DrawOverlay(dc);
    }
    private void DrawScene(DrawingContext dc)
    {
        if (Board == null) return;
        string ColorFor(Shape s) => Board.Layers.FirstOrDefault(l => l.Name == s.Layer)?.Color ?? "#BACBD7";
        bool Highlight(Shape s) => (State.SelectedComponent != null && s.Component == State.SelectedComponent) || (State.SelectedNet != null && s.Net == State.SelectedNet);
        bool hasSelection = State.SelectedNet != null || State.SelectedComponent != null;
        foreach (var s in Board.Shapes.Where(s => s.Role == "plane" && State.Planes && Visible(s.Layer)))
        {
            dc.PushOpacity(Highlight(s) ? .34 : .12);
            dc.DrawGeometry(Brush(ColorFor(s)), new Pen(Brush(ColorFor(s)), 1), Geometry(s)); dc.Pop();
        }
        foreach (var layer in Board.Layers.AsEnumerable().Reverse())
        {
            if (!Visible(layer.Name)) continue;
            if (State.Planes) foreach (var cut in Board.Shapes.Where(s => s.Layer == layer.Name && s.Role == "plane_clearance"))
                dc.DrawGeometry(Brush("#12251F"), new Pen(Brush("#80B4A5"), .6), Geometry(cut));
            foreach (var s in Board.Shapes.Where(s => s.Layer == layer.Name && s.Role is "pad" or "via" or "wire"))
            {
                bool highlight = Highlight(s); dc.PushOpacity(hasSelection && !highlight ? .27 : .95);
                var brush = Brush(highlight ? "#FFF1A8" : layer.Color);
                bool path = s.Kind == "path";
                dc.DrawGeometry(path ? null : brush, path ? new Pen(brush, Math.Max(.8, s.Width * Zoom)) { StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round, LineJoin = PenLineJoin.Round } : null, Geometry(s));
                if (highlight) dc.DrawGeometry(null, new Pen(Brush("#FFFFFF"), 1), Geometry(s));
                dc.Pop();
            }
        }
        foreach (var s in Board.Shapes.Where(s => s.Role == "keepout" && State.Keepouts && Visible(s.Layer)))
        {
            var pen = new Pen(Brush("#F093A9"), 1) { DashStyle = DashStyles.Dash };
            dc.PushOpacity(.55); dc.DrawGeometry(null, pen, Geometry(s)); dc.Pop();
        }
        foreach (var s in Board.Shapes.Where(s => s.Role == "outline" && State.Components && Visible(s.Layer)))
        {
            dc.PushOpacity(hasSelection && !Highlight(s) ? .30 : .8);
            dc.DrawGeometry(null, new Pen(Brush(Highlight(s) ? "#FFF1A8" : "#A1B7C5"), Highlight(s) ? 1.8 : .8), Geometry(s)); dc.Pop();
        }
        foreach (var b in Board.Boundaries) dc.DrawGeometry(null, new Pen(Brush("#729986"), 1.4), Geometry(b));
        if (State.Connections || (State.SelectedNet != null && PreviewPaths.Length == 0))
        {
            var groups = Board.Components.SelectMany(c => c.Pads).Where(p => p.Net != null).GroupBy(p => p.Net!);
            foreach (var group in groups)
            {
                if (State.SelectedNet != null && group.Key != State.SelectedNet) continue;
                var points = group.Select(p => p.Position).ToArray();
                // A deterministic pin chain is a net guide, not a computed unrouted/DRC result.
                var pen = new Pen(Brush(State.SelectedNet != null ? "#FFE599" : "#678C82"), State.SelectedNet != null ? 1.2 : .55) { DashStyle = DashStyles.Dot };
                for (int i = 1; i < points.Length; i++) dc.DrawLine(pen, Screen(points[i - 1]), Screen(points[i]));
                if (State.SelectedNet != null) foreach (var p in points) dc.DrawEllipse(null, pen, Screen(p), 5, 5);
            }
        }
        foreach (var cut in PreviewVias.SelectMany(v => v.PlaneClearances).Where(s => Visible(s.Layer)))
            dc.DrawGeometry(Brush("#12251F"), new Pen(Brush("#80B4A5"), .6), Geometry(cut));
        foreach (var path in PreviewPaths.Where(p => Visible(p.Layer)))
        {
            var pen = new Pen(Brush("#7CFFDC"), Math.Max(1.5, path.Width * Zoom)) { StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round, LineJoin = PenLineJoin.Round };
            dc.DrawGeometry(null, pen, Geometry(new Shape("path", path.Layer, path.Points, path.Width)));
        }
        foreach (var via in PreviewVias)
            foreach (var pad in via.Pads.Where(s => Visible(s.Layer))) dc.DrawGeometry(null, new Pen(Brush("#FFF1A8"), 2), Geometry(pad));
        if (State.Labels && State.Components)
        {
            var occupiedLabels = new List<Rect>();
            foreach (var c in Board.Components.Where(ComponentVisible).OrderByDescending(c => c.Reference == State.SelectedComponent))
            {
                bool selected = State.SelectedComponent == c.Reference;
                if (Zoom < 3 && !selected) continue;
                var pos = Screen(new(c.Bounds.X, c.Bounds.Y + c.Bounds.Height));
                double width = c.Reference.Length * 7.2 + 5;
                var candidates = new[]
                {
                    new Rect(pos.X, pos.Y - 16, width, 14),
                    new Rect(pos.X, pos.Y + c.Bounds.Height * Zoom + 2, width, 14),
                    new Rect(pos.X + c.Bounds.Width * Zoom + 3, pos.Y, width, 14)
                };
                var box = candidates.FirstOrDefault(r => !occupiedLabels.Any(b => b.IntersectsWith(r)));
                if (box.Width == 0 && !selected) continue;
                if (box.Width == 0) box = candidates[0];
                occupiedLabels.Add(box);
                dc.PushOpacity(hasSelection && !selected ? .35 : 1);
                Text(dc, c.Reference, box.TopLeft, selected ? "#FFF1A8" : "#D8E3E8", selected ? 13 : 11); dc.Pop();
            }
        }
        if (State.SelectedComponent is { } selectedRef && Board.Components.FirstOrDefault(c => c.Reference == selectedRef) is { } selectedComponent)
        {
            var b = selectedComponent.Bounds.Inflate(.5); var p = Screen(new(b.X, b.Y + b.Height));
            dc.DrawRoundedRectangle(null, new Pen(Brush("#FFE599"), 1.5), new Rect(p.X, p.Y, b.Width * Zoom, b.Height * Zoom), 3, 3);
        }
    }
    private void DrawOverlay(DrawingContext dc)
    {
        if (State.ContactMarker is { } contact && Visible(contact.Layer))
        {
            var point = Screen(contact.AtMm);
            var pen = new Pen(Brush("#FFA674"), 2);
            dc.DrawEllipse(null, pen, point, 10, 10);
            dc.DrawLine(pen, new(point.X - 4, point.Y), new(point.X + 4, point.Y));
            dc.DrawLine(pen, new(point.X, point.Y - 4), new(point.X, point.Y + 4));
        }
        if (ManualDraft != null)
        {
            foreach (var path in ManualDraft.Paths.Where(p => Visible(p.Layer)))
            {
                Point2[] points;
                try { points = ManualRouteSession.Geometry(path); } catch (ArgumentException) { points = path.Nodes.Select(n => n.Position).ToArray(); }
                bool bad = ManualCheck?.Issues.Any(i => i.Path == path.Id) == true;
                string color = bad ? "#FF9988" : "#7CFFDC";
                if (points.Length > 1) dc.DrawGeometry(null, new Pen(Brush(color), Math.Max(2, path.Width * Zoom)) { LineJoin = PenLineJoin.Round, StartLineCap = PenLineCap.Round, EndLineCap = PenLineCap.Round }, Geometry(new("path", path.Layer, points)));
                for (int i = 0; i < path.Nodes.Length; i++)
                {
                    bool selected = path.Id == ManualPathId && i == ManualNodeIndex;
                    dc.DrawEllipse(Brush(selected ? "#FFE599" : "#0D1720"), new Pen(Brush(color), 1.5), Screen(path.Nodes[i].Position), selected ? 5 : 3.5, selected ? 5 : 3.5);
                }
            }
            foreach (var v in ManualDraft.Vias)
            {
                var size = Board!.ViaStyles.FirstOrDefault(s => s.Name == v.Padstack)?.Pads.Max(p => p.Diameter) ?? .5;
                dc.DrawEllipse(null, new Pen(Brush("#FFE599"), 2), Screen(v.Position), Math.Max(4, size * Zoom / 2), Math.Max(4, size * Zoom / 2));
            }
            Text(dc, "Ручная прокладка · " + ManualDraft.Net, new(18, 18), "#7CFFDC", 13);
        }
        if (PreviewPaths.Length > 0) Text(dc, (PreviewCommitted ? "Проложенная цепь · " : "Пробный маршрут · ") + PreviewPaths[0].Net + (PreviewVias.Length > 0 ? $" · via: {PreviewVias.Length}" : ""), new(18, 18), "#7CFFDC", 13);
        double barMm = Math.Pow(10, Math.Floor(Math.Log10(90 / Zoom))); if (barMm * Zoom < 35) barMm *= 5;
        double barWidth = barMm * Zoom;
        dc.DrawLine(new Pen(Brush("#A1B7C5"), 2), new(20, ActualHeight - 23), new(20 + barWidth, ActualHeight - 23));
        Text(dc, $"{barMm:G3} мм", new(20, ActualHeight - 45), "#A1B7C5", 11);
    }
}
