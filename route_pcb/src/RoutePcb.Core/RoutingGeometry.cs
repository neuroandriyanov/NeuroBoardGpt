namespace RoutePcb.Core;

// Exact segment/copper distance tests in mm. The search grid does not replace clearance checks.
public static class RoutingGeometry
{
    private const double Epsilon = 1e-9;
    public static double PointSegment(Point2 p, Point2 a, Point2 b)
    {
        double dx = b.X - a.X, dy = b.Y - a.Y, d = dx * dx + dy * dy;
        if (d < 1e-24) return p.Distance(a);
        double t = Math.Clamp(((p.X - a.X) * dx + (p.Y - a.Y) * dy) / d, 0, 1);
        return p.Distance(new(a.X + t * dx, a.Y + t * dy));
    }
    private static double Cross(Point2 a, Point2 b, Point2 c) => (b.X - a.X) * (c.Y - a.Y) - (b.Y - a.Y) * (c.X - a.X);
    public static double SegmentDistance(Point2 a, Point2 b, Point2 c, Point2 d)
    {
        if (Math.Max(a.X, b.X) + Epsilon >= Math.Min(c.X, d.X) && Math.Max(c.X, d.X) + Epsilon >= Math.Min(a.X, b.X) &&
            Math.Max(a.Y, b.Y) + Epsilon >= Math.Min(c.Y, d.Y) && Math.Max(c.Y, d.Y) + Epsilon >= Math.Min(a.Y, b.Y))
        {
            double x = Cross(a, b, c), y = Cross(a, b, d), z = Cross(c, d, a), w = Cross(c, d, b);
            if (((x <= Epsilon && y >= -Epsilon) || (y <= Epsilon && x >= -Epsilon)) &&
                ((z <= Epsilon && w >= -Epsilon) || (w <= Epsilon && z >= -Epsilon))) return 0;
        }
        return Math.Min(Math.Min(PointSegment(a, c, d), PointSegment(b, c, d)), Math.Min(PointSegment(c, a, b), PointSegment(d, a, b)));
    }
    public static bool InRing(Point2 p, Point2[] ring)
    {
        bool inside = false;
        for (int i = 0, j = ring.Length - 1; i < ring.Length; j = i++)
        {
            var a = ring[i]; var b = ring[j];
            if ((a.Y > p.Y) != (b.Y > p.Y) && p.X < (b.X - a.X) * (p.Y - a.Y) / (b.Y - a.Y) + a.X) inside = !inside;
        }
        return inside;
    }
    public static bool InArea(Point2 p, Shape s) => InRing(p, s.Points) && !s.Windows.Any(w => InRing(p, w));
    public static double RingDistance(Point2 a, Point2 b, Point2[] ring, bool closed)
    {
        double distance = double.PositiveInfinity;
        for (int i = 1; i < ring.Length; i++) distance = Math.Min(distance, SegmentDistance(a, b, ring[i - 1], ring[i]));
        if (closed && ring.Length > 1) distance = Math.Min(distance, SegmentDistance(a, b, ring[^1], ring[0]));
        return distance;
    }
    public static double CopperDistance(Point2 a, Point2 b, Shape s)
    {
        if (s.Kind == "circle") return Math.Max(0, PointSegment(s.Points[0], a, b) - s.Diameter / 2);
        bool area = s.Kind == "polygon" || s.Role == "plane" || (s.Role == "keepout" && s.Points.Length > 2 && s.Points[0].Distance(s.Points[^1]) < Epsilon);
        if (area && (InArea(a, s) || InArea(b, s))) return 0;
        double distance = RingDistance(a, b, s.Points, area);
        foreach (var hole in s.Windows) distance = Math.Min(distance, RingDistance(a, b, hole, true));
        return Math.Max(0, distance - s.Width / 2);
    }
}

internal sealed class RoutingSpace
{
    private readonly Board board;
    private readonly Shape[] obstacles;
    private readonly Dictionary<(int X, int Y), List<int>> buckets = [];
    private readonly int[] visits;
    private int stamp;
    private const double BucketSize = 2;
    private readonly IReadOnlyDictionary<string, NetRoutingRules> rules;
    private readonly double maxClearance;
    private readonly bool viaMode;
    public RoutingSpace(Board board, string layer, IReadOnlyDictionary<string, NetRoutingRules> rules, bool viaMode = false, bool planeClearances = false)
    {
        this.board = board; this.rules = rules; this.viaMode = viaMode;
        maxClearance = rules.Values.Select(r => r.Clearance).Concat(board.Shapes.Select(s => s.CopperClearance ?? 0)).DefaultIfEmpty(0).Max();
        obstacles = board.Shapes.Where(s => (s.Layer == layer || s.Layer == "signal" || s.Layer == "pcb") &&
            (s.Role is "pad" or "wire" or "via" or "plane" || (s.Role == "keepout" && s.KeepoutKind != (viaMode ? "wire_keepout" : "via_keepout"))) && !(planeClearances && s.Role == "plane")).ToArray();
        visits = new int[obstacles.Length];
        for (int i = 0; i < obstacles.Length; i++)
        {
            var b = obstacles[i].Bounds;
            for (int x = Cell(b.X); x <= Cell(b.X + b.Width); x++)
                for (int y = Cell(b.Y); y <= Cell(b.Y + b.Height); y++)
                {
                    if (!buckets.TryGetValue((x, y), out var list)) buckets[(x, y)] = list = [];
                    list.Add(i);
                }
        }
    }
    private static int Cell(double x) => (int)Math.Floor(x / BucketSize);
    public bool Clear(Point2 a, Point2 b, string net, NetRoutingRules current, string? escapePin = null)
    {
        double radius = current.Width / 2, edgeMargin = radius + (board.CopperEdgeClearance ?? current.Clearance);
        // Board boundaries are closed areas, including any exported windows/cutouts.
        if (!board.Boundaries.Any(s => RoutingGeometry.InArea(a, s) && RoutingGeometry.InArea(b, s))) return false;
        foreach (var boundary in board.Boundaries)
        {
            if (RoutingGeometry.RingDistance(a, b, boundary.Points, true) < edgeMargin - 1e-9) return false;
            foreach (var hole in boundary.Windows)
                if (RoutingGeometry.RingDistance(a, b, hole, true) < edgeMargin - 1e-9) return false;
        }
        double reach = radius + Math.Max(current.Clearance, maxClearance);
        if (++stamp == int.MaxValue) { Array.Clear(visits); stamp = 1; }
        for (int x = Cell(Math.Min(a.X, b.X) - reach); x <= Cell(Math.Max(a.X, b.X) + reach); x++)
            for (int y = Cell(Math.Min(a.Y, b.Y) - reach); y <= Cell(Math.Max(a.Y, b.Y) + reach); y++)
            {
                if (!buckets.TryGetValue((x, y), out var list)) continue;
                foreach (int id in list)
                {
                    if (visits[id] == stamp) continue; visits[id] = stamp;
                    var shape = obstacles[id];
                    if (shape.Role == "keepout" && !shape.Forbids(net, viaMode ? "via" : "wire")) continue;
                    bool own = shape.Net == net && shape.Role != "keepout";
                    if (own && (viaMode ? shape.Role is not "pad" and not "via" : shape.Role != "pad" || shape.Component + "-" + shape.Pin == escapePin)) continue;
                    double clearance = own && !viaMode ? 0 : shape.Net != null && rules.TryGetValue(shape.Net, out var other) ? Math.Max(current.Clearance, other.Clearance) : current.Clearance;
                    if (shape.Role == "keepout" && shape.CopperClearance is { } gap) clearance = gap;
                    // A zero-margin keepout still forbids copper touching its boundary.
                    if (shape.Role == "keepout" && clearance == 0 && RoutingGeometry.CopperDistance(a, b, shape) <= radius + 1e-9) return false;
                    if (RoutingGeometry.CopperDistance(a, b, shape) < radius + clearance - 1e-9) return false;
                }
            }
        return true;
    }
}
