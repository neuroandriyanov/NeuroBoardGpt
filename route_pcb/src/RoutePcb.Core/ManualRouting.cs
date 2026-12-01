using System.Diagnostics;
using static RoutePcb.Core.RoutingPaths;

namespace RoutePcb.Core;

public sealed record ManualNode(Point2 Position, double RadiusMm = 0);
public sealed record ManualPath(string Id, string Layer, double Width, ManualNode[] Nodes);
public sealed record ManualVia(string Id, Point2 Position, string Padstack);
public sealed record ManualPinExit(string Pin, string Layer, Point2 Center, Point2 End);
public sealed record ManualDraft(string Net, ManualPath[] Paths, ManualVia[] Vias);
public sealed record ManualIssue(string Code, string Message, string? Path = null, int? Node = null, Point2? Position = null);
public sealed record ManualCheck(bool Valid, bool Connected, string[][] PinGroups, ManualIssue[] Issues, RoutedWire[] Wires, RoutedVia[] Vias)
{ public bool CanCommit => Valid && Connected; }
public sealed record ManualEdit(string Operation, string? Path = null, int? Node = null, Point2? Position = null,
    string? Layer = null, double? Width = null, ManualNode[]? Nodes = null, double? Dx = null, double? Dy = null,
    double? RadiusMm = null, string? Via = null, string? Padstack = null);

// A detached transaction: incomplete/invalid drafts are visible, but never become board copper.
public sealed class ManualRouteSession
{
    public const double ArcToleranceMm = .001;
    public string Id { get; } = Guid.NewGuid().ToString("N");
    public int Revision { get; private set; }
    public Board Board { get; }
    public string Net { get; }
    public RoutingOrderOptions Options { get; }
    public NetRoutingRules Rule { get; }
    public ManualDraft Draft { get; private set; }
    private readonly Stack<ManualDraft> undo = [], redo = [];
    public bool CanUndo => undo.Count > 0;
    public bool CanRedo => redo.Count > 0;
    public string[] Layers => Board.Layers.Where(l => l.Type == "signal" && (l.Nets.Length == 0 || l.Nets.Contains(Net))).Select(l => l.Name).ToArray();
    public string[] ViaStyles => new RoutingVias(Board, RoutingRules.Resolve(Board)).Allowed(Net).Select(v => v.Name).ToArray();
    public ManualRouteSession(Board board, string net, RoutingOrderOptions options, ManualDraft? draft = null)
    {
        RoutingRules.Validate(board); RoutingOrderCalculator.ValidateOptions(options);
        if (!board.Nets.Any(n => n.Name == net) || board.Commands.ExcludedNets.Contains(net)) throw new ArgumentException("Цепь не найдена или исключена из трассировки.");
        Board = RoutingCopper.Copy(board); Net = net; Options = options; Rule = RoutingRules.Resolve(board)[net];
        Draft = draft ?? new(net, [], []); ValidateStructure();
    }
    private static string NewId() => Guid.NewGuid().ToString("N")[..12];
    private static bool Finite(Point2 p) => double.IsFinite(p.X) && double.IsFinite(p.Y) && Math.Abs(p.X) < 1e7 && Math.Abs(p.Y) < 1e7;
    private void ValidateStructure()
    {
        if (Draft.Net != Net || Draft.Paths.Length > 500 || Draft.Vias.Length > 500 || Draft.Paths.Sum(p => p.Nodes.Length) > 10000) throw new ArgumentException("Слишком большой или неверный черновик.");
        if (Draft.Paths.Select(p => p.Id).Distinct().Count() != Draft.Paths.Length || Draft.Vias.Select(v => v.Id).Distinct().Count() != Draft.Vias.Length) throw new ArgumentException("Повтор идентификатора.");
        foreach (var path in Draft.Paths)
            if (!Layers.Contains(path.Layer) || !double.IsFinite(path.Width) || path.Width < Rule.Width - 1e-9 || path.Width > 20 || path.Nodes.Length == 0 ||
                path.Nodes.Any(n => !Finite(n.Position) || !double.IsFinite(n.RadiusMm) || n.RadiusMm < 0 || n.RadiusMm > 100))
                throw new ArgumentException($"Дорожка {path.Id}: допустимый сигнальный слой, ширина ≥ {Rule.Width:G6} мм, конечные координаты и радиус 0–100 мм.");
        foreach (var via in Draft.Vias)
            if (!Finite(via.Position) || !Options.AllowVias || !ViaStyles.Contains(via.Padstack)) throw new ArgumentException("Недопустимый тип перехода или переходы запрещены.");
    }
    public void Apply(int expectedRevision, params ManualEdit[] edits)
    {
        if (expectedRevision != Revision) throw new InvalidOperationException("Черновик изменился. Обновите pcb_manual_status и повторите действие.");
        if (edits.Length is < 1 or > 200) throw new ArgumentException("От 1 до 200 операций за запрос.");
        if (edits.Length == 1 && edits[0].Operation is "undo" or "redo")
        {
            var from = edits[0].Operation == "undo" ? undo : redo; var to = edits[0].Operation == "undo" ? redo : undo;
            if (from.Count == 0) throw new InvalidOperationException("Нет действий для отмены/повтора.");
            to.Push(Draft); Draft = from.Pop(); Revision++; return;
        }
        var before = Draft;
        try { foreach (var e in edits) Edit(e); ValidateStructure(); }
        catch { Draft = before; throw; }
        undo.Push(before); redo.Clear(); Revision++;
    }
    private void Edit(ManualEdit e)
    {
        var paths = Draft.Paths.ToList(); var vias = Draft.Vias.ToList();
        int index = e.Path == null ? -1 : paths.FindIndex(p => p.Id == e.Path);
        ManualPath Path() => index >= 0 ? paths[index] : throw new ArgumentException("Дорожка не найдена.");
        Point2 Position() => e.Position is { } p && Finite(p) ? p : throw new ArgumentException("Укажите конечные координаты position.");
        int Node(ManualPath path, bool insert = false) => e.Node is { } n && n >= 0 && n < path.Nodes.Length + (insert ? 1 : 0) ? n : throw new ArgumentException("Узел не найден (нумерация с нуля).");
        Point2 Shift(Point2 p)
        {
            if (e.Dx == null && e.Dy == null) throw new ArgumentException("Укажите dx или dy в миллиметрах.");
            return new(p.X + (e.Dx ?? 0), p.Y + (e.Dy ?? 0));
        }
        switch (e.Operation)
        {
            case "set_path":
                var set = new ManualPath(e.Path ?? NewId(), e.Layer ?? (index >= 0 ? paths[index].Layer : Layers[0]), e.Width ?? (index >= 0 ? paths[index].Width : Rule.Width), e.Nodes ?? throw new ArgumentException("Укажите nodes."));
                if (index >= 0) paths[index] = set; else paths.Add(set); break;
            case "append_point":
                if (index < 0) paths.Add(new(e.Path ?? NewId(), e.Layer ?? Layers[0], e.Width ?? Rule.Width, [new(Position())]));
                else paths[index] = Path() with { Nodes = [.. Path().Nodes, new(Position())] }; break;
            case "route_to":
                var route = index >= 0 ? Path() : new ManualPath(e.Path ?? NewId(), e.Layer ?? Layers[0], e.Width ?? Rule.Width, []);
                route = route with { Nodes = Append(route, Position()) };
                if (index >= 0) paths[index] = route; else paths.Add(route); break;
            case "insert_node":
                var ins = Path(); var list = ins.Nodes.ToList(); list.Insert(Node(ins, true), new(Position())); paths[index] = ins with { Nodes = list.ToArray() }; break;
            case "move_node":
            case "set_corner":
            case "delete_node":
                var path = Path(); var nodes = path.Nodes.ToList(); int n = Node(path);
                if (e.Operation == "delete_node") nodes.RemoveAt(n);
                else if (e.Operation == "move_node") nodes[n] = nodes[n] with { Position = e.Position ?? Shift(nodes[n].Position) };
                else nodes[n] = nodes[n] with { RadiusMm = e.RadiusMm ?? throw new ArgumentException("Радиус в мм; 0 — угол.") };
                if (nodes.Count == 0) paths.RemoveAt(index); else paths[index] = path with { Nodes = nodes.ToArray() }; break;
            case "move_path":
                paths[index = paths.IndexOf(Path())] = Path() with { Nodes = Path().Nodes.Select(n => n with { Position = Shift(n.Position) }).ToArray() }; break;
            case "move_net":
                paths = paths.Select(p => p with { Nodes = p.Nodes.Select(n => n with { Position = Shift(n.Position) }).ToArray() }).ToList();
                vias = vias.Select(v => v with { Position = Shift(v.Position) }).ToList(); break;
            case "delete_path": paths.Remove(Path()); break;
            case "set_width":
                double width = e.Width ?? throw new ArgumentException("Укажите width.");
                if (e.Path == null) paths = paths.Select(p => p with { Width = width }).ToList(); else paths[index] = Path() with { Width = width }; break;
            case "change_layer": paths[index = paths.IndexOf(Path())] = Path() with { Layer = e.Layer ?? throw new ArgumentException("Укажите layer. Соединение между слоями требует перехода.") }; break;
            case "insert_via":
                vias.Add(new(e.Via ?? NewId(), Position(), e.Padstack ?? ViaStyles.FirstOrDefault() ?? throw new InvalidOperationException("Нет разрешённых переходов."))); break;
            case "move_via":
            case "delete_via":
                int vi = vias.FindIndex(v => v.Id == e.Via); if (vi < 0) throw new ArgumentException("Переход не найден.");
                var old = vias[vi];
                if (e.Operation == "delete_via") vias.RemoveAt(vi);
                else
                {
                    var pos = e.Position ?? Shift(old.Position); vias[vi] = old with { Position = pos };
                    paths = paths.Select(p => p with { Nodes = p.Nodes.Select(n => n.Position.Distance(old.Position) < 1e-7 ? n with { Position = pos } : n).ToArray() }).ToList();
                }
                break;
            case "clear": paths.Clear(); vias.Clear(); break;
            default: throw new ArgumentException("Неизвестная операция: " + e.Operation);
        }
        Draft = new(Net, paths.ToArray(), vias.ToArray());
    }

    // Circular fillets with bounded chord error. DRC adds the sagitta to the swept radius.
    public static Point2[] Geometry(ManualPath path)
    {
        var nodes = path.Nodes; if (nodes.Length == 0) return [];
        var output = new List<Point2> { nodes[0].Position }; double previousTrim = 0;
        if (nodes[0].RadiusMm != 0 || nodes[^1].RadiusMm != 0) throw new ArgumentException("Радиус задаётся только внутреннему узлу.");
        for (int i = 1; i < nodes.Length - 1; i++)
        {
            var a = nodes[i - 1].Position; var b = nodes[i].Position; var c = nodes[i + 1].Position;
            var u = Unit(Sub(b, a)); var v = Unit(Sub(c, b)); double r = nodes[i].RadiusMm;
            if (r == 0) { output.Add(b); previousTrim = 0; continue; }
            double angle = Math.Acos(Math.Clamp(Dot(u, v), -1, 1));
            if (angle < 1e-5 || angle >= Math.PI - 1e-5) throw new ArgumentException("Радиус требует поворот без разворота на 180°.");
            double trim = r * Math.Tan(angle / 2);
            if (trim + previousTrim >= a.Distance(b) - 1e-7 || trim >= b.Distance(c) - 1e-7) throw new ArgumentException("Радиус не помещается между соседними узлами.");
            var start = Sub(b, Scale(u, trim)); var end = Add(b, Scale(v, trim));
            double sign = Math.Sign(u.X * v.Y - u.Y * v.X);
            var center = Add(start, Scale(new(-u.Y, u.X), r * sign));
            double theta = Math.Atan2(start.Y - center.Y, start.X - center.X);
            int count = Math.Max(2, (int)Math.Ceiling(angle / (2 * Math.Acos(Math.Clamp(1 - ArcToleranceMm / r, -1, 1)))));
            if (count > 1000) throw new ArgumentException("Слишком большой радиус.");
            output.Add(start);
            for (int k = 1; k < count; k++) output.Add(Add(center, new(r * Math.Cos(theta + sign * angle * k / count), r * Math.Sin(theta + sign * angle * k / count))));
            output.Add(end); previousTrim = trim;
        }
        if (nodes.Length > 1) output.Add(nodes[^1].Position);
        return Simplify(output);
    }
    public ManualCheck Check()
    {
        var issues = new List<ManualIssue>(); var wires = new List<RoutedWire>(); var vias = new List<RoutedVia>();
        var rules = RoutingRules.Resolve(Board); var spaces = Layers.ToDictionary(l => l, l => new RoutingSpace(Board, l, rules));
        var viaEngine = new RoutingVias(Board, rules);
        foreach (var v in Draft.Vias)
        {
            var placed = viaEngine.Place(Net, v.Position, viaEngine.Allowed(Net).Where(s => s.Name == v.Padstack).ToArray());
            if (placed == null) issues.Add(new("via_clearance", "Переход нарушает зазор, контур платы или сетку переходных.", v.Id, Position: v.Position));
            else vias.Add(placed);
        }
        if (!RoutingVias.Spacing(vias.ToArray(), Rule.Clearance)) issues.Add(new("via_spacing", "Переходы расположены слишком близко."));
        var net = Board.Nets.Single(n => n.Name == Net); var layers = Board.Layers.Where(l => Layers.Contains(l.Name)).ToArray();
        foreach (var path in Draft.Paths)
        {
            Point2[] points;
            try { points = Geometry(path); }
            catch (ArgumentException e) { issues.Add(new("corner", e.Message, path.Id)); continue; }
            if (points.Length < 2) { issues.Add(new("unfinished", "Добавьте следующий узел дорожки.", path.Id)); continue; }
            var rule = new NetRoutingRules(path.Width + (path.Nodes.Any(n => n.RadiusMm > 0) ? 2 * ArcToleranceMm : 0), Rule.Clearance);
            var ports = RoutingPaths.Ports(Board, Net, net.Pins, layers, layers.Select(l => spaces[l.Name]).ToArray(), rule, Options.PadExitMm);
            EscapePort? Escape(Point2 center, Point2 next) =>
                ports.FirstOrDefault(p => layers[p.Layer].Name == path.Layer && MatchesEscape(p, center, next));
            var first = Escape(points[0], points[1]);
            var last = Escape(points[^1], points[^2]);
            for (int i = 1; i < points.Length; i++)
            {
                bool clear = ClearSegment(spaces[path.Layer], points[i - 1], points[i], Net, rule,
                    i == 1 ? first : null, i == points.Length - 1 ? last : null);
                if (!clear) issues.Add(new("clearance", "Нарушен зазор, граница платы или прямой выход из площадки.", path.Id, i, points[i]));
            }
            var control = path.Nodes.Select(n => n.Position).ToArray();
            for (int i = 1; i < control.Length; i++)
            {
                if (control[i].Distance(control[i - 1]) < 1e-7) issues.Add(new("duplicate_node", "Совпадающие узлы.", path.Id, i, control[i]));
                if (!Octilinear(control[i - 1], control[i]) && !(i == 1 && first != null) && !(i == control.Length - 1 && last != null))
                    issues.Add(new("angle", "Прямой участок должен идти под углом 0°, 45° или 90°.", path.Id, i, control[i]));
                if (i > 1 && i < control.Length - 1 && path.Nodes[i - 1].RadiusMm == 0 && path.Nodes[i].RadiusMm == 0 && control[i - 1].Distance(control[i]) < Options.MinStraightMm - 1e-7)
                    issues.Add(new("short_segment", "Короткий участок между поворотами.", path.Id, i, control[i]));
            }
            for (int i = 1; i < control.Length - 1; i++)
                if (Dot(Unit(Sub(control[i], control[i - 1])), Unit(Sub(control[i + 1], control[i]))) < -1e-7)
                    issues.Add(new("reverse", "Поворот более 90°: измените узлы.", path.Id, i, control[i]));
            wires.Add(new(Net, path.Layer, path.Width, points));
        }
        var connectivity = new ManualConnectivity(Board, Net, wires.ToArray(), vias.ToArray());
        return new(issues.Count == 0, connectivity.Connected, connectivity.PinGroups, issues.ToArray(), wires.ToArray(), vias.ToArray());
    }
    public Board ProgressBoard()
    {
        var check = Check();
        if (!check.Valid) throw new InvalidOperationException(check.Issues.First().Message);
        if (check.Wires.Length == 0 && check.Vias.Length == 0) throw new InvalidOperationException("В черновике нет новой меди для сохранения.");
        var result = RoutingCopper.Copy(Board);
        RoutingCopper.AppendChecked(result, check.Wires, check.Vias);
        return result;
    }
    public NetRouteEstimate Result(NetRouteEstimate failed)
    {
        var check = Check();
        if (!check.CanCommit) throw new InvalidOperationException(check.Issues.FirstOrDefault()?.Message ?? "Не все выводы соединены. Завершите цепь перед продолжением.");
        return failed with
        {
            Status = "routed",
            Committed = true,
            Paths = check.Wires,
            Vias = check.Vias,
            LengthMm = UnionLength(check.Wires),
            Layer = string.Join(" + ", check.Wires.Select(w => w.Layer).Distinct()),
            Reason = "Проложена с ручной помощью.",
            ManualDraft = Draft
        };
    }
    public Point2 Snap(Point2 point, string layer, double tolerance, bool via = false)
    {
        if (!Finite(point) || !double.IsFinite(tolerance) || tolerance < 0 || tolerance > 10) throw new ArgumentException("Некорректная привязка.");
        if (!via)
        {
            var targets = Board.Components.SelectMany(c => c.Pads.Where(p => p.Net == Net && Board.Shapes.Any(s => s.Component == c.Reference && s.Pin == p.Id && (s.Layer == layer || s.Layer == "signal"))).Select(p => p.Position))
                .Concat(Draft.Paths.Where(p => p.Layer == layer).SelectMany(p => p.Nodes.Select(n => n.Position))).Concat(Draft.Vias.Select(v => v.Position)).OrderBy(p => p.Distance(point));
            if (targets.FirstOrDefault() is var closest && targets.Any() && closest.Distance(point) <= tolerance) return closest;
        }
        double step = Grid(via);
        return new(Math.Round(point.X / step) * step, Math.Round(point.Y / step) * step);
    }
    public double Grid(bool via = false)
    {
        double grid = RoutingPaths.Grid(Board, via ? "via" : "wire");
        return grid > 0 ? grid : .05;
    }
    public ManualPinExit[] PadExits()
    {
        var rules = RoutingRules.Resolve(Board); var layers = Board.Layers.Where(l => Layers.Contains(l.Name)).ToArray();
        return Ports(Board, Net, Board.Nets.Single(n => n.Name == Net).Pins, layers, layers.Select(l => new RoutingSpace(Board, l.Name, rules)).ToArray(), Rule, Options.PadExitMm)
            .Select(p => new ManualPinExit(p.Pin, layers[p.Layer].Name, p.Center, p.End)).ToArray();
    }
    // Interactive routing inserts legal pad escapes and 45-degree links, never a grid staircase.
    public ManualNode[] Append(ManualPath path, Point2 destination)
    {
        var nodes = path.Nodes.Select(n => n.Position).ToArray(); if (nodes.Length == 0) return [new(destination)];
        var rules = RoutingRules.Resolve(Board); var layers = Board.Layers.Where(l => Layers.Contains(l.Name)).ToArray();
        var spaces = layers.Select(l => new RoutingSpace(Board, l.Name, rules)).ToArray();
        var ports = RoutingPaths.Ports(Board, Net, Board.Nets.Single(n => n.Name == Net).Pins, layers, spaces, new(path.Width, Rule.Clearance), Options.PadExitMm).Where(p => layers[p.Layer].Name == path.Layer).ToArray();
        var starts = nodes.Length == 1 ? ports.Where(p => p.Center.Distance(nodes[^1]) < 1e-7).Select(p => p.End).ToArray() : [];
        var ends = ports.Where(p => p.Center.Distance(destination) < 1e-7).Select(p => p.End).ToArray();
        if (starts.Length == 0) starts = [nodes[^1]]; if (ends.Length == 0) ends = [destination];
        var candidates = starts.SelectMany(s => ends.SelectMany(t => Connect(s, t, Options.MinStraightMm).Select(link => Simplify(nodes.Concat(link).Append(destination)))))
            .Where(p => Clean(p, Options.MinStraightMm)).OrderBy(p => Score(p, Options.BendPenaltyMm)).ToArray();
        if (candidates.Length == 0) throw new InvalidOperationException("Не получается выполнить поворот. Добавьте промежуточный узел дальше от площадки.");
        var space = spaces[Array.FindIndex(layers, l => l.Name == path.Layer)];
        var chosen = candidates.FirstOrDefault(p => p.Skip(1).Zip(p, (b, a) => (a, b)).All(s =>
            space.Clear(s.a, s.b, Net, new(path.Width, Rule.Clearance), ports.FirstOrDefault(p => p.Center.Distance(s.a) < 1e-7 || p.Center.Distance(s.b) < 1e-7)?.Pin))) ?? candidates[0];
        return chosen.Select(p => path.Nodes.FirstOrDefault(n => n.Position.Distance(p) < 1e-7) ?? new(p)).ToArray();
    }
    public ManualDraft AutoComplete(CancellationToken token, string[]? searchLayers = null, int? maxConnections = null, string? startPin = null)
    {
        if (startPin != null && !Board.Nets.Single(n => n.Name == Net).Pins.Contains(startPin))
            throw new ArgumentException("Вывод не принадлежит выбранной цепи: " + startPin);
        if (startPin != null) maxConnections ??= 1;
        if (maxConnections is < 1 or > 1000) throw new ArgumentException("Лимит добавляемых соединений: 1–1000.");
        if (searchLayers != null && (searchLayers.Length == 0 || searchLayers.Any(l => !Layers.Contains(l))))
            throw new ArgumentException("Выберите хотя бы один разрешённый сигнальный слой для достройки.");
        var watch = Stopwatch.StartNew();
        var check = Check(); if (!check.Valid) throw new InvalidOperationException(check.Issues[0].Message);
        if (check.Connected) return Draft;
        var working = RoutingCopper.Copy(Board);
        working.Shapes.AddRange(check.Wires.Select(w => new Shape("path", w.Layer, w.Points, w.Width) { Role = "wire", Net = Net }));
        working.Shapes.AddRange(check.Vias.SelectMany(v => v.Pads));
        var connections = new ManualConnectivity(Board, Net, check.Wires, check.Vias);
        if (!connections.HasAllPins) throw new InvalidOperationException("Нет геометрии всех площадок цепи. Ручной черновик сохранён.");
        var rules = RoutingRules.Resolve(working);
        var layers = working.Layers.Where(l => Layers.Contains(l.Name) && (searchLayers == null || searchLayers.Contains(l.Name))).ToArray();
        var spaces = layers.Select(l => new RoutingSpace(working, l.Name, rules)).ToArray();
        var ports = Ports(working, Net, working.Nets.Single(n => n.Name == Net).Pins, layers, spaces, Rule, Options.PadExitMm)
            .Select(p => p with { Terminal = connections.GroupForPin(p.Pin) })
            .Concat(CopperPorts(Net, connections, connections.GroupCount, layers, spaces, Rule, token))
            .Distinct().ToArray();
        if (startPin != null)
        {
            int selected = connections.GroupForPin(startPin);
            if (!ports.Any(p => p.Terminal == selected))
                throw new InvalidOperationException("У группы выбранного вывода нет допустимого выхода: " + startPin);
            ports = ports.Select(p => p with { Terminal = p.Terminal == selected ? 0 : p.Terminal == 0 ? selected : p.Terminal }).ToArray();
        }
        var search = RoutingPasses.Run(working, Net, Rule, layers, spaces, ports, connections.GroupCount,
            new RoutingVias(working, rules), Options, watch, token, includeUnpinnedCopper: true, maxConnections: maxConnections, startGroupOnly: startPin != null);
        if (search.Route is not { } result) throw new InvalidOperationException(search.Reason + " Ручной черновик сохранён.");
        return new(Net, [.. Draft.Paths, .. result.Wires.Select(w => new ManualPath(NewId(), w.Layer, w.Width, w.Points.Select(p => new ManualNode(p)).ToArray()))],
            [.. Draft.Vias, .. result.Vias.Where(v => !Draft.Vias.Any(d => d.Position.Distance(v.Position) < 1e-7)).Select(v => new ManualVia(NewId(), v.Position, v.Padstack))]);
    }
}
