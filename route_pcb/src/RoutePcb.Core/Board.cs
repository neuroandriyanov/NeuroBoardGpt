using System.Globalization;

namespace RoutePcb.Core;

public readonly record struct Point2(double X, double Y)
{
    public Point2 Rotate(double degrees)
    {
        double a = degrees * Math.PI / 180;
        return new(X * Math.Cos(a) - Y * Math.Sin(a), X * Math.Sin(a) + Y * Math.Cos(a));
    }
    public double Distance(Point2 p) => Math.Sqrt(Math.Pow(X - p.X, 2) + Math.Pow(Y - p.Y, 2));
}

public readonly record struct Bounds2(double X, double Y, double Width, double Height)
{
    public Point2 Center => new(X + Width / 2, Y + Height / 2);
    public static Bounds2 From(IEnumerable<Point2> points)
    {
        var p = points.ToArray();
        if (p.Length == 0) return new(0, 0, 1, 1);
        double x = p.Min(p => p.X), y = p.Min(p => p.Y);
        return new(x, y, p.Max(p => p.X) - x, p.Max(p => p.Y) - y);
    }
    public Bounds2 Inflate(double d) => new(X - d, Y - d, Width + d * 2, Height + d * 2);
    public bool Contains(Point2 p) => p.X >= X && p.X <= X + Width && p.Y >= Y && p.Y <= Y + Height;
}

public sealed record Layer(string Name, string Type, string Color, string[] Nets);
public sealed record Net(string Name, string[] Pins, double? Width, double? Clearance)
{
    public override string ToString() => Name;
}
public sealed record Pad(string Id, string Padstack, Point2 Position, string? Net);
public sealed record Shape(string Kind, string Layer, Point2[] Points, double Width = 0, double Diameter = 0)
{
    public string? Id { get; init; }
    public string? Padstack { get; init; }
    public Point2? ViaPosition { get; init; }
    public string? FixedType { get; init; }
    public string Role { get; init; } = "pad";
    public string? Component { get; init; }
    public string? Pin { get; init; }
    public string? Net { get; init; }
    public string KeepoutKind { get; init; } = "keepout";
    public string[]? KeepoutNets { get; init; }
    public string[]? KeepoutKinds { get; init; }
    public double? CopperClearance { get; init; }
    public bool Forbids(string? net, string role) => Role == "keepout" &&
        (KeepoutNets == null || net == null || KeepoutNets.Contains(net, StringComparer.Ordinal)) &&
        (KeepoutKinds == null ? !(role == "via" && KeepoutKind == "wire_keepout" || role == "wire" && KeepoutKind == "via_keepout") :
            KeepoutKinds.Contains(role == "wire" ? "track" : role == "plane" ? "zone" : role, StringComparer.Ordinal));
    public Point2[][] Windows { get; init; } = [];
    public Bounds2 Bounds => Bounds2.From(Points).Inflate(Diameter / 2 + Width / 2);
    public Shape Transform(Func<Point2, Point2> map, string? layer = null) => this with
    {
        Points = Points.Select(map).ToArray(), Layer = layer ?? Layer,
        Windows = Windows.Select(w => w.Select(map).ToArray()).ToArray()
    };
}
public sealed record Component(string Reference, string Footprint, Point2 Position, string Side, double Rotation, Pad[] Pads, Bounds2 Bounds)
{
    public override string ToString() => Reference;
}

public sealed class Board
{
    public required string Name { get; init; }
    public required string Unit { get; init; }
    public required int Resolution { get; init; }
    public required SNode Source { get; init; }
    public required string SourceText { get; init; }
    public string? DsnPath { get; set; }
    public string? DoPath { get; set; }
    public List<Layer> Layers { get; } = [];
    public List<Component> Components { get; } = [];
    public List<Net> Nets { get; } = [];
    public List<Shape> Shapes { get; } = [];
    public List<Shape> Boundaries { get; } = [];
    public List<ViaStyle> ViaStyles { get; } = [];
    public List<string> Warnings { get; } = [];
    public DoSettings Commands { get; set; } = new();
    public double? Width { get; set; }
    public double? Clearance { get; set; }
    public double? CopperEdgeClearance { get; set; }
    public Bounds2 Bounds => Bounds2.From((Boundaries.Count > 0 ? Boundaries : Shapes).SelectMany(s => s.Points));
    public int WireCount { get; set; }
    public int ViaCount { get; set; }
}

// A future routing engine consumes this model in millimetres, without depending on WPF or MCP.
public interface IRouter
{
    Task<RoutingResult> RouteAsync(Board board, IProgress<RoutingProgress>? progress, CancellationToken cancellationToken);
}
public sealed record RoutingProgress(int Pass, int RemainingConnections, string Message);
public sealed record RoutedWire(string Net, string Layer, double Width, Point2[] Points);
public sealed record ViaStyle(string Name, Shape[] Pads);
public sealed record RoutedVia(string Net, string Padstack, Point2 Position)
{
    public Shape[] Pads { get; init; } = [];
    public Shape[] PlaneClearances { get; init; } = [];
}
public sealed record RoutingResult(IReadOnlyList<RoutedWire> Wires, IReadOnlyList<RoutedVia> Vias);
public interface ISessionWriter
{
    string Write(Board source, RoutingResult result);
}

public static class Numbers
{
    public static double Read(string s)
    {
        if (!double.TryParse(s.Replace(',', '.'), NumberStyles.Float, CultureInfo.InvariantCulture, out double n) || !double.IsFinite(n) || Math.Abs(n) > 1e9)
            throw new FormatException($"Некорректное число: {s}");
        return n;
    }
    public static double UnitScale(string unit) => unit.ToLowerInvariant() switch
    {
        "mil" => .0254, "inch" => 25.4, "mm" => 1, "cm" => 10, "um" => .001,
        _ => throw new FormatException($"Неизвестная единица измерения: {unit}")
    };
}
