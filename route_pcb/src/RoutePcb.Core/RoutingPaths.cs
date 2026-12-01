namespace RoutePcb.Core;

internal sealed record EscapePort(int Terminal, int Layer, string Pin, Point2 Center, Point2 End, Point2 Direction);

// All geometric edits are followed by capsule/clearance checks. Pad escape segments are locked.
internal static class RoutingPaths
{
    public static readonly Point2[] Directions = Enumerable.Range(0, 8).Select(i => new Point2(Math.Cos(i * Math.PI / 4), Math.Sin(i * Math.PI / 4))).ToArray();
    public static Point2 Add(Point2 a, Point2 b) => new(a.X + b.X, a.Y + b.Y);
    public static Point2 Sub(Point2 a, Point2 b) => new(a.X - b.X, a.Y - b.Y);
    public static Point2 Scale(Point2 a, double s) => new(a.X * s, a.Y * s);
    public static double Dot(Point2 a, Point2 b) => a.X * b.X + a.Y * b.Y;
    public static Point2 Unit(Point2 a) => Scale(a, 1 / Math.Max(1e-20, a.Distance(default)));
    public static bool TurnOK(Point2 a, Point2 b) => Dot(Unit(a), Unit(b)) >= Math.Sqrt(.5) - 1e-7;
    public static double Octile(Point2 a, Point2 b) { double x = Math.Abs(a.X - b.X), y = Math.Abs(a.Y - b.Y); return Math.Max(x, y) + (Math.Sqrt(2) - 1) * Math.Min(x, y); }
    public static bool Octilinear(Point2 a, Point2 b) { var d = Sub(b, a); return Math.Min(Math.Min(Math.Abs(d.X), Math.Abs(d.Y)), Math.Abs(Math.Abs(d.X) - Math.Abs(d.Y))) < 1e-7; }
    public static double Length(IReadOnlyList<Point2> p) { double v = 0; for (int i = 1; i < p.Count; i++) v += p[i - 1].Distance(p[i]); return v; }
    public static double Score(Point2[] p, double bendPenalty) => Length(p) + Math.Max(0, Simplify(p).Length - 2) * bendPenalty;
    public static Point2[] Simplify(IEnumerable<Point2> source)
    {
        var result = new List<Point2>();
        foreach (var p in source)
        {
            if (result.Count > 0 && result[^1].Distance(p) < 1e-8) continue;
            while (result.Count > 1)
            {
                var a = Sub(result[^1], result[^2]); var b = Sub(p, result[^1]);
                if (Math.Abs(a.X * b.Y - a.Y * b.X) > 1e-8 || Dot(a, b) < 0) break;
                result.RemoveAt(result.Count - 1);
            }
            result.Add(p);
        }
        return result.ToArray();
    }
    public static bool Clean(Point2[] points, double minStraight)
    {
        var p = Simplify(points);
        for (int i = 1; i < p.Length - 1; i++)
            if (!TurnOK(Sub(p[i], p[i - 1]), Sub(p[i + 1], p[i]))) return false;
        for (int i = 2; i < p.Length - 1; i++) if (p[i - 1].Distance(p[i]) < minStraight - 1e-7) return false;
        return true;
    }
    public static IEnumerable<Point2[]> Connect(Point2 a, Point2 b, double dogleg = 0)
    {
        if (a.Distance(b) < 1e-8) { yield return [a]; yield break; }
        double dx = b.X - a.X, dy = b.Y - a.Y, sx = Math.Sign(dx), sy = Math.Sign(dy), diag = Math.Min(Math.Abs(dx), Math.Abs(dy));
        if (Octilinear(a, b)) yield return [a, b];
        else
        {
            yield return Simplify([a, new(a.X + sx * diag, a.Y + sy * diag), b]);
            yield return Simplify([a, new(b.X - sx * diag, b.Y - sy * diag), b]);
        }
        if (dogleg <= 0) yield break;
        // 45/orthogonal/45 doglegs absorb grid phase offsets without tiny corrective segments.
        if (Math.Abs(dx) >= Math.Abs(dy) + 2 * dogleg)
        {
            double e = (Math.Abs(dx) - Math.Abs(dy)) / 2;
            foreach (int sign in new[] { -1, 1 })
            {
                double y = (a.Y + b.Y) / 2 + sign * (Math.Abs(dy) / 2 + Math.Min(e, dogleg));
                yield return Simplify([a, new(a.X + sx * Math.Abs(y - a.Y), y), new(b.X - sx * Math.Abs(y - b.Y), y), b]);
            }
        }
        if (Math.Abs(dy) >= Math.Abs(dx) + 2 * dogleg)
        {
            double e = (Math.Abs(dy) - Math.Abs(dx)) / 2;
            foreach (int sign in new[] { -1, 1 })
            {
                double x = (a.X + b.X) / 2 + sign * (Math.Abs(dx) / 2 + Math.Min(e, dogleg));
                yield return Simplify([a, new(x, a.Y + sy * Math.Abs(x - a.X)), new(x, b.Y - sy * Math.Abs(x - b.X)), b]);
            }
        }
    }
    public static bool SegmentsClear(Point2[] p, Func<Point2, Point2, bool> clear)
    { for (int i = 1; i < p.Length; i++) if (!clear(p[i - 1], p[i])) return false; return true; }

    public static bool MatchesEscape(EscapePort port, Point2 center, Point2 next) =>
        port.Center.Distance(center) < 1e-7 && Unit(Sub(next, center)).Distance(port.Direction) < 1e-6 &&
        center.Distance(next) >= center.Distance(port.End) - 1e-7;

    public static bool ClearSegment(RoutingSpace space, Point2 a, Point2 b, string net, NetRoutingRules rule,
        EscapePort? start, EscapePort? end)
    {
        if (start == null || end == null) return space.Clear(a, b, net, rule, start?.Pin ?? end?.Pin);
        var middle = Scale(Add(start.End, end.End), .5);
        return space.Clear(a, middle, net, rule, start.Pin) && space.Clear(middle, b, net, rule, end.Pin);
    }

    public static double Grid(Board board, string kind)
    {
        double grid = board.Commands.Grids.GetValueOrDefault(kind);
        if (grid <= 0 && board.Source.Node("structure") is { } structure &&
            structure.Nodes("grid").FirstOrDefault(g => g.Value(0) == kind) is { } entry)
            grid = Numbers.Read(entry.Value(1)) * Numbers.UnitScale(structure.Node("unit")?.Value(0) ?? board.Unit);
        return grid;
    }

    public static EscapePort[] Ports(Board board, string net, string[] pins, Layer[] layers, RoutingSpace[] spaces, NetRoutingRules rule, double exit)
    {
        var ports = new List<EscapePort>();
        var pads = board.Components.SelectMany(c => c.Pads.Select(p => (Key: c.Reference + "-" + p.Id, Pad: p, Component: c))).ToDictionary(p => p.Key);
        for (int t = 0; t < pins.Length; t++)
        {
            var entry = pads[pins[t]];
            var center = entry.Pad.Position;
            for (int l = 0; l < layers.Length; l++)
            {
                if (layers[l].Nets.Length > 0 && !layers[l].Nets.Contains(net)) continue;
                var shapes = board.Shapes.Where(s => s.Role == "pad" && s.Component + "-" + s.Pin == pins[t] && (s.Layer == layers[l].Name || s.Layer == "signal")).ToArray();
                if (shapes.Length == 0) continue;
                var shape = shapes.OrderByDescending(s => s.Bounds.Width * s.Bounds.Height).First();
                Point2[] directions;
                if (shape.Kind == "circle") directions = Directions;
                else
                {
                    var edges = shape.Points.Select((p, i) => Sub(shape.Points[(i + 1) % shape.Points.Length], p)).Where(p => p.Distance(default) > 1e-7).OrderByDescending(p => p.Distance(default)).ToArray();
                    if (edges.Length == 0) continue;
                    var axis = Unit(edges[0]); var normal = new Point2(-axis.Y, axis.X);
                    double along = shape.Points.Max(p => Dot(p, axis)) - shape.Points.Min(p => Dot(p, axis));
                    double across = shape.Points.Max(p => Dot(p, normal)) - shape.Points.Min(p => Dot(p, normal));
                    // A square land has no preferred lead axis. Use board-aligned
                    // 45-degree exits even when the component itself is rotated.
                    directions = along > across * 1.2 ? [axis, Scale(axis, -1)] : Directions;
                    // Two-terminal lands are often wider across the body than
                    // along the leads. Retain the old exits and also admit the
                    // actual lead axis, subject to the same geometry checks.
                    if (entry.Component.Pads.Length == 2)
                    {
                        var other = entry.Component.Pads.First(p => p.Id != entry.Pad.Id).Position;
                        if (center.Distance(other) > 1e-7)
                        {
                            var lead = Unit(Sub(center, other));
                            if (Directions.Any(d => d.Distance(lead) < 1e-7))
                                directions = directions.Concat(new[] { lead, Scale(lead, -1) }).Distinct().ToArray();
                        }
                    }
                }
                foreach (var dir in directions)
                {
                    double edge = shapes.Max(s => s.Kind == "circle" ? Dot(Sub(s.Points[0], center), dir) + s.Diameter / 2 : s.Points.Max(p => Dot(Sub(p, center), dir)) + s.Width / 2);
                    // The free search node must clear the pad with the entire trace
                    // capsule, even when the trace radius exceeds the requested lead.
                    var end = Add(center, Scale(dir, Math.Max(0, edge) + Math.Max(exit, rule.Width / 2 + 1e-7)));
                    if (spaces[l].Clear(center, end, net, rule, pins[t]) && spaces[l].Clear(end, end, net, rule))
                        ports.Add(new(t, l, pins[t], center, end, dir));
                }
            }
        }
        return ports.ToArray();
    }

    public static IEnumerable<EscapePort> CopperPorts(string net, ManualConnectivity connectivity, int terminals,
        Layer[] layers, RoutingSpace[] spaces, NetRoutingRules rule, CancellationToken token)
    {
        foreach (var (group, shape) in connectivity.RoutingCopper())
        {
            token.ThrowIfCancellationRequested();
            if (group >= terminals) continue;
            for (int l = 0; l < layers.Length; l++)
            {
                if (shape.Layer != layers[l].Name && shape.Layer is not ("signal" or "pcb")) continue;
                if (layers[l].Nets.Length > 0 && !layers[l].Nets.Contains(net)) continue;
                foreach (var point in shape.Points)
                    if (spaces[l].Clear(point, point, net, rule)) yield return new(group, l, "", point, point, default);
            }
        }
    }

    // Lock endpoints and the first/last escape directions, remove grid zigzags with legal 45° links.
    public static Point2[] Smooth(Point2[] raw, Func<Point2, Point2, bool> clear, double minStraight, double penalty,
        bool startPad, bool endPad, CancellationToken token, Func<bool> timeExpired)
    {
        var p = Simplify(raw);
        int first = startPad ? 1 : 0;
        for (int pass = 0; pass < 3; pass++)
        {
            bool changed = false;
            for (int i = first; i < p.Length - 2 - (endPad ? 1 : 0); i++)
            {
                token.ThrowIfCancellationRequested();
                int last = p.Length - 1 - (endPad ? 1 : 0);
                for (int j = last; j > i + 1; j--)
                {
                    if (timeExpired()) return p;
                    var old = p[i..(j + 1)];
                    Point2[]? best = null; double score = Score(old, penalty);
                    foreach (var link in Connect(p[i], p[j], minStraight))
                    {
                        if (link.Length < 2 || Score(link, penalty) > score + 1e-8 || !SegmentsClear(link, clear)) continue;
                        if (i > 0 && !TurnOK(Sub(p[i], p[i - 1]), Sub(link[1], link[0]))) continue;
                        if (j < p.Length - 1 && !TurnOK(Sub(link[^1], link[^2]), Sub(p[j + 1], p[j]))) continue;
                        // Short segments can be removed by later spans; never introduce new ones.
                        if (!Clean(link, minStraight)) continue;
                        if (!Clean(Simplify(p.Take(i).Concat(link).Concat(p.Skip(j + 1))), minStraight)) continue;
                        if (link.Length >= old.Length && Length(link) >= Length(old) - 1e-7) continue;
                        score = Score(link, penalty); best = link;
                    }
                    if (best == null) continue;
                    p = Simplify(p.Take(i).Concat(best).Concat(p.Skip(j + 1))); changed = true; break;
                }
            }
            if (!changed) break;
        }
        return p;
    }
    public static double UnionLength(IEnumerable<RoutedWire> wires) => wires.GroupBy(w => w.Layer).Sum(g => Union(g.Select(w => w.Points)));
    private static double Union(IEnumerable<Point2[]> paths)
    {
        var lines = new List<(Point2 Dir, double Offset, List<(double Start, double End)> Intervals)>();
        foreach (var path in paths.Select(Simplify)) for (int i = 1; i < path.Length; i++)
        {
            var a = path[i - 1]; var b = path[i]; if (a.X > b.X || (a.X == b.X && a.Y > b.Y)) (a, b) = (b, a);
            if (a.Distance(b) < 1e-9) continue; var dir = Unit(Sub(b, a)); double offset = dir.X * a.Y - dir.Y * a.X;
            int index = lines.FindIndex(l => l.Dir.Distance(dir) < 1e-10 && Math.Abs(l.Offset - offset) < 1e-9);
            if (index < 0) { index = lines.Count; lines.Add((dir, offset, [])); }
            lines[index].Intervals.Add((Dot(a, dir), Dot(b, dir)));
        }
        double length = 0;
        foreach (var line in lines)
        {
            double start = double.NaN, end = double.NaN;
            foreach (var v in line.Intervals.OrderBy(v => v.Start))
                if (double.IsNaN(start)) { start = v.Start; end = v.End; }
                else if (v.Start <= end + 1e-9) end = Math.Max(end, v.End);
                else { length += end - start; start = v.Start; end = v.End; }
            length += end - start;
        }
        return length;
    }
}
