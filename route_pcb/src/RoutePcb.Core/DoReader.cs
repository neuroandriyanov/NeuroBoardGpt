using System.Text.RegularExpressions;

namespace RoutePcb.Core;

public sealed class NetClass(string name, string[] nets)
{
    public string Name { get; } = name;
    public string[] Nets { get; } = nets;
    public double? Width { get; set; }
    public double? Clearance { get; set; }
    public string[] Vias { get; set; } = [];
}
public sealed class DoSettings
{
    public string SourceText { get; set; } = "";
    public List<NetClass> Classes { get; } = [];
    public List<string> ExcludedNets { get; } = [];
    public List<string> Lines { get; } = [];
    public List<string> Warnings { get; } = [];
    public Dictionary<string, double> Grids { get; } = [];
    public string Unit { get; set; } = "mil";
    public SequentialRoutingRules Routing { get; set; } = new();
}

public static partial class DoReader
{
    public static DoSettings Read(string text, string unit = "mil")
    {
        var result = new DoSettings { SourceText = text, Unit = unit };
        double scale = Numbers.UnitScale(unit);
        foreach (string raw in text.Split('\n'))
        {
            string line = raw.Trim();
            if (line.StartsWith("# route_pcb ", StringComparison.OrdinalIgnoreCase))
            {
                try
                {
                    var words = Words().Split(line);
                    if (words.Length != 4) throw new FormatException("Некорректный параметр трассировки.");
                    result.Routing = words[2].ToLowerInvariant() switch
                    {
                        "attempts" when int.TryParse(words[3], out int count) => result.Routing with { AttemptsPerNet = count },
                        "on_failure" => result.Routing with { OnFailure = words[3].ToLowerInvariant() },
                        "manual_help" when words[3] is "on" or "off" => result.Routing with { ManualHelp = words[3] == "on" },
                        _ => throw new FormatException("Неизвестный параметр трассировки.")
                    };
                    result.Routing.Validate();
                }
                catch (Exception e) when (e is FormatException or ArgumentException) { result.Warnings.Add($"DO: {line}: {e.Message}"); }
                continue;
            }
            if (line.Length == 0 || line.StartsWith('#')) continue;
            result.Lines.Add(line);
            try
            {
                if (line.StartsWith("define ", StringComparison.OrdinalIgnoreCase))
                {
                    var n = SExpression.Parse(line[7..]);
                    if (n.Head == "class") result.Classes.Add(new(n.Value(0), n.Values.Skip(1).ToArray()));
                }
                else if (line.StartsWith("rule class ", StringComparison.OrdinalIgnoreCase) || line.StartsWith("circuit class ", StringComparison.OrdinalIgnoreCase))
                {
                    var n = SExpression.Parse("(" + line + ")");
                    var cls = result.Classes.FirstOrDefault(c => c.Name == n.Value(1));
                    if (cls == null) { result.Warnings.Add($"Неизвестный класс: {n.Value(1)}"); continue; }
                    if (n.Node("width") is { } width) cls.Width = Numbers.Read(width.Value(0)) * scale;
                    if (n.Node("clearance") is { } clearance) cls.Clearance = Numbers.Read(clearance.Value(0)) * scale;
                    if (n.Node("use_via") is { } via) cls.Vias = via.Values;
                }
                else if (line.StartsWith("grid ", StringComparison.OrdinalIgnoreCase))
                {
                    var words = Words().Split(line);
                    if (words.Length >= 3) result.Grids[words[1]] = Numbers.Read(words[2]) * scale;
                }
                else if (line.Equals("select all nets", StringComparison.OrdinalIgnoreCase)) result.ExcludedNets.Clear();
                else if (line.StartsWith("unselect net ", StringComparison.OrdinalIgnoreCase)) result.ExcludedNets.Add(line[13..].Trim(' ', '\'', '"'));
                else if (line.StartsWith("unit ", StringComparison.OrdinalIgnoreCase))
                {
                    result.Unit = line[5..].Trim(); scale = Numbers.UnitScale(result.Unit);
                }
            }
            catch (FormatException e) { result.Warnings.Add($"DO: {line}: {e.Message}"); }
        }
        if (text.Contains(',')) result.Warnings.Add("DO использует десятичную запятую; при чтении она преобразована в точку.");
        return result;
    }
    [GeneratedRegex(@"\s+")] private static partial Regex Words();
}
