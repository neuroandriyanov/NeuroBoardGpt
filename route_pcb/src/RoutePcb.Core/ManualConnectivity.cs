namespace RoutePcb.Core;

// Connectivity is geometric, not a count of drawn paths: intersections, branches and layer spans matter.
internal sealed class ManualConnectivity
{
    private readonly Shape[] shapes;
    private readonly int[] parent;
    private readonly Dictionary<int, int> group = [];
    private readonly Dictionary<string, int> pins = [];
    public int GroupCount => group.Count;
    public int PinGroupCount { get; }
    public bool HasAllPins => pins.Count == pinCount;
    public bool PinsConnected => PinGroupCount <= 1 && HasAllPins;
    public bool Connected => GroupCount <= 1 && HasAllPins;
    private readonly int pinCount;
    public string[][] PinGroups { get; }
    private int Root(int i) { while (parent[i] != i) { parent[i] = parent[parent[i]]; i = parent[i]; } return i; }
    private void Join(int a, int b) => parent[Root(a)] = Root(b);
    public ManualConnectivity(Board board, string net, RoutedWire[] wires, RoutedVia[] vias)
    {
        shapes = board.Shapes.Where(s => s.Net == net && s.Role is "pad" or "wire" or "via" or "plane")
            .Concat(wires.Select(w => new Shape("path", w.Layer, w.Points, w.Width) { Role = "wire", Net = net }))
            .Concat(vias.SelectMany(v => v.Pads).Select(s => s with { Role = "via" })).ToArray();
        parent = Enumerable.Range(0, shapes.Length).ToArray();
        for (int i = 0; i < shapes.Length; i++) for (int j = 0; j < i; j++)
        {
            var a = shapes[i]; var b = shapes[j];
            bool bridge = a.Role == "pad" && b.Role == "pad" && a.Component == b.Component && a.Pin == b.Pin ||
                a.Role == "via" && b.Role == "via" && a.Points[0].Distance(b.Points[0]) < 1e-7;
            if (bridge || (a.Layer == b.Layer || a.Layer is "signal" or "pcb" || b.Layer is "signal" or "pcb") && Touch(a, b)) Join(i, j);
        }
        var netPins = board.Nets.Single(n => n.Name == net).Pins; pinCount = netPins.Length;
        int Group(int root) { if (!group.TryGetValue(root, out int id)) group[root] = id = group.Count; return id; }
        foreach (var pin in netPins)
        {
            int i = Array.FindIndex(shapes, s => s.Role == "pad" && s.Component + "-" + s.Pin == pin);
            if (i >= 0) pins[pin] = Group(Root(i));
        }
        PinGroupCount = group.Count;
        for (int i = 0; i < shapes.Length; i++) Group(Root(i));
        PinGroups = Enumerable.Range(0, GroupCount).Select(g => pins.Where(p => p.Value == g).Select(p => p.Key).ToArray()).ToArray();
    }
    private static bool Touch(Shape a, Shape b)
    {
        var ab = a.Bounds.Inflate(1e-7); var bb = b.Bounds;
        if (ab.X > bb.X + bb.Width || bb.X > ab.X + ab.Width || ab.Y > bb.Y + bb.Height || bb.Y > ab.Y + ab.Height) return false;
        if (a.Kind == "circle") return RoutingGeometry.CopperDistance(a.Points[0], a.Points[0], b) <= a.Diameter / 2 + 1e-7;
        if (b.Kind == "circle") return Touch(b, a);
        if (a.Points.Any(p => RoutingGeometry.CopperDistance(p, p, b) <= a.Width / 2 + 1e-7) || b.Points.Any(p => RoutingGeometry.CopperDistance(p, p, a) <= b.Width / 2 + 1e-7)) return true;
        for (int i = 1; i < a.Points.Length; i++) if (RoutingGeometry.CopperDistance(a.Points[i - 1], a.Points[i], b) <= a.Width / 2 + 1e-7) return true;
        return a.Kind == "polygon" && RoutingGeometry.CopperDistance(a.Points[^1], a.Points[0], b) <= a.Width / 2 + 1e-7;
    }
    public int GroupForPin(string pin) => pins.TryGetValue(pin, out int g) ? g : throw new ArgumentException("Не найдена площадка: " + pin);
    public IEnumerable<(int Group, Shape Shape)> RoutingCopper()
    {
        for (int i = 0; i < shapes.Length; i++)
            if (shapes[i].Role is "wire" or "via") yield return (group[Root(i)], shapes[i]);
    }
}
