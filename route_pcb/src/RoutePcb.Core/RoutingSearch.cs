using System.Diagnostics;
using static RoutePcb.Core.RoutingPaths;

namespace RoutePcb.Core;

internal sealed class RoutingSearchLimit(string message) : Exception(message);
internal sealed record TrialRoute(RoutedWire[] Wires, RoutedVia[] Vias);

internal sealed class RoutingSearch
{
    private sealed record Link(int Port, long Node, Point2[] Points, int Direction, double Cost,
        Point2[]? Fanout = null, RoutedVia? Via = null);
    private sealed record Node(long Key, double Cost, Node? Previous, Link Root, RoutedVia? Via = null);
    private sealed record Found(int Target, TrialRoute Route, double Cost);
    private readonly string net;
    private readonly NetRoutingRules rule;
    private readonly Layer[] layers;
    private readonly RoutingSpace[] spaces;
    private readonly EscapePort[] ports;
    private readonly RoutingOrderOptions options;
    private readonly RoutingVias viaEngine;
    private readonly ViaStyle[] styles;
    private readonly bool withVias;
    private readonly CancellationToken token;
    private readonly double step, ox, oy;
    private readonly int nx, ny;
    private readonly int[] minRun;
    private readonly long area;
    private readonly Stopwatch watch = Stopwatch.StartNew();
    private readonly double milliseconds;
    private readonly double heuristicWeight;
    private readonly double viaGrid;
    private readonly Dictionary<long, bool> valid = [];
    private readonly Dictionary<long, RoutedVia?> viaCache = [];
    private readonly List<Link> links = [];
    private bool linksBuilt;
    public long Expanded { get; private set; }
    public string Failure { get; private set; } = "Путь на выбранной сетке не найден.";
    public string? LimitReason { get; private set; }

    public RoutingSearch(Board board, string net, NetRoutingRules rule, Layer[] layers, RoutingSpace[] spaces, EscapePort[] ports, double step, RoutingOrderOptions options, RoutingVias viaEngine, ViaStyle[] styles, bool withVias, double milliseconds, CancellationToken token, double heuristicWeight = 1)
    {
        this.net = net; this.rule = rule; this.layers = layers; this.spaces = spaces; this.ports = ports; this.step = step; this.options = options; this.viaEngine = viaEngine; this.styles = styles; this.withVias = withVias; this.milliseconds = milliseconds; this.token = token;
        this.heuristicWeight = heuristicWeight;
        viaGrid = RoutingPaths.Grid(board, "via");
        ox = Math.Floor(board.Bounds.X / step) * step; oy = Math.Floor(board.Bounds.Y / step) * step;
        nx = checked((int)Math.Ceiling(board.Bounds.Width / step) + 3); ny = checked((int)Math.Ceiling(board.Bounds.Height / step) + 3); area = (long)nx * ny;
        minRun = Directions.Select((_, d) => Math.Max(1,
            (int)Math.Ceiling(options.MinStraightMm / (step * (d % 2 == 0 ? 1 : Math.Sqrt(2))) - 1e-8))).ToArray();
    }
    private long Id(int x, int y, int layer) => (long)layer * area + (long)y * nx + x;
    private Point2 Point(long id) => new(ox + (id % area % nx) * step, oy + (id % area / nx) * step);
    private int Layer(long id) => (int)(id / area);
    private bool Clear(long id)
    {
        if (!valid.TryGetValue(id, out bool ok)) valid[id] = ok = spaces[Layer(id)].Clear(Point(id), Point(id), net, rule);
        return ok;
    }
    private bool TimeExpired() => watch.Elapsed.TotalMilliseconds >= milliseconds;
    private void CheckTime()
    {
        token.ThrowIfCancellationRequested();
        if (TimeExpired()) throw new RoutingSearchLimit("Лимит времени попытки.");
    }
    private void Budget()
    {
        CheckTime();
        if (Expanded >= options.MaxExpandedNodes) throw new RoutingSearchLimit($"Лимит поиска: {options.MaxExpandedNodes} узлов на попытку.");
    }
    private static int Direction(Point2 a, Point2 b) => ((int)Math.Round(Math.Atan2(b.Y - a.Y, b.X - a.X) / (Math.PI / 4)) + 8) % 8;
    private void BuildLinks()
    {
        int reach = Math.Max(2, (int)Math.Ceiling((2 * options.MinStraightMm + 2 * step) / step));
        for (int i = 0; i < ports.Length; i++)
        {
            CheckTime(); var port = ports[i];
            int cx = (int)Math.Round((port.End.X - ox) / step), cy = (int)Math.Round((port.End.Y - oy) / step);
            var candidates = new HashSet<(int X, int Y)>();
            for (int dx = -1; dx <= 1; dx++) for (int dy = -1; dy <= 1; dy++) candidates.Add((cx + dx, cy + dy));
            foreach (var dir in Directions) for (int shift = -1; shift <= 1; shift++)
                candidates.Add((cx + (int)Math.Round(dir.X * reach) + shift, cy + (int)Math.Round(dir.Y * reach) - shift));
            foreach (var (x, y) in candidates)
            {
                if (x < 0 || x >= nx || y < 0 || y >= ny) continue;
                long id = Id(x, y, port.Layer); if (!Clear(id)) continue;
                foreach (var line in Connect(port.End, Point(id), options.MinStraightMm))
                {
                    var full = Simplify(new[] { port.Center }.Concat(line));
                    if (full.Length == 1 && port.Pin.Length != 0 || !Clean(full, options.MinStraightMm)) continue;
                    if (full.Length > 2 && full[^2].Distance(full[^1]) < options.MinStraightMm - 1e-8) continue;
                    if (!SegmentsClear(line, (a, b) => spaces[port.Layer].Clear(a, b, net, rule))) continue;
                    int direction = full.Length == 1 ? 8 : Direction(full[^2], full[^1]);
                    links.Add(new(i, id, full, direction, Score(full, options.BendPenaltyMm)));
                }
            }
            if (withVias && port.Pin.Length != 0 && !ports.Any(p => p.Pin == port.Pin && p.Layer != port.Layer))
                BuildFanoutLinks(i, port);
        }
    }

    // The search lattice is an optimization, not a manufacturing constraint.
    // Dense pad rows often have a legal via pocket between its nodes. Connect
    // these pockets to each permitted layer without relaxing the actual via grid.
    private void BuildFanoutLinks(int index, EscapePort port)
    {
        var seen = new HashSet<Point2>();
        int accepted = 0;
        IEnumerable<Point2> Candidates()
        {
            for (double distance = 0; distance <= 4.000001; distance += .1)
                yield return Add(port.End, Scale(port.Direction, distance));
            // A neighbouring pad or an existing trace can block all straight
            // via positions while leaving room for a short 45-degree fanout.
            var normal = new Point2(-port.Direction.Y, port.Direction.X);
            // A legal pocket can lie beside the lead rather than in its forward
            // 45-degree cone. Connect still locks the initial escape and checks
            // every bend, segment and via against the original board rules.
            for (double forward = 0; forward <= 1.200001; forward += .1)
                for (double lateral = forward + .1; lateral <= 4.000001; lateral += .1)
                    foreach (int sign in new[] { -1, 1 })
                        yield return Add(Add(port.End, Scale(port.Direction, forward)), Scale(normal, sign * lateral));
            for (double forward = .2; forward <= 6.000001; forward += .2)
                for (double lateral = .2; lateral <= Math.Min(forward, 4) + 1e-7; lateral += .2)
                    foreach (int sign in new[] { -1, 1 })
                        yield return Add(Add(port.End, Scale(port.Direction, forward)), Scale(normal, sign * lateral));
        }
        foreach (var candidate in Candidates())
        {
            CheckTime();
            var at = candidate;
            if (viaGrid > 0) at = new(Math.Round(at.X / viaGrid) * viaGrid, Math.Round(at.Y / viaGrid) * viaGrid);
            if (!seen.Add(at) || viaEngine.Place(net, at, styles) is not { } via) continue;
            var fanout = Connect(port.End, at, options.MinStraightMm)
                .Select(line => Simplify(new[] { port.Center }.Concat(line)))
                .FirstOrDefault(line => PathClear(line, port.Layer, port, null));
            if (fanout == null) continue;
            int cx = (int)Math.Round((at.X - ox) / step), cy = (int)Math.Round((at.Y - oy) / step);
            for (int l = 0; l < layers.Length; l++)
            {
                if (l == port.Layer || layers[l].Nets.Length > 0 && !layers[l].Nets.Contains(net)) continue;
                for (int dx = -1; dx <= 1; dx++) for (int dy = -1; dy <= 1; dy++)
                {
                    int x = cx + dx, y = cy + dy;
                    if (x < 0 || x >= nx || y < 0 || y >= ny) continue;
                    long id = Id(x, y, l);
                    if (!Clear(id)) continue;
                    foreach (var line in Connect(at, Point(id), options.MinStraightMm))
                    {
                        if (!Clean(line, options.MinStraightMm) || !SegmentsClear(line, (a, b) => spaces[l].Clear(a, b, net, rule))) continue;
                        int direction = line.Length == 1 ? 8 : Direction(line[^2], line[^1]);
                        links.Add(new(index, id, line, direction,
                            Score(fanout, options.BendPenaltyMm) + Score(line, options.BendPenaltyMm) + options.ViaPenaltyMm,
                            fanout, via));
                    }
                }
            }
            // Spread the anchors along the lead instead of flooding the open list.
            if (++accepted >= 6) break;
        }
    }
    public TrialRoute? Route(int terminals, int? maxConnections = null, bool startGroupOnly = false)
    {
        if (terminals < 2) return new([], []);
        for (int t = 0; t < terminals; t++) if (!ports.Any(p => p.Terminal == t)) { Failure = $"Нет допустимого прямого выхода из площадки №{t + 1}."; return null; }
        if (maxConnections.HasValue && !startGroupOnly)
        {
            // Incremental progress may start in any copper group. A trapped first
            // island must not starve legal local connections between other pins.
            // Return one checked direct join; the caller independently verifies
            // that it reduces the number of groups before retaining the draft.
            Found? direct = null;
            try { DirectAny(ref direct); }
            catch (RoutingSearchLimit e) { LimitReason = e.Message; }
            if (direct != null) return direct.Route;
            if (LimitReason != null) return null;
        }
        var connected = new HashSet<int> { 0 }; var wires = new List<RoutedWire>(); var vias = new List<RoutedVia>();
        while (connected.Count < terminals && (!maxConnections.HasValue || connected.Count <= maxConnections.Value))
        {
            var found = Next(connected, vias);
            if (found == null) return null;
            connected.Add(found.Target); wires.AddRange(found.Route.Wires); vias.AddRange(found.Route.Vias);
        }
        return new(wires.ToArray(), vias.DistinctBy(v => (v.Position, v.Padstack)).ToArray());
    }
    private bool PathClear(Point2[] points, int layer, EscapePort? start, EscapePort? end)
    {
        if (points.Length < 2 || !Clean(points, options.MinStraightMm)) return false;
        if (start?.Pin.Length == 0) start = null;
        if (end?.Pin.Length == 0) end = null;
        if (start != null && !MatchesEscape(start, points[0], points[1]) ||
            end != null && !MatchesEscape(end, points[^1], points[^2])) return false;
        for (int i = 1; i < points.Length; i++)
            if (!ClearSegment(spaces[layer], points[i - 1], points[i], net, rule,
                i == 1 ? start : null, i == points.Length - 1 ? end : null)) return false;
        return true;
    }
    private void Direct(HashSet<int> connected, ref Found? best)
    {
        var targets = ports.Where(t => !connected.Contains(t.Terminal)).ToLookup(t => t.Layer);
        foreach (var s in ports.Where(p => connected.Contains(p.Terminal)))
        foreach (var t in targets[s.Layer])
        {
            CheckTime();
            if (best != null && s.Center.Distance(t.Center) >= best.Cost) continue;
            foreach (var middle in Connect(s.End, t.End, options.MinStraightMm))
            {
                var full = Simplify(new[] { s.Center }.Concat(middle).Append(t.Center));
                double cost = Score(full, options.BendPenaltyMm); if (best != null && cost >= best.Cost) continue;
                if (!PathClear(full, s.Layer, s, t) || !SegmentsClear(middle, (a, b) => spaces[s.Layer].Clear(a, b, net, rule))) continue;
                best = new(t.Terminal, new([new(net, layers[s.Layer].Name, rule.Width, full)], []), cost);
            }
        }
    }
    private void DirectAny(ref Found? best)
    {
        var pairs = new List<(EscapePort Start, EscapePort End, double Bound)>();
        foreach (var layer in ports.GroupBy(p => p.Layer))
        {
            var available = layer.ToArray();
            for (int i = 0; i < available.Length; i++)
            {
                CheckTime();
                for (int j = i + 1; j < available.Length; j++)
                    if (available[i].Terminal != available[j].Terminal)
                        pairs.Add((available[i], available[j], available[i].Center.Distance(available[j].Center)));
            }
        }
        // Check short candidates first. Once their geometric lower bound exceeds
        // a checked route, longer pairs cannot improve this direct connection.
        pairs.Sort((a, b) => a.Bound.CompareTo(b.Bound));
        foreach (var (s, t, bound) in pairs)
        {
            CheckTime();
            if (best != null && bound >= best.Cost) break;
            foreach (var middle in Connect(s.End, t.End, options.MinStraightMm))
            {
                var full = Simplify(new[] { s.Center }.Concat(middle).Append(t.Center));
                double cost = Score(full, options.BendPenaltyMm);
                if (best != null && cost >= best.Cost) continue;
                if (!PathClear(full, s.Layer, s, t) || !SegmentsClear(middle, (a, b) => spaces[s.Layer].Clear(a, b, net, rule))) continue;
                best = new(t.Terminal, new([new(net, layers[s.Layer].Name, rule.Width, full)], []), cost);
            }
        }
    }
    private Found? Next(HashSet<int> connected, List<RoutedVia> vias)
    {
        Found? best = null;
        try
        {
            CheckTime();
            Direct(connected, ref best);
            if (!linksBuilt) { BuildLinks(); linksBuilt = true; }
            SearchGrid(connected, vias, ref best);
        }
        catch (RoutingSearchLimit e) { LimitReason = e.Message; }
        return best;
    }
    private void SearchGrid(HashSet<int> connected, List<RoutedVia> vias, ref Found? best)
    {
        var targetPorts = ports.Where(p => !connected.Contains(p.Terminal)).ToArray();
        double Heuristic(long id)
        {
            var p = Point(id); int l = Layer(id); double best = double.PositiveInfinity;
            foreach (var t in targetPorts) best = Math.Min(best, Octile(p, t.End) + t.End.Distance(t.Center) + (l == t.Layer ? 0 : options.ViaPenaltyMm));
            return best * heuristicWeight;
        }
        double bestCost = best?.Cost ?? double.PositiveInfinity;
        var goals = links.Where(l => !connected.Contains(ports[l.Port].Terminal)).GroupBy(l => l.Node).ToDictionary(g => g.Key, g => g.ToArray());
        var nodes = new Dictionary<long, Node>(); var queue = new PriorityQueue<Node, (double Cost, long Tie)>();
        foreach (var link in links.Where(l => connected.Contains(ports[l.Port].Terminal)))
        {
            long key = link.Node * 9 + link.Direction;
            if (!nodes.TryGetValue(key, out var old) || link.Cost < old.Cost)
            {
                var node = new Node(key, link.Cost, null, link);
                nodes[key] = node;
                queue.Enqueue(node, (link.Cost + Heuristic(link.Node), key));
            }
        }
        while (queue.TryDequeue(out var node, out var priority))
        {
            if (priority.Cost >= bestCost - 1e-9) break;
            long key = node.Key;
            if (!ReferenceEquals(nodes[key], node)) continue;
            if ((Expanded & 127) == 0 || Expanded >= options.MaxExpandedNodes) Budget(); Expanded++;
            long id = key / 9; int dir = (int)(key % 9), layer = Layer(id); var p = Point(id);
            if (goals.TryGetValue(id, out var endings)) foreach (var link in endings)
            {
                int next = (link.Direction + 4) % 8;
                int bend = dir == 8 || link.Direction == 8 ? 0 : Math.Min(Math.Abs(next - dir), 8 - Math.Abs(next - dir));
                if (bend > 1) continue;
                double cost = node.Cost + link.Cost + (bend > 0 ? options.BendPenaltyMm : 0);
                if (cost >= bestCost) continue;
                if (BuildCandidate(node, link, cost, vias) is { } candidate)
                {
                    best = candidate;
                    bestCost = cost;
                }
                CheckTime();
            }
            int x = (int)(id % area % nx), y = (int)(id % area / nx);
            for (int d = 0; d < 8; d++)
            {
                int bend = dir == 8 ? 0 : Math.Min(Math.Abs(d - dir), 8 - Math.Abs(d - dir)); if (bend > 1) continue;
                int distance = dir == d || dir == 8 ? 1 : minRun[d];
                int xx = x + (int)Math.Round(Directions[d].X) * distance, yy = y + (int)Math.Round(Directions[d].Y) * distance;
                if (xx < 0 || xx >= nx || yy < 0 || yy >= ny) continue;
                long next = Id(xx, yy, layer), nextKey = next * 9 + d; var q = Point(next);
                double cost = node.Cost + p.Distance(q) + (bend > 0 ? options.BendPenaltyMm : 0);
                if (nodes.TryGetValue(nextKey, out var old) && cost >= old.Cost - 1e-9) continue;
                double estimate = cost + Heuristic(next);
                if (estimate >= bestCost || !Clear(next) || !spaces[layer].Clear(p, q, net, rule)) continue;
                var label = new Node(nextKey, cost, node, node.Root);
                nodes[nextKey] = label;
                queue.Enqueue(label, (estimate, nextKey));
            }
            if (!withVias) continue;
            long planar = id % area;
            if (!viaCache.TryGetValue(planar, out var via)) viaCache[planar] = via = viaEngine.Place(net, p, styles);
            if (via == null) continue;
            for (int l = 0; l < layers.Length; l++)
            {
                if (l == layer || layers[l].Nets.Length > 0 && !layers[l].Nets.Contains(net)) continue;
                long next = Id(x, y, l), nextKey = next * 9 + 8; double cost = node.Cost + options.ViaPenaltyMm;
                if (nodes.TryGetValue(nextKey, out var old) && cost >= old.Cost - 1e-9) continue;
                double estimate = cost + Heuristic(next);
                if (estimate >= bestCost || !Clear(next)) continue;
                var label = new Node(nextKey, cost, node, node.Root, via);
                nodes[nextKey] = label;
                queue.Enqueue(label, (estimate, nextKey));
            }
        }
    }
    private Found? BuildCandidate(Node last, Link endLink, double cost, List<RoutedVia> placedVias)
    {
        var chain = new List<Node>();
        for (Node? node = last; node != null; node = node.Previous) chain.Add(node);
        chain.Reverse();
        var start = ports[last.Root.Port];
        var end = ports[endLink.Port];
        var points = new List<(Point2 Point, int Layer)>();
        var vias = new List<RoutedVia>();
        if (last.Root.Fanout is { } startFanout) points.AddRange(startFanout.Select(p => (p, start.Layer)));
        points.AddRange(last.Root.Points.Select(p => (p, Layer(last.Root.Node))));
        if (last.Root.Via is { } startVia) vias.Add(startVia);
        foreach (var node in chain)
        {
            points.Add((Point(node.Key / 9), Layer(node.Key / 9)));
            if (node.Via is { } via) vias.Add(via);
        }
        if (endLink.Via is { } endVia) vias.Add(endVia);
        if (vias.Count > 0 && !RoutingVias.Spacing(placedVias.Concat(vias).DistinctBy(v => (v.Position, v.Padstack)).ToArray(), rule.Clearance))
        {
            Failure = "Не удалось выдержать расстояние между переходами.";
            return null;
        }
        points.AddRange(endLink.Points.Reverse().Skip(1).Select(p => (p, Layer(endLink.Node))));
        if (endLink.Fanout is { } endFanout) points.AddRange(endFanout.Reverse().Select(p => (p, end.Layer)));
        var parts = new List<(int Layer, List<Point2> Points)>();
        foreach (var p in points)
        {
            if (parts.Count == 0 || parts[^1].Layer != p.Layer) parts.Add((p.Layer, []));
            parts[^1].Points.Add(p.Point);
        }
        var wires = new List<RoutedWire>();
        for (int i = 0; i < parts.Count; i++)
        {
            var part = parts[i];
            var first = i == 0 ? start : null;
            var finish = i == parts.Count - 1 ? end : null;
            var clean = Smooth(part.Points.ToArray(), (a, b) => spaces[part.Layer].Clear(a, b, net, rule),
                options.MinStraightMm, options.BendPenaltyMm, first?.Pin.Length > 0, finish?.Pin.Length > 0, token, TimeExpired);
            if (clean.Length == 1 && vias.Count > 0) continue;
            if (!PathClear(clean, part.Layer, first, finish))
            {
                Failure = "Геометрия найденного обхода не прошла проверку зазоров или прямых участков.";
                return null;
            }
            wires.Add(new(net, layers[part.Layer].Name, rule.Width, clean));
        }
        return new(end.Terminal, new(wires.ToArray(), vias.ToArray()), cost);
    }
}
