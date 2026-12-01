namespace RoutePcb.Core;

public sealed record PlacementEdit(string Reference, Point2 Position, double Rotation);
public sealed record BoardSnapshot(PlacementEdit[] Placements, Shape[] Copper);
public sealed record BoardEdit(string Operation, string? Id = null, string? Reference = null, Point2? Position = null,
    double? Dx = null, double? Dy = null, double? Rotation = null, int? Node = null, Point2[]? Points = null,
    double? Width = null, string? Layer = null, double? RadiusMm = null, bool MoveConnected = true);
public sealed record BoardIssue(string Code, string Message, string? Id = null, string? Other = null);
public sealed record BoardCheck(bool Valid, BoardIssue[] Issues, string[] AffectedNets, string[] DisconnectedNets, string[] BrokenConnections)
{ public bool CanCommit => Valid && BrokenConnections.Length == 0; }

public static class BoardEditing
{
    public static bool IsCopper(Shape s) => s.Role is "wire" or "via" or "plane_clearance";
    public static RoutedWire[] Wires(Board board, string? net = null) => board.Shapes.Where(s => s.Role == "wire" && (net == null || s.Net == net))
        .Select(s => s.Kind == "path" && s.Net != null ? new RoutedWire(s.Net, s.Layer, s.Width, s.Points) : throw new InvalidOperationException("Эта медь не является дорожкой path.")).ToArray();
    public static RoutedVia[] Vias(Board board, string? net = null) => board.Shapes.Where(s => s.Role == "via" && (net == null || s.Net == net)).GroupBy(s => s.Id ?? throw new FormatException("Переход без идентификатора."))
        .Select(g => new RoutedVia(g.First().Net ?? "", g.First().Padstack ?? throw new FormatException("Переход без padstack."), g.First().ViaPosition ?? throw new FormatException("Переход без центра."))
        { Pads = g.ToArray(), PlaneClearances = board.Shapes.Where(s => s.Role == "plane_clearance" && s.Id == g.Key).ToArray() }).ToArray();
    public static void Recount(Board board) { board.WireCount = board.Shapes.Count(s => s.Role == "wire"); board.ViaCount = board.Shapes.Where(s => s.Role == "via").Select(s => s.Id).Distinct().Count(); }
    public static BoardSnapshot Snapshot(Board board) => new(board.Components.Select(c => new PlacementEdit(c.Reference, c.Position, c.Rotation)).ToArray(), board.Shapes.Where(IsCopper).ToArray());
    public static Board Restore(Board source, BoardSnapshot saved)
    {
        var board = RoutingCopper.Copy(source);
        if (saved.Placements.Length != source.Components.Count || !saved.Placements.Select(p => p.Reference).ToHashSet().SetEquals(source.Components.Select(c => c.Reference))) throw new FormatException("Некорректное размещение в отчёте.");
        foreach (var p in saved.Placements) MoveComponent(board, p.Reference, p.Position, p.Rotation);
        foreach (var s in saved.Copper)
            if (!IsCopper(s) || s.Id == null || !board.Layers.Any(l => l.Name == s.Layer) || s.Points.Length == 0 || s.Points.Any(p => !Finite(p)) ||
                !double.IsFinite(s.Width) || s.Width < 0 || !double.IsFinite(s.Diameter) || s.Diameter < 0 ||
                s.Role == "via" && (s.ViaPosition is not { } v || !Finite(v) || !board.ViaStyles.Any(v => v.Name == s.Padstack))) throw new FormatException("Некорректная медь в отчёте.");
        board.Shapes.RemoveAll(IsCopper); board.Shapes.AddRange(saved.Copper); Recount(board); return board;
    }
    internal static bool Finite(Point2 p) => double.IsFinite(p.X) && double.IsFinite(p.Y) && Math.Abs(p.X) < 1e7 && Math.Abs(p.Y) < 1e7;
    public static void MoveComponent(Board board, string reference, Point2 position, double rotation)
    {
        if (!Finite(position) || !double.IsFinite(rotation)) throw new ArgumentException("Некорректные координаты или угол.");
        int index = board.Components.FindIndex(c => c.Reference == reference);
        if (index < 0) throw new ArgumentException("Деталь не найдена: " + reference);
        var c = board.Components[index];
        if (position == c.Position && rotation == c.Rotation) return;
        bool reverse = c.Side == "back" && board.Source.Node("placement")?.Node("place_control")?.Node("flip_style")?.Value(0) == "rotate_first";
        Point2 Map(Point2 p) { var q = new Point2(p.X - c.Position.X, p.Y - c.Position.Y).Rotate((rotation - c.Rotation) * (reverse ? -1 : 1)); return new(q.X + position.X, q.Y + position.Y); }
        for (int i = 0; i < board.Shapes.Count; i++) if (board.Shapes[i].Component == reference) board.Shapes[i] = board.Shapes[i].Transform(Map);
        var shapes = board.Shapes.Where(s => s.Component == reference);
        var bounds = Bounds2.From(shapes.SelectMany(s => new[] { new Point2(s.Bounds.X, s.Bounds.Y), new Point2(s.Bounds.X + s.Bounds.Width, s.Bounds.Y + s.Bounds.Height) }));
        board.Components[index] = c with { Position = position, Rotation = (rotation % 360 + 360) % 360, Pads = c.Pads.Select(p => p with { Position = Map(p.Position) }).ToArray(), Bounds = bounds };
    }
    public static bool Connected(Board board, string net) => new ManualConnectivity(board, net, [], []).Connected;
}

// Whole-board transactions include source DSN copper and excluded nets, independently of routing stages.
public sealed class BoardEditSession
{
    public string Id { get; } = Guid.NewGuid().ToString("N");
    public int Revision { get; private set; }
    public Board Original { get; }
    public Board Draft { get; private set; }
    private readonly Stack<Board> undo = [], redo = [];
    public bool CanUndo => undo.Count > 0;
    public bool CanRedo => redo.Count > 0;
    public BoardEditSession(Board board) { Original = RoutingCopper.Copy(board); Draft = RoutingCopper.Copy(board); }
    public void Apply(int expectedRevision, params BoardEdit[] operations)
    {
        if (expectedRevision != Revision) throw new InvalidOperationException("Версия изменилась. Прочитайте pcb_edit_status.");
        if (operations.Length is < 1 or > 200) throw new ArgumentException("От 1 до 200 операций.");
        if (operations.Length == 1 && operations[0].Operation is "undo" or "redo")
        {
            var from = operations[0].Operation == "undo" ? undo : redo; var to = operations[0].Operation == "undo" ? redo : undo;
            if (from.Count == 0) throw new InvalidOperationException("Нет действий для отмены/повтора.");
            to.Push(Draft); Draft = from.Pop(); Revision++; return;
        }
        var old = Draft; Draft = RoutingCopper.Copy(old);
        try { foreach (var op in operations) Edit(op); BoardEditing.Recount(Draft); }
        catch { Draft = old; throw; }
        undo.Push(old); redo.Clear(); Revision++;
    }
    private void Edit(BoardEdit e)
    {
        Point2 Position(Point2 old)
        {
            if (e.Position == null && e.Dx == null && e.Dy == null && e.Rotation == null) throw new ArgumentException("Укажите position или dx/dy.");
            var p = e.Position ?? new(old.X + (e.Dx ?? 0), old.Y + (e.Dy ?? 0));
            return BoardEditing.Finite(p) ? p : throw new ArgumentException("Некорректная координата.");
        }
        if (e.Operation == "move_component")
        {
            var c = Draft.Components.SingleOrDefault(c => c.Reference == e.Reference) ?? throw new ArgumentException("Деталь не найдена.");
            BoardEditing.MoveComponent(Draft, c.Reference, Position(c.Position), e.Rotation ?? c.Rotation); return;
        }
        if (e.Id == null) throw new ArgumentException("Укажите id из pcb_list_objects.");
        var objects = Draft.Shapes.Where(s => s.Id == e.Id && BoardEditing.IsCopper(s)).ToArray();
        if (objects.Length == 0) throw new ArgumentException("Объект не найден.");
        if (e.Operation == "delete") { Draft.Shapes.RemoveAll(s => s.Id == e.Id); return; }
        var shape = objects.First();
        if (e.Operation == "move_via")
        {
            var via = objects.FirstOrDefault(s => s.Role == "via") ?? throw new ArgumentException("Это не переход.");
            var old = via.ViaPosition!.Value; var p = Position(old);
            Point2 Map(Point2 q) => new(q.X + p.X - old.X, q.Y + p.Y - old.Y);
            for (int i = 0; i < Draft.Shapes.Count; i++)
            {
                var s = Draft.Shapes[i];
                if (s.Id == e.Id) Draft.Shapes[i] = s.Transform(Map) with { ViaPosition = s.Role == "via" ? p : null };
                else if (e.MoveConnected && s.Role == "wire" && s.Net == via.Net && s.Points.Any(q => q.Distance(old) <= .001))
                    Draft.Shapes[i] = s with { Points = s.Points.Select(q => q.Distance(old) <= .001 ? Map(q) : q).ToArray() };
            }
            Draft.Shapes.RemoveAll(s => s.Id == e.Id && s.Role == "plane_clearance");
            var rules = RoutingRules.Resolve(Draft);
            foreach (var pad in Draft.Shapes.Where(s => s.Id == e.Id && s.Role == "via").ToArray())
            {
                if (pad.Kind != "circle" || !Draft.Layers.Any(l => l.Name == pad.Layer && l.Type == "power")) continue;
                double gap = rules.GetValueOrDefault(pad.Net ?? "")?.Clearance ?? Draft.Clearance ?? .2;
                var planes = Draft.Shapes.Where(s => s.Role == "plane" && s.Layer == pad.Layer && s.Net != pad.Net).ToArray();
                gap = planes.Select(s => Math.Max(gap, rules.GetValueOrDefault(s.Net ?? "")?.Clearance ?? gap)).DefaultIfEmpty(gap).Max();
                if (planes.Any(s => RoutingGeometry.CopperDistance(p, p, s) < pad.Diameter / 2 + gap))
                    Draft.Shapes.Add(new("circle", pad.Layer, [p], Diameter: pad.Diameter + 2 * gap) { Role = "plane_clearance", Id = e.Id, Net = pad.Net });
            }
            return;
        }
        if (shape.Role != "wire" || objects.Length != 1) throw new ArgumentException("Выберите дорожку.");
        int index = Draft.Shapes.IndexOf(shape);
        switch (e.Operation)
        {
            case "move_wire":
                var target = Position(shape.Bounds.Center); var delta = new Point2(target.X - shape.Bounds.Center.X, target.Y - shape.Bounds.Center.Y);
                Draft.Shapes[index] = shape.Transform(p => new(p.X + delta.X, p.Y + delta.Y)); break;
            case "set_points":
                if (e.Points is not { Length: >= 2 } points || points.Length > 10000 || points.Any(p => !BoardEditing.Finite(p)) || shape.Kind != "path") throw new ArgumentException("Нужны ≥ 2 конечные точки дорожки path.");
                Draft.Shapes[index] = shape with { Points = points }; break;
            case "move_node": case "insert_node": case "delete_node": case "set_corner":
                if (shape.Kind != "path" || e.Node is not { } n || n < 0 || n >= shape.Points.Length + (e.Operation == "insert_node" ? 1 : 0)) throw new ArgumentException("Неверный узел дорожки.");
                var pp = shape.Points.ToList();
                if (e.Operation == "move_node") pp[n] = Position(pp[n]);
                if (e.Operation == "insert_node") pp.Insert(n, Position(n < pp.Count ? pp[n] : pp[^1]));
                if (e.Operation == "delete_node") pp.RemoveAt(n);
                if (pp.Count < 2) throw new ArgumentException("В дорожке должны остаться ≥ 2 узла.");
                if (e.Operation == "set_corner")
                {
                    if (e.RadiusMm is not { } radius || !double.IsFinite(radius) || radius < 0 || radius > 100) throw new ArgumentException("Радиус: 0–100 мм.");
                    var nodes = pp.Select((p, i) => new ManualNode(p, i == n ? radius : 0)).ToArray();
                    pp = ManualRouteSession.Geometry(new("corner", shape.Layer, shape.Width, nodes)).ToList();
                }
                Draft.Shapes[index] = shape with { Points = pp.ToArray() }; break;
            case "set_width":
                if (e.Width is not { } width || !double.IsFinite(width) || width <= 0 || width > 20) throw new ArgumentException("Ширина: 0–20 мм.");
                Draft.Shapes[index] = shape with { Width = width }; break;
            case "change_layer":
                if (!Draft.Layers.Any(l => l.Name == e.Layer && l.Type == "signal")) throw new ArgumentException("Нужен сигнальный слой.");
                Draft.Shapes[index] = shape with { Layer = e.Layer! }; break;
            default: throw new ArgumentException("Неизвестная операция: " + e.Operation);
        }
    }
    private static bool Overlap(Bounds2 a, Bounds2 b) => a.X <= b.X + b.Width && b.X <= a.X + a.Width && a.Y <= b.Y + b.Height && b.Y <= a.Y + a.Height;
    private static double Distance(Shape a, Shape b)
    {
        if (a.Kind == "circle") return Math.Max(0, RoutingGeometry.CopperDistance(a.Points[0], a.Points[0], b) - a.Diameter / 2);
        if (b.Kind == "circle") return Distance(b, a);
        double d = double.PositiveInfinity;
        for (int i = 1; i < a.Points.Length; i++) d = Math.Min(d, RoutingGeometry.CopperDistance(a.Points[i - 1], a.Points[i], b) - a.Width / 2);
        if (a.Kind == "polygon") d = Math.Min(d, RoutingGeometry.CopperDistance(a.Points[^1], a.Points[0], b) - a.Width / 2);
        if (a.Kind == "polygon" && b.Points.Any(p => RoutingGeometry.InArea(p, a))) return 0;
        return Math.Max(0, d);
    }
    public BoardCheck Check()
    {
        var changed = Draft.Shapes.Where(s => !Original.Shapes.Contains(s)).ToArray();
        var removed = Original.Shapes.Where(s => !Draft.Shapes.Contains(s)).ToArray();
        var nets = changed.Concat(removed).Where(s => s.Net != null).Select(s => s.Net!).Distinct().Where(n => Draft.Nets.Any(q => q.Name == n)).ToArray();
        var rules = RoutingRules.Resolve(Draft); var issues = new List<BoardIssue>();
        double Gap(Shape s) => s.Net != null && rules.TryGetValue(s.Net, out var r) ? r.Clearance : Draft.Clearance ?? .2;
        foreach (var s in changed.Where(s => s.Role is "wire" or "pad" or "via" or "keepout"))
        {
            string id = s.Id ?? s.Component + "-" + s.Pin;
            if (s.Role == "wire" && s.Net != null && rules.TryGetValue(s.Net, out var r) && s.Width < r.Width - 1e-8) issues.Add(new("width", "Ширина меньше правила", id));
            double radius = s.Kind == "circle" ? s.Diameter / 2 : s.Width / 2;
            var segments = s.Kind == "circle" ? new[] { (s.Points[0], s.Points[0]) } : s.Points.Zip(s.Points.Skip(1).Concat(s.Kind == "polygon" ? [s.Points[0]] : []), (a, b) => (a, b)).ToArray();
            double edgeGap = Draft.CopperEdgeClearance ?? Gap(s);
            if (segments.Any(pair => !Draft.Boundaries.Any(b => RoutingGeometry.InArea(pair.Item1, b) && RoutingGeometry.InArea(pair.Item2, b)) || Draft.Boundaries.Any(b => RoutingGeometry.RingDistance(pair.Item1, pair.Item2, b.Points, true) < radius + edgeGap - 1e-8 || b.Windows.Any(w => RoutingGeometry.RingDistance(pair.Item1, pair.Item2, w, true) < radius + edgeGap - 1e-8))))
                issues.Add(new("edge", "Выход за край платы или недостаточный зазор", id));
            foreach (var other in Draft.Shapes.Where(o => o != s && o.Role is "wire" or "pad" or "via" or "plane" or "keepout"))
            {
                if (s.Layer != other.Layer && s.Layer is not "signal" and not "pcb" && other.Layer is not "signal" and not "pcb") continue;
                if (s.Id != null && s.Id == other.Id || s.Component != null && s.Component == other.Component && (s.Role == "keepout" || other.Role == "keepout")) continue;
                if (s.Net != null && s.Net == other.Net && s.Role != "keepout" && other.Role != "keepout" &&
                    !(s.Role == "via" && other.Role is "pad" or "via") && !(s.Role == "pad" && other.Role == "via")) continue;
                if (other.Role == "keepout" && !other.Forbids(s.Net, s.Role) || s.Role == "keepout" && !s.Forbids(other.Net, other.Role)) continue;
                // Power-plane antipads are implicit for through-hole component pads and exported vias.
                if (s.Role is "via" or "pad" && other.Role == "plane" && Draft.Layers.Any(l => l.Name == s.Layer && l.Type == "power")) continue;
                double gap = Math.Max(Gap(s), Gap(other));
                if (other.Role == "keepout" && other.CopperClearance is { } otherGap) gap = otherGap;
                if (s.Role == "keepout" && s.CopperClearance is { } ownGap) gap = ownGap;
                if (Overlap(s.Bounds.Inflate(gap + 1e-8), other.Bounds) &&
                    (gap == 0 && (s.Role == "keepout" || other.Role == "keepout") ? Distance(s, other) <= 1e-8 : Distance(s, other) < gap - 1e-8))
                    issues.Add(new("clearance", "Недостаточный зазор или пересечение", id, other.Id ?? other.Component + "-" + other.Pin));
            }
        }
        foreach (var g in changed.Where(s => s.Role == "via").GroupBy(s => s.Id))
        {
            var s = g.First(); double grid = Draft.Commands.Grids.GetValueOrDefault("via");
            if (grid <= 0 && Draft.Source.Node("structure")?.Nodes("grid").FirstOrDefault(n => n.Value(0) == "via") is { } gridNode) grid = Numbers.Read(gridNode.Value(1)) * Numbers.UnitScale(Draft.Source.Node("structure")?.Node("unit")?.Value(0) ?? Draft.Unit);
            var p = s.ViaPosition!.Value;
            if (grid > 0 && (Math.Abs(p.X / grid - Math.Round(p.X / grid)) > 1e-5 || Math.Abs(p.Y / grid - Math.Round(p.Y / grid)) > 1e-5)) issues.Add(new("via_grid", "Переход вне сетки", s.Id));
        }
        var disconnected = new List<string>(); var broken = new List<string>();
        foreach (string net in nets)
        {
            var before = new ManualConnectivity(Original, net, [], []); var after = new ManualConnectivity(Draft, net, [], []);
            if (!after.Connected) disconnected.Add(net);
            if (before.PinGroups.Any(g => g.Length > 1 && !after.PinGroups.Any(h => g.All(h.Contains)))) broken.Add(net);
        }
        return new(issues.Count == 0, issues.Distinct().Take(200).ToArray(), nets, disconnected.ToArray(), broken.ToArray());
    }
    public Board Commit(bool allowUnrouted = false)
    {
        var check = Check();
        if (!check.Valid || !allowUnrouted && check.BrokenConnections.Length > 0) throw new InvalidOperationException("Правка не применена: исправьте нарушения или явно разрешите разрыв соединений (allowUnrouted).");
        return RoutingCopper.Copy(Draft);
    }
}
