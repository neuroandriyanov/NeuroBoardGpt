namespace RoutePcb.Core;

public sealed record NetRoutingRules(double Width, double Clearance);

public static class RoutingRules
{
    public static Dictionary<string, NetRoutingRules> Resolve(Board board)
    {
        var result = new Dictionary<string, NetRoutingRules>(StringComparer.Ordinal);
        double scale = Numbers.UnitScale(board.Source.Node("network")?.Node("unit")?.Value(0) ?? board.Unit);
        foreach (var net in board.Nets)
        {
            double? width = board.Width, clearance = board.Clearance;
            foreach (var cls in board.Source.Node("network")?.Nodes("class") ?? [])
            {
                if (!cls.Values.Skip(1).Contains(net.Name)) continue;
                foreach (var rule in cls.Nodes("rule"))
                {
                    if (rule.Node("width") is { } w) width = Numbers.Read(w.Value(0)) * scale;
                    if (rule.Node("clearance") is { } c) clearance = Numbers.Read(c.Value(0)) * scale;
                }
            }
            width = net.Width ?? width; clearance = net.Clearance ?? clearance;
            foreach (var cls in board.Commands.Classes.Where(c => c.Nets.Contains(net.Name)))
            {
                width = cls.Width ?? width; clearance = cls.Clearance ?? clearance;
            }
            if (width is not > 0 || clearance is not >= 0 || !double.IsFinite(width.Value) || !double.IsFinite(clearance.Value))
                throw new InvalidOperationException($"Цепь {net.Name}: задайте ширину и зазор.");
            result.Add(net.Name, new(width.Value, clearance.Value));
        }
        return result;
    }

    public static void Validate(Board board)
    {
        if (board.Boundaries.Count == 0) throw new InvalidOperationException("Для расчёта необходим контур платы.");
        if (board.Boundaries.Any(s => s.Kind == "circle" || s.Points.Length < 3) || board.Shapes.Concat(board.Boundaries).Any(s => s.Windows.Any(w => w.Length < 3)))
            throw new InvalidOperationException("Этап 1 требует многоугольные контуры платы и вырезов.");
        if (board.Commands.Warnings.Any(w => w.StartsWith("DO:") || w.StartsWith("Неизвестный класс")))
            throw new InvalidOperationException("Правила DO прочитаны с ошибками. Исправьте их перед расчётом.");
        if (board.Warnings.Any(w => w.StartsWith("Неподдерживаемая геометрия") || w.StartsWith("Отсутствует посадочное") || w.StartsWith("Неизвестный padstack")))
            throw new InvalidOperationException("Геометрия платы прочитана не полностью. Расчёт остановлен: проверьте предупреждения импорта.");
        void Check(SNode n, string parent = "")
        {
            if (n.Head is "layer_rule" or "class_class" or "fromto" or "region" or "clearance_class") throw new InvalidOperationException($"Этап 1 пока не поддерживает ограничение DSN: {n.Head}.");
            if (n.Head == "rule")
            {
                if (parent is not "structure" and not "net" and not "class") throw new InvalidOperationException("Этап 1 пока не поддерживает локальные правила DSN: " + parent);
                foreach (var c in n.Children.Where(x => x.Atom == null))
                    if (c.Head is not "width" and not "clearance" || c.Values.Length != 1 || c.Children.Any(x => x.Atom == null))
                        throw new InvalidOperationException($"Этап 1 пока не поддерживает правило DSN: {c.Head}.");
            }
            if (n.Head == "circuit" && n.Children.Any(x => x.Atom == null && x.Head != "use_via"))
                throw new InvalidOperationException("Этап 1 пока не поддерживает эти ограничения circuit в DSN.");
            foreach (var c in n.Children.Where(x => x.Atom == null)) Check(c, n.Head);
        }
        Check(board.Source);
        foreach (var line in board.Commands.Lines)
        {
            string key = line.Split(' ', StringSplitOptions.RemoveEmptyEntries).FirstOrDefault()?.ToLowerInvariant() ?? "";
            bool accepted = key is "bestsave" or "unit" or "bus" or "route" or "clean" or "filter" or "recorner" or "fanout" or "fan-out";
            accepted |= line.StartsWith("define ", StringComparison.OrdinalIgnoreCase);
            accepted |= line.StartsWith("grid wire ", StringComparison.OrdinalIgnoreCase) || line.StartsWith("grid via ", StringComparison.OrdinalIgnoreCase);
            accepted |= line.StartsWith("set pad_wire_necking ", StringComparison.OrdinalIgnoreCase);
            accepted |= line.Equals("select all nets", StringComparison.OrdinalIgnoreCase) || line.StartsWith("unselect net ", StringComparison.OrdinalIgnoreCase);
            if (key is "rule" or "circuit")
            {
                var n = SExpression.Parse("(" + line + ")");
                accepted = n.Value(0) == "class" && n.Children.Where(x => x.Atom == null).All(x => (x.Head == "use_via" || (x.Head is "width" or "clearance" && x.Values.Length == 1)) && x.Children.All(c => c.Atom != null));
            }
            if (!accepted) throw new InvalidOperationException("Неподдерживаемая команда DO: " + line);
        }
    }
}
