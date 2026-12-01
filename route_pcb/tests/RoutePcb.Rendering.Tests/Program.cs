using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Text.Json;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Input;
using System.Windows.Threading;
using RoutePcb.Core;
using RoutePcb.Desktop;

internal static class Program
{
    private static readonly MethodInfo RenderMethod = typeof(BoardCanvas).GetMethod("OnRender", BindingFlags.Instance | BindingFlags.NonPublic)!;
    private static readonly MethodInfo ZoomMethod = typeof(BoardCanvas).GetMethod("ZoomAt", BindingFlags.Instance | BindingFlags.NonPublic)!;
    private static DrawingGroup Render(BoardCanvas canvas)
    {
        var drawing = new DrawingGroup();
        using (var dc = drawing.Open()) RenderMethod.Invoke(canvas, [dc]);
        return drawing;
    }
    private static void Check(bool ok, string message) { if (!ok) throw new Exception(message); }
    private static void Near(double expected, double actual) => Check(Math.Abs(expected - actual) < 1e-7, $"Expected {expected}, got {actual}");
    private static void Pump(int milliseconds)
    {
        var frame = new DispatcherFrame();
        var timer = new DispatcherTimer(DispatcherPriority.Normal) { Interval = TimeSpan.FromMilliseconds(milliseconds) };
        timer.Tick += (_, _) => { timer.Stop(); frame.Continue = false; }; timer.Start(); Dispatcher.PushFrame(frame);
    }
    private static BoardCanvas Fresh(BoardCanvas from)
    {
        var fresh = new BoardCanvas { Board = from.Board, State = from.State, OnlyLayer = from.OnlyLayer, PreviewPaths = from.PreviewPaths, PreviewVias = from.PreviewVias, PreviewCommitted = from.PreviewCommitted, ManualDraft = from.ManualDraft, ManualCheck = from.ManualCheck, ManualPathId = from.ManualPathId, ManualNodeIndex = from.ManualNodeIndex };
        fresh.Measure(from.RenderSize); fresh.Arrange(new Rect(from.RenderSize)); fresh.SetView(from.Center, from.Zoom); return fresh;
    }
    private static byte[] Pixels(BoardCanvas canvas)
    {
        var visual = new DrawingVisual(); using (var dc = visual.RenderOpen()) dc.DrawDrawing(Render(canvas));
        var bitmap = new RenderTargetBitmap((int)canvas.ActualWidth, (int)canvas.ActualHeight, 96, 96, PixelFormats.Pbgra32); bitmap.Render(visual);
        byte[] bytes = new byte[bitmap.PixelWidth * bitmap.PixelHeight * 4]; bitmap.CopyPixels(bytes, bitmap.PixelWidth * 4, 0); return bytes;
    }
    private static void MatchesFresh(BoardCanvas canvas) => Check(Pixels(canvas).SequenceEqual(Pixels(Fresh(canvas))), "Cached final frame differs from a fresh precise render");
    [STAThread]
    private static int Main(string[] args)
    {
        string root = Path.GetFullPath(args.FirstOrDefault() ?? ".");
        string samplePath = Path.Combine(root, "tests", "fixtures", "demo-router.dsn");
        var board = DsnReader.Load(samplePath, Path.ChangeExtension(samplePath, ".do"));
        var canvas = new BoardCanvas { Board = board };
        foreach (var layer in board.Layers) canvas.State.VisibleLayers.Add(layer.Name);
        canvas.Measure(new(1200, 800)); canvas.Arrange(new Rect(0, 0, 1200, 800)); canvas.Fit();
        Render(canvas);
        long initialDetailed = canvas.DetailedRenderCount;
        var times = new List<double>();
        long before = GC.GetAllocatedBytesForCurrentThread();
        for (int i = 0; i < 60; i++)
        {
            ZoomMethod.Invoke(canvas, [new Point(710, 330), i % 20 < 10 ? 1.12 : 1 / 1.12]);
            var watch = Stopwatch.StartNew(); Render(canvas); times.Add(watch.Elapsed.TotalMilliseconds);
        }
        long allocated = GC.GetAllocatedBytesForCurrentThread() - before;
        times.Sort();
        var metrics = new { frames = times.Count, medianCpuMs = times[times.Count / 2], p95CpuMs = times[(int)(times.Count * .95)], allocatedBytes = allocated };
        string text = JsonSerializer.Serialize(metrics);
        Directory.CreateDirectory(Path.Combine(root, "artifacts", "qa"));
        File.WriteAllText(Path.Combine(root, "artifacts", "qa", args.Contains("--baseline") ? "zoom-before.json" : "zoom-after.json"), text);
        Console.WriteLine(text);
        Check(canvas.DetailedRenderCount == initialDetailed && canvas.FastFrameCount >= 60, "Wheel burst rebuilt the expensive scene");
        Console.WriteLine("PASS wheel burst reuses prepared geometry");

        for (int i = 0; i < 12; i++)
        {
            var cursor = new Point(120 + i * 75, 180 + i * 21);
            var anchor = new Point2(canvas.Center.X + (cursor.X - canvas.ActualWidth / 2) / canvas.Zoom, canvas.Center.Y - (cursor.Y - canvas.ActualHeight / 2) / canvas.Zoom);
            ZoomMethod.Invoke(canvas, [cursor, i % 2 == 0 ? 1.4 : 1 / 1.4]); Render(canvas);
            var screen = canvas.Screen(anchor); Near(cursor.X, screen.X); Near(cursor.Y, screen.Y);
        }
        Console.WriteLine("PASS exact cursor anchor through rapid zoom and direction reversal");

        canvas.RenderPrecisely(); Render(canvas); long detailed = canvas.DetailedRenderCount;
        ZoomMethod.Invoke(canvas, [new Point(400, 300), 1.2]); Render(canvas); Pump(70);
        ZoomMethod.Invoke(canvas, [new Point(650, 400), 1.2]); Render(canvas); Pump(110);
        Check(canvas.IsFastRendering && canvas.DetailedRenderCount == detailed, "Settle delay was not restarted by the latest wheel input");
        Pump(130); Check(!canvas.IsFastRendering, "Detailed rendering did not resume after inactivity");
        Render(canvas); Check(canvas.DetailedRenderCount == detailed + 1, "Expected one detailed render after burst");
        Render(canvas); Check(canvas.DetailedRenderCount == detailed + 1, "Unchanged viewport rebuilt unnecessarily");
        MatchesFresh(canvas);
        Console.WriteLine("PASS idle debounce, one final rebuild and pixel-exact final image");

        ZoomMethod.Invoke(canvas, [new Point(220, 350), 1.3]); Render(canvas);
        canvas.RenderPrecisely(); Check(!canvas.IsFastRendering, "Snapshot did not end approximation"); MatchesFresh(canvas);
        Console.WriteLine("PASS precise snapshot during zoom without waiting for timer");

        double zoom = canvas.Zoom;
        canvas.RaiseEvent(new MouseWheelEventArgs(Mouse.PrimaryDevice, 0, 240) { RoutedEvent = Mouse.MouseWheelEvent }); Near(zoom * 1.2 * 1.2, canvas.Zoom);
        canvas.RaiseEvent(new MouseWheelEventArgs(Mouse.PrimaryDevice, 0, -240) { RoutedEvent = Mouse.MouseWheelEvent }); Near(zoom, canvas.Zoom);
        canvas.RaiseEvent(new MouseWheelEventArgs(Mouse.PrimaryDevice, 0, 30) { RoutedEvent = Mouse.MouseWheelEvent }); Near(zoom * Math.Pow(1.2, .25), canvas.Zoom);
        canvas.RenderPrecisely();
        Console.WriteLine("PASS accumulated and high-resolution wheel deltas");

        canvas.Fit(); var original = Pixels(canvas);
        canvas.State.VisibleLayers.Clear(); canvas.State.VisibleLayers.Add("Bottom"); canvas.RefreshScene();
        Check(!original.SequenceEqual(Pixels(canvas)), "Layer switch kept old copper"); MatchesFresh(canvas);
        canvas.State.SelectedComponent = "IC1"; canvas.State.Labels = false; canvas.State.Planes = false; canvas.RefreshScene(); MatchesFresh(canvas);
        var shape = new Shape("path", "Bottom", [new(20, 10), new(60, 10)], .4) { Role = "wire", Net = "test" };
        original = Pixels(canvas); board.Shapes.Add(shape); canvas.RefreshScene();
        Check(!original.SequenceEqual(Pixels(canvas)), "New copper was not rendered"); MatchesFresh(canvas);
        canvas.PreviewPaths = [new("test", "Bottom", .3, [new(20, 12), new(60, 12)])]; canvas.RefreshScene(); MatchesFresh(canvas);
        Console.WriteLine("PASS layer, selection, display, new copper and preview invalidation");

        detailed = canvas.DetailedRenderCount;
        canvas.ManualDraft = new("test", [new("p", "Bottom", .3, [new(new(20, 12)), new(new(30, 12), 1), new(new(40, 22))])], []);
        canvas.ManualPathId = "p"; canvas.ManualNodeIndex = 1;
        Render(canvas); Check(canvas.DetailedRenderCount == detailed, "Manual edit rebuilt the board cache"); MatchesFresh(canvas);
        ZoomMethod.Invoke(canvas, [new Point(500, 350), 1.2]); Render(canvas);
        Check(canvas.IsFastRendering && canvas.DetailedRenderCount == detailed, "Manual overlay disabled fast zoom");
        canvas.RenderPrecisely(); MatchesFresh(canvas); canvas.ManualDraft = null;
        Console.WriteLine("PASS editable nodes and arcs render precisely without rebuilding cached copper");

        ZoomMethod.Invoke(canvas, [new Point(500, 400), 2d]); Render(canvas);
        canvas.Measure(new(900, 600)); canvas.Arrange(new Rect(0, 0, 900, 600)); canvas.UpdateLayout();
        Check(!canvas.IsFastRendering, "Resize kept approximate frame"); MatchesFresh(canvas);
        canvas.OnlyLayer = "Top"; canvas.RefreshScene(); MatchesFresh(canvas);
        canvas.Board = DsnReader.Load(Path.Combine(root, "tests", "fixtures", "sequential-crossing.dsn")); canvas.Fit(); MatchesFresh(canvas);
        ZoomMethod.Invoke(canvas, [new Point(500, 400), 2d]); Render(canvas);
        canvas.RaiseEvent(new RoutedEventArgs(FrameworkElement.UnloadedEvent)); Check(!canvas.IsFastRendering, "Unloaded canvas retained active timer");
        Console.WriteLine("PASS resize, layer overview, replacement board and unload");
        return 0;
    }
}
