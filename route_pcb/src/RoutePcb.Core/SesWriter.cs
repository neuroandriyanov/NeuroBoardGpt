using System.Globalization;
using System.Text;

namespace RoutePcb.Core;

// Specctra SES uses integer database units, unlike DSN's engineering-unit coordinates.
public sealed class SesWriter : ISessionWriter
{
    private static string FormatLength(double mm, double unitsPerMm)
    {
        if (!double.IsFinite(mm) || Math.Abs(mm) > 1e7) throw new FormatException("Некорректная координата SES.");
        return Math.Round(mm * unitsPerMm, MidpointRounding.AwayFromZero).ToString("0", CultureInfo.InvariantCulture);
    }
    private static string Identifier(string value, char delimiter)
    {
        if (value.Any(char.IsControl)) throw new FormatException("Управляющий символ в имени SES.");
        // Some readers resolve placement names before routes declares the single-quote dialect.
        if (delimiter == '\'' && value.Length > 0 &&
            value.All(c => char.IsAsciiLetterOrDigit(c) || c is '_' or '-' or '.' or '@' or '+' or ':' or '/' or '=' or '$'))
            return value;
        string quote = delimiter.ToString();
        return quote + value.Replace("\\", "\\\\").Replace(quote, "\\" + quote) + quote;
    }
    private static string Geometry(Shape s, Func<string, string> identifier, Func<double, string> length)
    {
        string points = string.Join(" ", s.Points.Select(p => length(p.X) + " " + length(p.Y)));
        return s.Kind switch
        {
            "circle" when s.Points.Length == 1 => $"(circle {identifier(s.Layer)} {length(s.Diameter)} {points})",
            "path" when s.Points.Length >= 2 => $"(path {identifier(s.Layer)} {length(s.Width)} {points})",
            "polygon" when s.Points.Length >= 3 => $"(polygon {identifier(s.Layer)} {length(s.Width)} {points})",
            _ => throw new FormatException("Неподдерживаемая геометрия SES: " + s.Kind)
        };
    }
    public string Write(Board source, RoutingResult result)
    {
        var copy = RoutingCopper.Copy(source);
        foreach (var group in result.Wires.Select(w => w.Net).Concat(result.Vias.Select(v => v.Net)).Distinct())
            RoutingCopper.Commit(copy, new(group, 0, "routed", null, null, "", result.Wires.Where(w => w.Net == group).ToArray(), 0, 0, 0, 0)
            { Committed = true, Vias = result.Vias.Where(v => v.Net == group).ToArray() });
        return Write(copy);
    }
    public string Write(Board board)
    {
        string unit = board.Unit.ToLowerInvariant();
        double unitMm = Numbers.UnitScale(unit);
        double resolutionUnitMm = Numbers.UnitScale(board.Source.Node("resolution")?.Value(0) ?? unit);
        // A DSN unit override can differ from the unit used to define its database resolution.
        decimal resolution = Math.Ceiling(board.Resolution * (decimal)unitMm / (decimal)resolutionUnitMm);
        if (resolution is < 1 or > int.MaxValue) throw new FormatException("Недопустимое разрешение SES.");
        string resolutionLine = FormattableString.Invariant($"    (resolution {unit} {resolution})");
        double unitsPerMm = (double)resolution / unitMm;
        string Length(double mm) => FormatLength(mm, unitsPerMm);
        string delimiter = board.Source.Node("parser")?.Node("string_quote")?.Value(0) ?? "\"";
        if (delimiter is not "'" and not "\"") throw new FormatException("Неподдерживаемый string_quote исходного DSN: " + delimiter);
        string Id(string value) => Identifier(value, delimiter[0]);
        static string Type(string? value) => value is "fix" or "protect" or "normal" or "route" ? value : "route";
        var wires = board.Shapes.Where(s => s.Role == "wire").ToArray();
        var vias = BoardEditing.Vias(board);
        if (wires.Any(w => w.Net == null) || vias.Any(v => string.IsNullOrEmpty(v.Net))) throw new FormatException("Есть медь без имени цепи; экспорт остановлен.");
        if (board.Warnings.Any(w => w.StartsWith("Неподдерживаемая геометрия") || w.StartsWith("Неизвестный padstack")))
            throw new FormatException("В исходном DSN есть непрочитанная геометрия. Экспорт с потерей объектов запрещён.");
        var b = new StringBuilder();
        b.AppendLine($"(session {Id(Path.ChangeExtension(board.Name, ".ses"))}");
        b.AppendLine($"  (base_design {Id(board.DsnPath == null ? board.Name : Path.GetFileName(board.DsnPath))})");
        // DipTrace 2.4 reads resolution only when it is the first descriptor on a line.
        b.AppendLine("  (placement");
        b.AppendLine(resolutionLine);
        foreach (var group in board.Components.GroupBy(c => c.Footprint))
        {
            b.AppendLine($"    (component {Id(group.Key)}");
            foreach (var c in group) b.AppendLine($"      (place {Id(c.Reference)} {Length(c.Position.X)} {Length(c.Position.Y)} {c.Side} {c.Rotation.ToString("0.#########", CultureInfo.InvariantCulture)})");
            b.AppendLine("    )");
        }
        b.AppendLine("  )");
        b.AppendLine("  (was_is)");
        b.AppendLine("  (routes");
        b.AppendLine(resolutionLine);
        b.AppendLine($"    (parser (string_quote {delimiter}) (space_in_quoted_tokens on))");
        b.AppendLine("    (library_out");
        foreach (string name in vias.Select(v => v.Padstack).Distinct())
        {
            var style = board.ViaStyles.SingleOrDefault(v => v.Name == name) ?? throw new FormatException("Нет padstack: " + name);
            b.AppendLine($"      (padstack {Id(name)}");
            foreach (var pad in style.Pads) b.AppendLine($"        (shape {Geometry(pad, Id, Length)})");
            var attach = board.Source.Node("library")?.Nodes("padstack").FirstOrDefault(s => s.Value(0) == name)?.Node("attach");
            if (attach?.Value(0) == "off") b.AppendLine("        (attach off)");
            b.AppendLine("      )");
        }
        b.AppendLine("    )");
        b.AppendLine("    (network_out");
        foreach (string net in wires.Select(w => w.Net!).Concat(vias.Select(v => v.Net)).Distinct().Order(StringComparer.Ordinal))
        {
            b.AppendLine($"      (net {Id(net)}");
            foreach (var wire in wires.Where(w => w.Net == net))
            {
                b.Append($"        (wire {Geometry(wire, Id, Length)}");
                foreach (var hole in wire.Windows) b.Append($" (window {Geometry(new Shape("polygon", wire.Layer, hole), Id, Length)})");
                b.AppendLine($" (type {Type(wire.FixedType)}))");
            }
            foreach (var via in vias.Where(v => v.Net == net)) b.AppendLine($"        (via {Id(via.Padstack)} {Length(via.Position.X)} {Length(via.Position.Y)} (type {Type(via.Pads.FirstOrDefault()?.FixedType)}))");
            b.AppendLine("      )");
        }
        b.AppendLine("    )");
        b.AppendLine("  )");
        b.AppendLine(")");
        return b.ToString();
    }
    public static string Save(Board board, string path)
    {
        if (!Path.IsPathFullyQualified(path) || !Path.GetExtension(path).Equals(".ses", StringComparison.OrdinalIgnoreCase)) throw new ArgumentException("Укажите абсолютный путь .ses.");
        string text = new SesWriter().Write(board); // validate before touching the destination
        string temporary = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try { File.WriteAllText(temporary, text, new UTF8Encoding(false)); File.Move(temporary, path, true); }
        finally { if (File.Exists(temporary)) File.Delete(temporary); }
        return Path.GetFullPath(path);
    }
}
