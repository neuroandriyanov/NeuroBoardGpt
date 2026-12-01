using System.ComponentModel;
using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;

namespace RoutePcb.Core;

public sealed class RuleValue : INotifyPropertyChanged
{
    private string text = "";
    public string Text
    {
        get => text;
        set
        {
            if (text == value) return;
            text = value;
            PropertyChanged?.Invoke(this, new(nameof(Text)));
        }
    }
    public event PropertyChangedEventHandler? PropertyChanged;
    internal string Initial { get; set; } = "";
    internal int Start { get; set; } = -1;
    internal int Length { get; set; }
    internal double Scale { get; set; } = 1;
    internal string Prefix { get; set; } = "";
    internal string Suffix { get; set; } = "";
    internal bool Dimension { get; set; }
    internal bool AllowZero { get; set; }
    internal string Label { get; set; } = "";
}

public sealed class EditableNetClass(string name, string[] nets)
{
    public string Name { get; } = name;
    public string[] Nets { get; } = nets;
    public string NetsText => string.Join(", ", Nets);
    public string NetsTitle => $"Цепи класса: {Nets.Length}";
    public RuleValue Width { get; internal set; } = new();
    public RuleValue Clearance { get; internal set; } = new();
    public RuleValue Vias { get; internal set; } = new();
    public override string ToString() => Name;
}

public sealed class RoutingStep(string command, string label, RuleValue arguments)
{
    public string Command { get; } = command;
    public string Label { get; } = label;
    public RuleValue Arguments { get; } = arguments;
}

// Bind fields to source spans: edits preserve unrelated commands, comments and whitespace.
public sealed partial class DoEditor
{
    private readonly string source;
    private readonly string sourceUnit;
    private readonly string newline;
    private readonly int insertion;
    private readonly double insertionScale;
    private readonly List<RuleValue> fields = [];
    public List<EditableNetClass> Classes { get; } = [];
    public List<RoutingStep> Steps { get; } = [];
    public RuleValue WireGrid { get; }
    public RuleValue ViaGrid { get; }
    public RuleValue Necking { get; }
    public RuleValue BestSave { get; }
    public RuleValue RoutingAttempts { get; }
    public RuleValue OnRoutingFailure { get; }
    public RuleValue ManualHelp { get; }
    public int Revision { get; private set; }
    public bool HasChanges => fields.Any(value => value.Text != value.Initial);

    public DoEditor(string text, string unit = "mil")
    {
        source = text; sourceUnit = unit; newline = text.Contains("\r\n") ? "\r\n" : "\n";
        var lines = Lines().Matches(text).Cast<Match>().Where(m => m.Length > 0).ToArray();
        insertion = lines.FirstOrDefault(m => Strategy().IsMatch(m.Value))?.Index ?? source.Length;
        double scale = Numbers.UnitScale(unit);
        insertionScale = scale;
        foreach (var line in lines.Where(m => m.Index < insertion))
            if (Unit().Match(line.Value) is { Success: true } u) insertionScale = Numbers.UnitScale(u.Groups[1].Value);

        RuleValue New(string label, string prefix, string suffix = "", bool dimension = false, bool allowZero = false)
        {
            var v = new RuleValue { Label = label, Prefix = prefix, Suffix = suffix, Dimension = dimension, AllowZero = allowZero, Scale = insertionScale };
            fields.Add(v); return v;
        }
        WireGrid = New("Сетка дорожек", "grid wire ", dimension: true, allowZero: true);
        ViaGrid = New("Сетка переходных", "grid via ", dimension: true, allowZero: true);
        Necking = New("Сужение у площадок", "set pad_wire_necking ");
        BestSave = New("Сохранение лучшего результата", "bestsave ");
        RoutingAttempts = New("Попыток на цепь", "# route_pcb attempts ");
        RoutingAttempts.Initial = RoutingAttempts.Text = "3";
        OnRoutingFailure = New("При неудаче", "# route_pcb on_failure ");
        OnRoutingFailure.Initial = OnRoutingFailure.Text = "continue";
        ManualHelp = New("Помощь при неудаче", "# route_pcb manual_help ");
        ManualHelp.Initial = ManualHelp.Text = "on";
        foreach (var cls in DoReader.Read(text, unit).Classes)
        {
            if (Classes.Any(c => c.Name == cls.Name)) throw new FormatException("Повторяющийся класс: " + cls.Name);
            string name = Quote(cls.Name);
            Classes.Add(new(cls.Name, cls.Nets)
            {
                Width = New(cls.Name + ": ширина", $"rule class {name} (width ", ")", true),
                Clearance = New(cls.Name + ": зазор", $"rule class {name} (clearance ", ")", true, true),
                Vias = New(cls.Name + ": переходные", $"circuit class {name} (use_via ", ")")
            });
        }
        void Bind(RuleValue field, Match line, Group group)
        {
            field.Start = line.Index + group.Index; field.Length = group.Length; field.Scale = scale;
            field.Initial = field.Text = field.Dimension ? (Numbers.Read(group.Value) * scale).ToString("0.####################", CultureInfo.InvariantCulture) : group.Value;
        }
        foreach (var line in lines)
        {
            string content = line.Value;
            var routing = RoutingSetting().Match(content);
            if (routing.Success) { Bind(routing.Groups[1].Value.ToLowerInvariant() switch { "attempts" => RoutingAttempts, "manual_help" => ManualHelp, _ => OnRoutingFailure }, line, routing.Groups["value"]); continue; }
            if (Unit().Match(content) is { Success: true } u) { scale = Numbers.UnitScale(u.Groups[1].Value); continue; }
            var grid = Grid().Match(content);
            if (grid.Success) { Bind(grid.Groups[1].Value.Equals("wire", StringComparison.OrdinalIgnoreCase) ? WireGrid : ViaGrid, line, grid.Groups["value"]); continue; }
            var necking = Neck().Match(content);
            if (necking.Success) { Bind(Necking, line, necking.Groups["value"]); continue; }
            var bestsave = Best().Match(content);
            if (bestsave.Success) { Bind(BestSave, line, bestsave.Groups["value"]); continue; }
            var classLine = ClassPrefix().Match(content);
            if (classLine.Success)
            {
                string name = SExpression.Parse("(name " + classLine.Groups["name"].Value + ")").Value(0);
                var cls = Classes.FirstOrDefault(c => c.Name == name);
                if (cls == null) continue;
                foreach (Match value in ClassValue().Matches(content, classLine.Length))
                {
                    var field = value.Groups[1].Value.ToLowerInvariant() switch { "width" => cls.Width, "clearance" => cls.Clearance, _ => cls.Vias };
                    Bind(field, line, value.Groups["value"]);
                }
                continue;
            }
            var step = Strategy().Match(content);
            if (!step.Success) continue;
            string command = step.Groups[1].Value.ToLowerInvariant();
            string label = command switch { "route" => "Трассировка", "clean" => "Оптимизация", "filter" => "Устранение конфликтов", "bus" => "Шины", "recorner" => "Углы", _ => "Fanout" };
            var argument = New(label, ""); Bind(argument, line, step.Groups["args"]);
            Steps.Add(new(command, label, argument));
        }
        foreach (var field in fields) field.PropertyChanged += (_, _) => Revision++;
    }

    public void ApplyChanges(Action<DoEditor> update)
    {
        var draft = new DoEditor(source, sourceUnit);
        for (int i = 0; i < fields.Count; i++) draft.fields[i].Text = fields[i].Text;
        update(draft);
        draft.Build();
        for (int i = 0; i < fields.Count; i++) fields[i].Text = draft.fields[i].Text;
    }

    public string Build()
    {
        var patches = new List<(int Start, int Length, string Text)>();
        var additions = new List<string>();
        foreach (var f in fields)
        {
            if (f.Text == f.Initial) continue;
            string value = f.Text.Trim();
            if (f.Dimension)
            {
                double number;
                try { number = Numbers.Read(value); }
                catch (FormatException) { throw new FormatException(f.Label + ": введите число в миллиметрах."); }
                if (number < 0 || (number == 0 && !f.AllowZero)) throw new FormatException(f.Label + (f.AllowZero ? ": значение не может быть отрицательным." : ": значение должно быть больше нуля."));
                if (f.Initial.Length > 0 && Math.Abs(number - Numbers.Read(f.Initial)) < 1e-14) continue;
                value = (number / f.Scale).ToString("G15", CultureInfo.InvariantCulture);
                if (f.Start >= 0 && source.Substring(f.Start, f.Length).Contains(',')) value = value.Replace('.', ',');
            }
            else if (ReferenceEquals(f, RoutingAttempts))
            {
                if (!int.TryParse(value, out int count) || count < 1 || count > 10) throw new FormatException("Попыток на цепь: целое число от 1 до 10.");
            }
            else if (ReferenceEquals(f, OnRoutingFailure))
            {
                if (value is not "continue" and not "stop") throw new FormatException("При неудаче: продолжить или остановиться.");
            }
            else if (ReferenceEquals(f, Necking) || ReferenceEquals(f, BestSave) || ReferenceEquals(f, ManualHelp))
            {
                if (value is not "on" and not "off") throw new FormatException(f.Label + ": выберите on или off.");
            }
            else if (Classes.Any(c => ReferenceEquals(c.Vias, f)))
            {
                try
                {
                    var n = SExpression.Parse("(vias " + value + ")");
                    if (n.Values.Length == 0 || n.Children.Any(c => c.Atom == null)) throw new FormatException();
                    value = string.Join(' ', n.Values.Select(Quote));
                }
                catch (FormatException) { throw new FormatException(f.Label + ": выберите переходное отверстие."); }
            }
            else if (Steps.FirstOrDefault(s => ReferenceEquals(s.Arguments, f)) is { } step)
            {
                if (value.Contains('\n') || value.Contains('\r') || value.Contains('#') || value.Contains(';')) throw new FormatException(step.Label + ": недопустимые символы.");
                // Keep command syntax editable; validate count parameters for basic routing passes.
                if (step.Command is "route" or "clean" or "filter")
                {
                    string[] words = value.Split(' ', StringSplitOptions.RemoveEmptyEntries);
                    if (words.Length > (step.Command == "route" ? 2 : 1) || words.Any(w => !int.TryParse(w, out int count) || count < 0))
                        throw new FormatException(step.Label + ": укажите целое неотрицательное число" + (step.Command == "route" ? " или два числа." : "."));
                }
                else SExpression.Parse("(arguments " + value + ")");
            }
            if (f.Start < 0) { if (value.Length > 0) additions.Add(f.Prefix + value + f.Suffix); }
            else patches.Add((f.Start, f.Length, value));
        }
        if (additions.Count > 0)
        {
            string prefix = insertion > 0 && source[insertion - 1] != '\n' ? newline : "";
            patches.Add((insertion, 0, prefix + string.Join(newline, additions) + newline));
        }
        var result = new StringBuilder(source);
        foreach (var patch in patches.OrderByDescending(p => p.Start)) result.Remove(patch.Start, patch.Length).Insert(patch.Start, patch.Text);
        return result.ToString();
    }

    public static string Quote(string value) => value.Any(c => char.IsWhiteSpace(c) || c is '(' or ')' or '"' or '\'' or '#' or ';')
        ? "\"" + value.Replace("\\", "\\\\").Replace("\"", "\\\"") + "\"" : value;

    public static string Create(Board board)
    {
        string n = "Default";
        var via = board.Source.Node("structure")?.Node("via")?.Values.FirstOrDefault();
        return "unit mm\r\n" + $"define (class {n} {string.Join(' ', board.Nets.Select(net => Quote(net.Name)))})\r\n" +
            $"rule class {n} (width {(board.Width ?? .2).ToString("G15", CultureInfo.InvariantCulture)})\r\n" +
            $"rule class {n} (clearance {(board.Clearance ?? .2).ToString("G15", CultureInfo.InvariantCulture)})\r\n" +
            (via == null ? "" : $"circuit class {n} (use_via {Quote(via)})\r\n") +
            "grid wire 0.05\r\ngrid via 0.05\r\nset pad_wire_necking on\r\nbestsave off\r\nselect all nets\r\nroute 20\r\nclean 2\r\n";
    }

    [GeneratedRegex(@"[^\r\n]*(?:\r\n|\n|\r|$)")] private static partial Regex Lines();
    [GeneratedRegex(@"^\s*# route_pcb\s+(attempts|on_failure|manual_help)\s+(?<value>[^\s]+)", RegexOptions.IgnoreCase)] private static partial Regex RoutingSetting();
    [GeneratedRegex(@"^\s*unit\s+(\w+)", RegexOptions.IgnoreCase)] private static partial Regex Unit();
    [GeneratedRegex(@"^\s*grid\s+(wire|via)\s+(?<value>[^\s()]+)", RegexOptions.IgnoreCase)] private static partial Regex Grid();
    [GeneratedRegex(@"^\s*set\s+pad_wire_necking\s+(?<value>on|off)\b", RegexOptions.IgnoreCase)] private static partial Regex Neck();
    [GeneratedRegex(@"^\s*bestsave\s+(?<value>on|off)\b", RegexOptions.IgnoreCase)] private static partial Regex Best();
    [GeneratedRegex("^\\s*(?:rule|circuit)\\s+class\\s+(?<name>\"(?:\\\\.|[^\"])*\"|'(?:\\\\.|[^'])*'|[^\\s()]+)\\s*", RegexOptions.IgnoreCase)] private static partial Regex ClassPrefix();
    [GeneratedRegex(@"\((width|clearance|use_via)\s+(?<value>[^()\r\n]*?)(?=\s*\))", RegexOptions.IgnoreCase)] private static partial Regex ClassValue();
    [GeneratedRegex(@"^\s*(route|clean|filter|bus|recorner|fanout|fan-out)\b[^\S\r\n]*(?<args>[^#;\r\n]*?)(?=[^\S\r\n]*(?:[#;]|\r?$|\n))", RegexOptions.IgnoreCase)] private static partial Regex Strategy();
}

public static class RulesFile
{
    public static Board SaveForBoard(Board source, string path, string text, string? expectedText)
    {
        string fullPath = Path.GetFullPath(path);
        var parsed = DsnReader.Read(source.SourceText, text, source.Name);
        bool samePath = source.DoPath != null && fullPath.Equals(Path.GetFullPath(source.DoPath), StringComparison.OrdinalIgnoreCase);
        Save(fullPath, text, samePath ? expectedText : null);
        parsed.DsnPath = source.DsnPath;
        parsed.DoPath = fullPath;
        return parsed;
    }

    public static void Save(string path, string text, string? expectedText = null)
    {
        if (!Path.GetExtension(path).Equals(".do", StringComparison.OrdinalIgnoreCase)) throw new IOException("Выберите файл с расширением .do.");
        var encoding = new UTF8Encoding(false) as Encoding;
        if (File.Exists(path))
        {
            using var reader = new StreamReader(path, Encoding.UTF8, true);
            string existing = reader.ReadToEnd(); encoding = reader.CurrentEncoding;
            if (expectedText != null && existing != expectedText) throw new IOException("Файл изменён вне редактора. Откройте правила заново или сохраните под другим именем.");
            // StreamReader defaults to UTF-8 without requiring a BOM; preserve existing BOM explicitly.
            if (encoding.CodePage == Encoding.UTF8.CodePage)
            {
                byte[] bytes = File.ReadAllBytes(path);
                encoding = new UTF8Encoding(bytes.Length >= 3 && bytes[0] == 0xEF && bytes[1] == 0xBB && bytes[2] == 0xBF);
            }
        }
        else if (expectedText != null) throw new IOException("Исходный файл был удалён. Используйте «Сохранить как».");
        string temp = Path.Combine(Path.GetDirectoryName(Path.GetFullPath(path))!, "." + Path.GetFileName(path) + "." + Guid.NewGuid().ToString("N") + ".tmp");
        try
        {
            File.WriteAllText(temp, text, encoding);
            File.Move(temp, path, true);
        }
        finally { if (File.Exists(temp)) File.Delete(temp); }
    }
}
