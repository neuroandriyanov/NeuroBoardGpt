namespace RoutePcb.Core;

public sealed record ContactThresholds(double GapMm, double MinimumWidthMm, double ToleranceMm);
public sealed record ContactObjects(int Pads, int Vias, int Wires, int NonPathWires, int PadsWithCenteredWire,
    int ViasWithCenteredWire, IReadOnlyDictionary<string, int> WiresByStatus);
public sealed record CopperContact(string Id, string Layer, string Net, string Kind, string Status, string WireId,
    string OtherId, int Segment, int? OtherSegment, Point2 AtMm, Point2? CenterMm, double GapMm,
    double OverlapMm, double? RequiredMm, Point2[]? EdgePointsMm)
{
    public bool IsDefect => Status is "tangent" or "shallow" or "off_center" or "near_gap";
}
public sealed record ContactAudit(ContactThresholds Thresholds, ContactObjects Objects,
    IReadOnlyDictionary<string, Dictionary<string, int>> Counts,
    IReadOnlyDictionary<string, Dictionary<string, Dictionary<string, int>>> Layers, CopperContact[] Entries);

public static class CopperContacts
{
    private const double Tolerance = .0000021;
    private static readonly string[] Statuses = ["centered", "joined", "tangent", "shallow", "off_center", "near_gap", "covered"];
    private static readonly string[] Kinds = ["pad", "via", "wire"];

    private sealed record Piece(Shape Shape, string Id, int Index, Point2 A, Point2 B, double Radius, Bounds2 Bounds)
    {
        public bool IsSegment => Index >= 0;
        public Piece Cap(Point2 vertex, double radius) => this with { A = vertex, B = vertex, Radius = radius };
    }
    private sealed record Hit(Piece First, Piece Second, double Gap);
    private sealed class Grid
    {
        private readonly Dictionary<(int X, int Y), List<Piece>> cells = [];
        private static int Coordinate(double value) => (int)Math.Floor(value / 4);
        private static IEnumerable<(int, int)> Cells(Bounds2 bounds)
        {
            for (int x = Coordinate(bounds.X); x <= Coordinate(bounds.X + bounds.Width); x++)
                for (int y = Coordinate(bounds.Y); y <= Coordinate(bounds.Y + bounds.Height); y++)
                    yield return (x, y);
        }
        public void Add(Piece piece)
        {
            foreach (var key in Cells(piece.Bounds))
            {
                if (!cells.TryGetValue(key, out var list)) cells[key] = list = [];
                list.Add(piece);
            }
        }
        public IEnumerable<Piece> Near(Bounds2 bounds) => Cells(bounds).Where(cells.ContainsKey)
            .SelectMany(key => cells[key]).Distinct().Where(p => Intersects(p.Bounds, bounds));
    }

    private static bool Intersects(Bounds2 a, Bounds2 b) => a.X <= b.X + b.Width && b.X <= a.X + a.Width &&
        a.Y <= b.Y + b.Height && b.Y <= a.Y + a.Height;
    private static bool OnLayer(Shape shape, string layer) => shape.Layer == layer || shape.Layer is "signal" or "pcb";
    private static string ObjectId(Shape shape) => shape.Role == "pad" ? $"{shape.Component}-{shape.Pin}" : shape.Id!;
    private static bool HasAxis(Shape shape) => shape.Role == "wire" && shape.Kind == "path" && shape.Width > 0 &&
        shape.Points.Zip(shape.Points.Skip(1)).Any(pair => pair.First.Distance(pair.Second) > 1e-12);

    private static IEnumerable<Piece> Pieces(Shape shape)
    {
        string id = ObjectId(shape);
        if (HasAxis(shape))
        {
            for (int i = 0; i + 1 < shape.Points.Length; i++)
            {
                Point2 a = shape.Points[i], b = shape.Points[i + 1];
                double r = shape.Width / 2;
                if (a.Distance(b) > 1e-12) yield return new(shape, id, i, a, b, r, Bounds2.From([a, b]).Inflate(r));
            }
        }
        else
            yield return new(shape, id, -1, shape.Points[0], shape.Points[0],
                shape.Kind == "circle" ? shape.Diameter / 2 : shape.Width / 2, shape.Bounds);
    }

    private static double Gap(Piece wire, Piece other)
    {
        if (other.IsSegment || other.Shape.Kind == "circle")
            return RoutingGeometry.SegmentDistance(wire.A, wire.B, other.A, other.B) - wire.Radius - other.Radius;
        double axisGap = RoutingGeometry.CopperDistance(wire.A, wire.B, other.Shape with { Width = 0 });
        return axisGap - wire.Radius - other.Radius;
    }

    internal static Point2 Project(Point2 point, Point2 a, Point2 b)
    {
        double x = b.X - a.X, y = b.Y - a.Y, length = x * x + y * y;
        if (length <= 1e-24) return a;
        double t = Math.Clamp(((point.X - a.X) * x + (point.Y - a.Y) * y) / length, 0, 1);
        return new(a.X + t * x, a.Y + t * y);
    }
    private static Point2 Mix(Point2 a, Point2 b, double t) => new(a.X + (b.X - a.X) * t, a.Y + (b.Y - a.Y) * t);
    private static (Point2, Point2) Closest(Point2 a, Point2 b, Point2 c, Point2 d) =>
        new[] { (a, Project(a, c, d)), (b, Project(b, c, d)), (Project(c, a, b), c), (Project(d, a, b), d) }
            .MinBy(pair => pair.Item1.Distance(pair.Item2));

    private static (Point2, Point2) Axes(Hit hit)
    {
        var a = hit.First; var b = hit.Second;
        if (b.IsSegment || b.Shape.Kind == "circle") return Closest(a.A, a.B, b.A, b.B);
        IEnumerable<(Point2, Point2)> Edges(Point2[] points, bool closed) =>
            points.Zip(points.Skip(1).Concat(closed ? [points[0]] : []));
        return Edges(b.Shape.Points, b.Shape.Kind == "polygon").Concat(b.Shape.Windows.SelectMany(w => Edges(w, true)))
            .Select(edge => Closest(a.A, a.B, edge.Item1, edge.Item2)).MinBy(pair => pair.Item1.Distance(pair.Item2));
    }
    private static (Point2 A, Point2 B) Edges(Hit hit)
    {
        var (a, b) = Axes(hit);
        double d = a.Distance(b);
        return d <= Tolerance ? (a, b) : (Mix(a, b, hit.First.Radius / d), Mix(b, a, hit.Second.Radius / d));
    }
    private static Point2[] Ribbon(Point2 a, Point2 b, double radius)
    {
        double d = a.Distance(b);
        if (d <= Tolerance) return [a, a, b, b];
        double x = (a.Y - b.Y) * radius / d, y = (b.X - a.X) * radius / d;
        return [new(a.X + x, a.Y + y), new(a.X - x, a.Y - y), new(b.X + x, b.Y + y), new(b.X - x, b.Y - y)];
    }

    private static bool HoldsWidth(Hit hit, double halfWidth)
    {
        var a = hit.First; var b = hit.Second;
        if (a.Radius + Tolerance < halfWidth || b.Radius + Tolerance < halfWidth) return false;
        var (p, q) = Axes(hit);
        var edge = Ribbon(p, q, halfWidth);
        // Both end discs fit. The two convex strokes carry the strip when they overlap along both sides.
        bool Side(Point2 start, Point2 end)
        {
            bool In(Piece s, Point2 v) => RoutingGeometry.PointSegment(v, s.A, s.B) <= s.Radius + Tolerance;
            if (In(a, end) || In(b, start)) return true;
            double low = 0, high = 1;
            for (int i = 0; i < 30; i++)
            {
                double mid = (low + high) / 2;
                if (In(a, Mix(start, end, mid))) low = mid;
                else high = mid;
            }
            return In(b, Mix(start, end, low));
        }
        return Side(edge[0], edge[2]) && Side(edge[1], edge[3]);
    }

    private static bool IsConvex(Point2[] points)
    {
        int direction = 0;
        for (int i = 0; i < points.Length; i++)
        {
            Point2 a = points[i], b = points[(i + 1) % points.Length], c = points[(i + 2) % points.Length];
            double turn = (b.X - a.X) * (c.Y - b.Y) - (b.Y - a.Y) * (c.X - b.X);
            if (Math.Abs(turn) <= 1e-12) continue;
            if (direction != 0 && direction != Math.Sign(turn)) return false;
            direction = Math.Sign(turn);
        }
        return direction != 0;
    }

    private static bool Covered(Hit hit, Grid grid, double halfWidth)
    {
        var (a, b) = Edges(hit);
        var rectangle = Ribbon(a, b, halfWidth);
        return grid.Near(Bounds2.From(rectangle)).Any(piece =>
            (piece.Id != hit.First.Id || piece.Shape.Role != hit.First.Shape.Role) &&
            (piece.Id != hit.Second.Id || piece.Shape.Role != hit.Second.Shape.Role) &&
            (piece.IsSegment || piece.Shape.Kind == "circle"
                ? rectangle.All(p => RoutingGeometry.PointSegment(p, piece.A, piece.B) <= piece.Radius + Tolerance)
                : piece.Shape.Kind == "polygon" && piece.Shape.Windows.Length == 0 && IsConvex(piece.Shape.Points) &&
                  rectangle.All(p => RoutingGeometry.CopperDistance(p, p, piece.Shape) <= Tolerance)));
    }

    private static IEnumerable<Hit[]> Encounters(Dictionary<(int, int), Hit> hits, double margin)
    {
        var remaining = hits.Where(entry => entry.Value.Gap <= margin).ToDictionary();
        while (remaining.Count > 0)
        {
            var first = remaining.First();
            remaining.Remove(first.Key);
            var group = new List<Hit>();
            var pending = new Stack<KeyValuePair<(int, int), Hit>>();
            pending.Push(first);
            while (pending.TryPop(out var entry))
            {
                var (i, j) = entry.Key;
                Hit hit = entry.Value;
                group.Add(hit);
                foreach (var (di, dj) in new[] { (-1, 0), (1, 0), (0, -1), (0, 1) })
                {
                    var key = (i + di, j + dj);
                    if (!remaining.TryGetValue(key, out Hit? next)) continue;
                    bool firstMoves = di != 0;
                    Piece moving = firstMoves ? hit.First : hit.Second;
                    Piece nextMoving = firstMoves ? next.First : next.Second;
                    Piece stationary = firstMoves ? hit.Second : hit.First;
                    Piece cap = moving.Cap(di + dj > 0 ? moving.B : moving.A, Math.Min(moving.Radius, nextMoving.Radius));
                    double gap = Gap(cap, stationary);
                    if (firstMoves && stationary.Index < 0) gap = Math.Min(gap, Gap(cap, next.Second));
                    if (gap > margin) continue;
                    remaining.Remove(key);
                    pending.Push(new(key, next));
                }
            }
            yield return group.ToArray();
        }
    }

    private static string Classify(Hit[] group, Point2? center, double halfWidth)
    {
        if (center is { } c && group.Any(h => RoutingGeometry.PointSegment(c, h.First.A, h.First.B) <= Tolerance)) return "centered";
        if (center == null && group.Any(h => RoutingGeometry.SegmentDistance(h.First.A, h.First.B, h.Second.A, h.Second.B) <= Tolerance)) return "joined";
        double gap = group.Min(hit => hit.Gap);
        if (gap >= -Tolerance) return "tangent";
        if (center == null) return group.Any(h => HoldsWidth(h, halfWidth)) ? "joined" : "shallow";
        return -gap + Tolerance < halfWidth ? "shallow" : "off_center";
    }

    private static IEnumerable<Shape> Copper(Board board) => board.Shapes.Where(s => s.Points.Length > 0 &&
        (s.Role == "pad" || s.Id != null && s.Role is "via" or "wire"));

    internal static IEnumerable<CopperContact> ScanNet(Board board, string net, ContactThresholds thresholds) =>
        Find(board, Copper(board).Where(shape => shape.Net == net).ToArray(), thresholds);

    private static IEnumerable<CopperContact> Find(Board board, Shape[] shapes, ContactThresholds thresholds)
    {
        double gapLimit = thresholds.GapMm, minWidth = thresholds.MinimumWidthMm;
        var centers = board.Components.SelectMany(c => c.Pads.Select(p => (Id: $"{c.Reference}-{p.Id}", p.Position)))
            .GroupBy(p => p.Id).ToDictionary(p => p.Key, p => p.First().Position);
        foreach (var layer in board.Layers)
        foreach (var net in shapes.Where(s => s.Net != null && OnLayer(s, layer.Name)).GroupBy(s => s.Net!))
        {
            var grid = new Grid();
            var pieces = net.SelectMany(Pieces).ToArray();
            foreach (var piece in pieces) grid.Add(piece);
            var pairs = new Dictionary<(string, string, string), Dictionary<(int, int), Hit>>();
            foreach (var first in pieces.Where(p => p.IsSegment))
            foreach (var second in grid.Near(first.Bounds.Inflate(gapLimit + Tolerance)))
            {
                if (second.Shape.Role == "wire" && (!second.IsSegment || StringComparer.Ordinal.Compare(first.Id, second.Id) >= 0)) continue;
                double gap = Gap(first, second);
                if (gap > Tolerance && gap + Tolerance >= gapLimit) continue;
                var key = (first.Id, second.Shape.Role, second.Id);
                if (!pairs.TryGetValue(key, out var hits)) pairs[key] = hits = [];
                var indices = (first.Index, second.Index);
                if (!hits.TryGetValue(indices, out Hit? old) || gap < old.Gap) hits[indices] = new(first, second, gap);
            }
            foreach (var hits in pairs.Values)
            foreach (Hit[] nearby in Encounters(hits, Math.Max(gapLimit, Tolerance)))
            {
                Hit representative = nearby[0];
                Piece target = representative.Second;
                Point2? center = target.Shape.Role switch
                {
                    "wire" => null, "via" => target.Shape.ViaPosition ?? target.A,
                    _ => centers.TryGetValue(target.Id, out var position) ? position : target.Bounds.Center
                };
                var physical = Encounters(nearby.ToDictionary(h => (h.First.Index, h.Second.Index)), Tolerance)
                    .Select(group => (Hit: group.MinBy(h => h.Gap)!, Status: Classify(group, center, minWidth / 2))).ToArray();
                if (physical.Length == 0)
                {
                    var exposed = nearby.OrderBy(h => h.Gap).FirstOrDefault(h => !Covered(h, grid, minWidth / 2));
                    physical = [(exposed ?? nearby.MinBy(h => h.Gap)!, exposed == null ? "covered" : "near_gap")];
                }
                foreach (var (hit, status) in physical)
                {
                    bool near = status is "near_gap" or "covered";
                    var (a, b) = near ? Edges(hit) : Axes(hit);
                    Point2 at = near || center == null ? Mix(a, b, .5) : Project(center.Value, hit.First.A, hit.First.B);
                    yield return new("", layer.Name, net.Key, hit.Second.Shape.Role, status, hit.First.Id, hit.Second.Id,
                        hit.First.Index, hit.Second.IsSegment ? hit.Second.Index : null, at, center,
                        Math.Round(Math.Max(0, hit.Gap), 6), Math.Round(Math.Max(0, -hit.Gap), 6),
                        status == "near_gap" ? gapLimit : status == "shallow" ? (center == null ? minWidth : minWidth / 2) : null,
                        near ? [a, b] : null);
                }
            }
        }
    }

    public static ContactAudit Scan(Board board)
    {
        double gapLimit = board.Clearance is >= 0 and < double.PositiveInfinity ? board.Clearance.Value : .2;
        double minWidth = board.Width is > 0 and < double.PositiveInfinity ? board.Width.Value : .2;
        var thresholds = new ContactThresholds(gapLimit, minWidth, Tolerance);
        Shape[] shapes = Copper(board).ToArray();
        var order = board.Layers.Select((layer, index) => (layer.Name, index)).ToDictionary(l => l.Name, l => l.index);
        var sorted = Find(board, shapes, thresholds).OrderBy(row => order[row.Layer]).ThenBy(row => row.WireId, StringComparer.Ordinal)
            .ThenBy(row => row.Kind, StringComparer.Ordinal).ThenBy(row => row.OtherId, StringComparer.Ordinal)
            .ThenBy(row => row.Segment).ThenBy(row => row.OtherSegment)
            .Select((row, index) => row with { Id = (index + 1).ToString(System.Globalization.CultureInfo.InvariantCulture) }).ToArray();
        Dictionary<string, Dictionary<string, int>> Counts(IEnumerable<CopperContact> rows)
        {
            var result = Kinds.ToDictionary(kind => kind, _ => Statuses.ToDictionary(status => status, _ => 0));
            foreach (var row in rows) result[row.Kind][row.Status]++;
            return result;
        }
        int Centered(string kind) => sorted.Where(row => row.Kind == kind && row.Status == "centered").Select(row => row.OtherId).Distinct().Count();
        var wired = shapes.Where(s => s.Role == "wire").ToArray();
        var objects = new ContactObjects(board.Components.Sum(c => c.Pads.Length),
            shapes.Where(s => s.Role == "via").Select(s => s.Id).Distinct().Count(), wired.Length,
            wired.Count(s => !HasAxis(s)), Centered("pad"), Centered("via"),
            Statuses.ToDictionary(status => status, status => sorted.Where(row => row.Status == status)
                .SelectMany(row => row.Kind == "wire" ? new[] { row.WireId, row.OtherId } : [row.WireId]).Distinct().Count()));
        var layers = sorted.GroupBy(row => row.Layer).ToDictionary(g => g.Key, g => Counts(g));
        foreach (var layer in board.Layers) layers.TryAdd(layer.Name, Counts([]));
        return new(thresholds, objects, Counts(sorted), layers, sorted);
    }
}
