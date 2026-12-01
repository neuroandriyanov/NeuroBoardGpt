namespace RoutePcb.Core;

public sealed record ContactRepairPlan(string State, CopperContact Contact, string? Strategy, BoardEdit[] Operations,
    BoardCheck? Validation)
{
    public bool SafeToApply => State == "preview" && Validation?.CanCommit == true;
}

public static class ContactRepair
{
    private readonly record struct Anchor(double Along, int Segment, Point2 Point);
    private sealed record Target(Shape Wire, int Segment, string Strategy, Point2 Point);
    private sealed record Candidate(Point2[] Points, double Score);
    private static (string, string, string, string, string) Key(CopperContact r) =>
        (r.Layer, r.Kind, r.WireId, r.OtherId, r.Status);

    public static ContactRepairPlan Preview(Board board, string contactId, ContactAudit? audit = null)
    {
        audit ??= CopperContacts.Scan(board);
        var issue = audit.Entries.SingleOrDefault(c => c.Id == contactId && c.IsDefect)
            ?? throw new ArgumentException("Выберите ID дефекта из pcb_check_contacts.");
        var existing = audit.Entries.Where(row => row.Net == issue.Net).GroupBy(Key).ToDictionary(g => g.Key, g => g.Count());
        var issueKey = Key(issue);
        foreach (Target target in Targets(board, issue))
        {
            int tried = 0;
            foreach (var path in Proposals(target, issue.AtMm))
            {
                if (++tried > 48) break;
                var operation = new BoardEdit("set_points", Id: target.Wire.Id, Points: path);
                var trial = new BoardEditSession(board);
                trial.Apply(0, operation);
                BoardCheck check = trial.Check();
                if (!check.CanCommit) continue;
                var next = CopperContacts.ScanNet(trial.Draft, issue.Net, audit.Thresholds).GroupBy(Key).ToDictionary(g => g.Key, g => g.Count());
                if (next.GetValueOrDefault(issueKey) >= existing[issueKey] ||
                    next.Any(pair => pair.Key.Item5 is not ("centered" or "joined" or "covered") && pair.Value > existing.GetValueOrDefault(pair.Key)) ||
                    existing.Any(pair => pair.Key.Item5 is ("centered" or "joined") && next.GetValueOrDefault(pair.Key) < pair.Value))
                    continue;
                return new("preview", issue, target.Strategy, [operation], check);
            }
        }
        return new("manual_required", issue, null, [], null);
    }

    private static IEnumerable<Target> Targets(Board board, CopperContact issue)
    {
        Shape Wire(string id) => board.Shapes.Single(s => s.Role == "wire" && s.Id == id);
        Shape first = Wire(issue.WireId);
        if (issue.CenterMm is { } center)
            yield return new(first, issue.Segment, "center", center);
        else
        {
            Shape other = Wire(issue.OtherId);
            int segment = issue.OtherSegment!.Value;
            foreach (var target in Join(first, issue.Segment, other, segment)) yield return target;
            foreach (var target in Join(other, segment, first, issue.Segment)) yield return target;
        }
        if (issue.Status == "near_gap" && issue.EdgePointsMm is [var edge, var opposite])
        {
            Point2 along = CopperContacts.Project(edge, first.Points[issue.Segment], first.Points[issue.Segment + 1]);
            Point2 direction = RoutingPaths.Unit(RoutingPaths.Sub(edge, opposite));
            double shortage = issue.RequiredMm!.Value - issue.GapMm;
            foreach (double extra in new[] { .03, .12, .3, .6 })
                yield return new(first, issue.Segment, "clearance", RoutingPaths.Add(along, RoutingPaths.Scale(direction, shortage + extra)));
        }

        IEnumerable<Target> Join(Shape source, int sourceSegment, Shape target, int targetSegment)
        {
            Point2 a = target.Points[targetSegment], b = target.Points[targetSegment + 1];
            foreach (var point in new[] { CopperContacts.Project(issue.AtMm, a, b), a, b }.Distinct().OrderBy(p => p.Distance(issue.AtMm)))
                if (point.Distance(issue.AtMm) <= 2) yield return new(source, sourceSegment, "join", point);
        }
    }

    private static IEnumerable<Point2[]> Proposals(Target target, Point2 near)
    {
        Point2[] points = target.Wire.Points;
        var lengths = new double[points.Length];
        for (int i = 1; i < points.Length; i++) lengths[i] = lengths[i - 1] + points[i - 1].Distance(points[i]);
        Point2 a = points[target.Segment], b = points[target.Segment + 1];
        double mid = lengths[target.Segment] + a.Distance(CopperContacts.Project(near, a, b));
        double total = lengths[^1];
        const double reach = 5.6;
        var distances = lengths.Where(d => Math.Abs(d - mid) <= reach).ToHashSet();
        foreach (double d in new[] { .16, .3, .46, .68, .9, 1.25, 1.75, 2.4, 3.4, 4.6, reach })
        {
            distances.Add(Math.Max(0, mid - d));
            distances.Add(Math.Min(total, mid + d));
        }

        // Include entry points on the old route that align with the target at 0, 45 or 90 degrees.
        for (int i = 0; i + 1 < points.Length; i++)
        {
            if (lengths[i] > mid + reach || lengths[i + 1] < mid - reach) continue;
            var delta = RoutingPaths.Sub(points[i + 1], points[i]);
            var offset = RoutingPaths.Sub(target.Point, points[i]);
            foreach (var (u, v) in new[] { (offset.X, delta.X), (offset.Y, delta.Y),
                         (offset.X - offset.Y, delta.X - delta.Y), (offset.X + offset.Y, delta.X + delta.Y) })
            {
                if (Math.Abs(v) < 1e-9 || u / v is < 0 or > 1) continue;
                double d = lengths[i] + (lengths[i + 1] - lengths[i]) * u / v;
                if (Math.Abs(d - mid) <= reach) distances.Add(d);
            }
        }

        Anchor At(double distance)
        {
            int i = 0;
            while (i + 2 < lengths.Length && lengths[i + 1] <= distance) i++;
            double span = lengths[i + 1] - lengths[i];
            Point2 p = span <= 1e-12 ? points[i] : RoutingPaths.Add(points[i],
                RoutingPaths.Scale(RoutingPaths.Sub(points[i + 1], points[i]), (distance - lengths[i]) / span));
            return new(distance, i, p);
        }
        var left = distances.Where(d => d <= mid + 1e-7).Select(d => (Anchor?)At(d)).ToList();
        var right = distances.Where(d => d + 1e-7 >= mid).Select(d => (Anchor?)At(d)).ToList();
        if (mid <= 1.6) left.Add(null);
        if (total - mid <= 1.6) right.Add(null);

        var candidates = new List<Candidate>();
        foreach (Anchor? start in left)
        foreach (Anchor? end in right)
        {
            double span = (end?.Along ?? total) - (start?.Along ?? 0);
            if (span < 0 || span > 8 || start == null && end == null) continue;
            var prefix = start is { } s ? points.Take(s.Segment + 1) : [];
            var suffix = end is { } e ? points.Skip(e.Segment + 1) : [];
            var leads = start is { } l ? RoutingPaths.Connect(l.Point, target.Point, .3) : [[target.Point]];
            var tails = end is { } r ? RoutingPaths.Connect(target.Point, r.Point, .3) : [[target.Point]];
            foreach (Point2[] lead in leads)
            foreach (Point2[] tail in tails)
            {
                Point2[] portion = lead.Concat(tail.Skip(1)).ToArray();
                double length = RoutingPaths.Length(portion);
                int tiny = portion.Zip(portion.Skip(1)).Count(pair => pair.First.Distance(pair.Second) < .05);
                Point2[] path = RoutingPaths.Simplify(prefix.Concat(portion).Concat(suffix));
                if (path.Length is >= 2 and <= 10000 && !path.SequenceEqual(points))
                    candidates.Add(new(path, .55 * span + 1.5 * Math.Max(0, length - span) + .08 * portion.Length + tiny));
            }
        }
        HashSet<(Point2, Point2, Point2)> old = SharpTurns(points).ToHashSet();
        var accepted = new List<Point2[]>();
        foreach (var candidate in candidates.OrderBy(c => c.Score))
        {
            if (SharpTurns(candidate.Points).Any(turn => !old.Contains(turn)) ||
                accepted.Any(p => p.SequenceEqual(candidate.Points))) continue;
            accepted.Add(candidate.Points);
            yield return candidate.Points;
        }
    }

    private static IEnumerable<(Point2, Point2, Point2)> SharpTurns(Point2[] path) =>
        Enumerable.Range(1, path.Length - 2)
            .Where(i => RoutingPaths.Dot(RoutingPaths.Unit(RoutingPaths.Sub(path[i], path[i - 1])),
                                        RoutingPaths.Unit(RoutingPaths.Sub(path[i + 1], path[i]))) < -1e-7)
            .Select(i => (path[i - 1], path[i], path[i + 1]));
}
