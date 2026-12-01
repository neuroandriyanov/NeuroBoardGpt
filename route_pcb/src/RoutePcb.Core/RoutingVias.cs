namespace RoutePcb.Core;

internal sealed class RoutingVias
{
    private readonly Board board;
    private readonly IReadOnlyDictionary<string, NetRoutingRules> rules;
    private readonly Dictionary<string, RoutingSpace> spaces;
    private readonly double grid;
    public RoutingVias(Board board, IReadOnlyDictionary<string, NetRoutingRules> rules)
    {
        this.board = board; this.rules = rules;
        grid = RoutingPaths.Grid(board, "via");
        spaces = board.Layers.ToDictionary(l => l.Name, l => new RoutingSpace(board, l.Name, rules, true, l.Type == "power"));
    }
    public ViaStyle[] Allowed(string net)
    {
        var names = board.Source.Node("structure")?.Node("via")?.Values ?? board.ViaStyles.Select(v => v.Name).ToArray();
        var network = board.Source.Node("network");
        foreach (var cls in network?.Nodes("class").Where(c => c.Values.Skip(1).Contains(net)) ?? [])
            if (cls.Node("circuit")?.Node("use_via") is { } use) names = use.Values;
        if (network?.Nodes("net").FirstOrDefault(n => n.Value(0) == net)?.Node("circuit")?.Node("use_via") is { } own) names = own.Values;
        foreach (var cls in board.Commands.Classes.Where(c => c.Nets.Contains(net))) if (cls.Vias.Length > 0) names = cls.Vias;
        return board.ViaStyles.Where(v => names.Contains(v.Name) && v.Pads.All(p => p.Kind == "circle" && p.Points.Length == 1 && p.Points[0].Distance(default) < 1e-8 && p.Diameter > 0) && board.Layers.All(l => v.Pads.Any(p => p.Layer == l.Name)))
            .OrderBy(v => v.Pads.Max(p => p.Diameter)).ToArray();
    }
    public RoutedVia? Place(string net, Point2 position, ViaStyle[] styles)
    {
        if (grid > 0 && (Math.Abs(position.X / grid - Math.Round(position.X / grid)) > 1e-5 || Math.Abs(position.Y / grid - Math.Round(position.Y / grid)) > 1e-5)) return null;
        var rule = rules[net];
        foreach (var style in styles)
        {
            bool legal = true;
            foreach (var pad in style.Pads)
                if (!spaces[pad.Layer].Clear(position, position, net, new(pad.Diameter, rule.Clearance))) { legal = false; break; }
            if (!legal) continue;
            var pads = style.Pads.Select(p => p.Transform(q => RoutingPaths.Add(q, position)) with { Net = net }).ToArray();
            // A via through a foreign power plane needs an explicit clearance opening, not a short.
            var cuts = new List<Shape>();
            foreach (var pad in pads.Where(p => board.Layers.Any(l => l.Name == p.Layer && l.Type == "power")))
            {
                double gap = board.Shapes.Where(p => p.Role == "plane" && p.Layer == pad.Layer && p.Net != net)
                    .Select(p => p.Net != null && rules.TryGetValue(p.Net, out var other) ? Math.Max(rule.Clearance, other.Clearance) : rule.Clearance).DefaultIfEmpty(rule.Clearance).Max();
                if (board.Shapes.Any(p => p.Role == "plane" && p.Layer == pad.Layer && p.Net != net && RoutingGeometry.CopperDistance(position, position, p) < pad.Diameter / 2 + gap))
                    cuts.Add(new("circle", pad.Layer, [position], Diameter: pad.Diameter + 2 * gap) { Role = "plane_clearance", Net = net });
            }
            return new(net, style.Name, position) { Pads = pads, PlaneClearances = cuts.ToArray() };
        }
        return null;
    }
    public static bool Spacing(RoutedVia[] vias, double clearance)
    {
        for (int i = 0; i < vias.Length; i++) for (int j = i + 1; j < vias.Length; j++)
            if (vias[i].Position.Distance(vias[j].Position) < (vias[i].Pads.Max(p => p.Diameter) + vias[j].Pads.Max(p => p.Diameter)) / 2 + clearance - 1e-8) return false;
        return true;
    }
}
