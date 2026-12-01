namespace RoutePcb.Core;

public static class DsnReader
{
    private static readonly string[] Colors = ["#F29C73", "#72C996", "#C9A4EF", "#70B7F1", "#E4CB78", "#E789AD"];

    public static Board Load(string dsnPath, string? doPath = null)
    {
        if (!Path.GetExtension(dsnPath).Equals(".dsn", StringComparison.OrdinalIgnoreCase)) throw new ArgumentException("Ожидается файл .dsn.");
        if (doPath != null && !Path.GetExtension(doPath).Equals(".do", StringComparison.OrdinalIgnoreCase)) throw new ArgumentException("Ожидается файл .do.");
        string ReadFile(string path)
        {
            if (new FileInfo(path).Length > 64 * 1024 * 1024) throw new FormatException("Файл превышает 64 МБ.");
            return File.ReadAllText(path);
        }
        var board = Read(ReadFile(dsnPath), doPath == null ? null : ReadFile(doPath), Path.GetFileName(dsnPath));
        board.DsnPath = Path.GetFullPath(dsnPath); board.DoPath = doPath == null ? null : Path.GetFullPath(doPath);
        return board;
    }

    public static Board Read(string text, string? doText = null, string name = "board.dsn")
    {
        var root = SExpression.Parse(text);
        if (!root.Head.Equals("pcb", StringComparison.OrdinalIgnoreCase)) throw new FormatException("Корень DSN должен быть (pcb ...).");
        string unit = root.Node("unit")?.Value(0) ?? root.Node("resolution")?.Value(0) ?? "inch";
        double scale = Numbers.UnitScale(unit);
        var board = new Board { Name = name, Unit = unit, Resolution = (int)Numbers.Read(root.Node("resolution")?.Value(1, "2540000") ?? "2540000"), Source = root, SourceText = text };
        var structure = root.Node("structure") ?? throw new FormatException("В DSN отсутствует structure.");
        double SectionScale(SNode? section) => section?.Node("unit") is { } u ? Numbers.UnitScale(u.Value(0)) : scale;
        double ss = SectionScale(structure);
        foreach (var layer in structure.Nodes("layer"))
            board.Layers.Add(new(layer.Value(0), layer.Node("type")?.Value(0) ?? "signal", Colors[board.Layers.Count % Colors.Length], layer.Node("use_net")?.Values ?? []));
        if (board.Layers.Count == 0) throw new FormatException("В DSN нет слоёв.");
        if (board.Layers.Select(l => l.Name).Distinct().Count() != board.Layers.Count) throw new FormatException("Повторяющиеся имена слоёв.");
        double? Rule(SNode owner, string kind, double factor) => owner.Nodes("rule").SelectMany(n => n.Nodes(kind)).Select(n => (double?)(Numbers.Read(n.Value(0)) * factor)).LastOrDefault();
        board.Width = Rule(structure, "width", ss); board.Clearance = Rule(structure, "clearance", ss);
        double? PropertyDistance(SNode owner, string key, double factor)
        {
            var value = owner.Node("property")?.Node(key);
            if (value == null) return null;
            if (value.Values.Length != 1) throw new FormatException($"Некорректное свойство {key}.");
            double distance = Numbers.Read(value.Value(0)) * factor;
            if (distance < 0) throw new FormatException($"Отрицательное расстояние {key}.");
            return distance;
        }
        board.CopperEdgeClearance = PropertyDistance(structure, "pcb_gpt_copper_edge", ss);

        Shape? ReadShape(SNode node, double factor, string role, string? net = null)
        {
            var v = node.Values;
            Point2[] Points(int start) => Enumerable.Range(0, (v.Length - start) / 2).Select(i => new Point2(Numbers.Read(v[start + i * 2]) * factor, Numbers.Read(v[start + i * 2 + 1]) * factor)).ToArray();
            Shape? shape = null;
            switch (node.Head.ToLowerInvariant())
            {
                case "rect" when v.Length == 5:
                    var r = Points(1);
                    shape = new("polygon", v[0], [r[0], new(r[1].X, r[0].Y), r[1], new(r[0].X, r[1].Y)]); break;
                case "circle" when v.Length is 2 or 4:
                    shape = new("circle", v[0], v.Length == 4 ? Points(2) : [new(0, 0)], Diameter: Numbers.Read(v[1]) * factor); break;
                case "path" or "polygon" when v.Length >= 6 && v.Length % 2 == 0:
                    shape = new(node.Head.ToLowerInvariant(), v[0], Points(2), Numbers.Read(v[1]) * factor); break;
                default:
                    board.Warnings.Add($"Неподдерживаемая геометрия {node.Head}: {string.Join(' ', v.Take(5))}"); break;
            }
            return shape == null ? null : shape with { Role = role, Net = net };
        }
        IEnumerable<Shape> ShapesOf(SNode container, double factor, string role, string? net = null)
        {
            foreach (var child in container.Children.Where(n => n.Atom == null && n.Head != "window"))
            {
                if (child.Head is "rule" or "clearance_class" or "rotate" or "property") continue;
                if (ReadShape(child, factor, role, net) is not { } s) continue;
                var windows = container.Nodes("window").SelectMany(w => w.Children.Where(n => n.Atom == null)).Select(n => ReadShape(n, factor, role)).Where(n => n != null).Select(n => n!.Points).ToArray();
                var property = container.Node("property");
                yield return s with { Windows = windows,
                    Id = property?.Node("pcb_gpt_id")?.Value(0),
                    KeepoutNets = property?.Node("pcb_gpt_nets")?.Values,
                    KeepoutKinds = property?.Node("pcb_gpt_kinds")?.Values,
                    CopperClearance = PropertyDistance(container, "pcb_gpt_clearance", factor) };
            }
        }
        foreach (var boundary in structure.Nodes("boundary")) board.Boundaries.AddRange(ShapesOf(boundary, ss, "boundary"));
        foreach (var plane in structure.Nodes("plane")) board.Shapes.AddRange(ShapesOf(plane, ss, "plane", plane.Value(0)));
        foreach (var ko in structure.Children.Where(n => n.Head is "keepout" or "via_keepout" or "wire_keepout")) board.Shapes.AddRange(ShapesOf(ko, ss, "keepout").Select(s => s with { KeepoutKind = ko.Head }));

        var network = root.Node("network");
        double ns = SectionScale(network);
        var assignments = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (var net in network?.Nodes("net") ?? [])
        {
            string netName = net.Value(0); var pins = net.Node("pins")?.Values ?? [];
            board.Nets.Add(new(netName, pins, Rule(net, "width", ns), Rule(net, "clearance", ns)));
            foreach (string pin in pins)
                if (!assignments.TryAdd(pin, netName)) board.Warnings.Add($"Вывод {pin} указан более одного раза в цепях.");
        }
        var library = root.Node("library"); double ls = SectionScale(library);
        var images = (library?.Nodes("image") ?? []).ToDictionary(n => n.Value(0), StringComparer.Ordinal);
        var padstacks = (library?.Nodes("padstack") ?? []).ToDictionary(n => n.Value(0), StringComparer.Ordinal);
        foreach (var viaName in structure.Node("via")?.Values ?? [])
            if (padstacks.TryGetValue(viaName, out var viaStack))
                board.ViaStyles.Add(new(viaName, viaStack.Nodes("shape").SelectMany(s => ShapesOf(s, ls, "via")).ToArray()));
        string MirrorLayer(string layer)
        {
            int index = board.Layers.FindIndex(l => l.Name == layer);
            return index < 0 ? layer : board.Layers[board.Layers.Count - index - 1].Name;
        }
        var placement = root.Node("placement"); double ps = SectionScale(placement);
        bool rotateFirst = placement?.Node("place_control")?.Node("flip_style")?.Value(0) == "rotate_first";
        foreach (var comp in placement?.Nodes("component") ?? [])
        {
            string footprint = comp.Value(0);
            if (!images.TryGetValue(footprint, out var image)) { board.Warnings.Add($"Отсутствует посадочное место {footprint}."); continue; }
            foreach (var place in comp.Nodes("place"))
            {
                string reference = place.Value(0), side = place.Value(3);
                var origin = new Point2(Numbers.Read(place.Value(1)) * ps, Numbers.Read(place.Value(2)) * ps);
                double rotation = Numbers.Read(place.Value(4)); bool back = side.Equals("back", StringComparison.OrdinalIgnoreCase);
                Point2 Transform(Point2 p)
                {
                    if (back && !rotateFirst) p = p with { X = -p.X };
                    p = p.Rotate(rotation);
                    if (back && rotateFirst) p = p with { X = -p.X };
                    return new(p.X + origin.X, p.Y + origin.Y);
                }
                int first = board.Shapes.Count;
                foreach (var outline in image.Nodes("outline"))
                    board.Shapes.AddRange(ShapesOf(outline, ls, "outline").Select(s => s.Transform(Transform, back ? MirrorLayer(s.Layer) : s.Layer) with { Component = reference }));
                foreach (var ko in image.Children.Where(n => n.Head is "keepout" or "via_keepout" or "wire_keepout"))
                    board.Shapes.AddRange(ShapesOf(ko, ls, "keepout").Select(s => s.Transform(Transform, back ? MirrorLayer(s.Layer) : s.Layer) with { Component = reference, KeepoutKind = ko.Head }));
                var componentPads = new List<Pad>();
                foreach (var pin in image.Nodes("pin"))
                {
                    string stackName = pin.Value(0), pinId = pin.Value(1), key = reference + "-" + pinId;
                    var local = new Point2(Numbers.Read(pin.Value(2)) * ls, Numbers.Read(pin.Value(3)) * ls);
                    double angle = pin.Node("rotate") is { } rot ? Numbers.Read(rot.Value(0)) : 0;
                    string? net = assignments.GetValueOrDefault(key);
                    componentPads.Add(new(pinId, stackName, Transform(local), net));
                    if (!padstacks.TryGetValue(stackName, out var padstack)) { board.Warnings.Add($"Неизвестный padstack {stackName} ({key})."); continue; }
                    Point2 PinTransform(Point2 p) { p = p.Rotate(angle); return Transform(new(p.X + local.X, p.Y + local.Y)); }
                    foreach (var shape in padstack.Nodes("shape").SelectMany(n => ShapesOf(n, ls, "pad", net)))
                    {
                        // Through-hole stacks have explicit per-layer shapes: flipping must not swap inner layers.
                        bool singleSided = padstack.Nodes("shape").Count() == 1;
                        board.Shapes.Add(shape.Transform(PinTransform, back && singleSided ? MirrorLayer(shape.Layer) : shape.Layer) with { Component = reference, Pin = pinId });
                    }
                }
                var bounds = Bounds2.From(board.Shapes.Skip(first).SelectMany(s => new[] { new Point2(s.Bounds.X, s.Bounds.Y), new Point2(s.Bounds.X + s.Bounds.Width, s.Bounds.Y + s.Bounds.Height) }));
                board.Components.Add(new(reference, footprint, origin, side, rotation, componentPads.ToArray(), bounds));
            }
        }
        var wiring = root.Node("wiring"); double ws = SectionScale(wiring);
        foreach (var wire in wiring?.Nodes("wire") ?? [])
        {
            foreach (var n in wire.Children.Where(n => n.Head is "path" or "polygon" or "rect" or "circle"))
                if (ReadShape(n, ws, "wire", wire.Node("net")?.Value(0)) is { } s) board.Shapes.Add(s with { Id = "wire-" + board.Shapes.Count, FixedType = wire.Node("type")?.Value(0) });
            board.WireCount++;
        }
        foreach (var via in wiring?.Nodes("via") ?? [])
        {
            string nameVia = via.Value(0); var point = new Point2(Numbers.Read(via.Value(1)) * ws, Numbers.Read(via.Value(2)) * ws);
            if (padstacks.TryGetValue(nameVia, out var stack))
            {
                var pads = stack.Nodes("shape").SelectMany(s => ShapesOf(s, ls, "via", via.Node("net")?.Value(0))).ToArray();
                if (!board.ViaStyles.Any(v => v.Name == nameVia)) board.ViaStyles.Add(new(nameVia, pads));
                board.Shapes.AddRange(pads.Select(s => s.Transform(p => new(p.X + point.X, p.Y + point.Y)) with { Id = "via-" + board.ViaCount, Padstack = nameVia, ViaPosition = point, FixedType = via.Node("type")?.Value(0) }));
            }
            else board.Warnings.Add($"Неизвестный padstack переходного отверстия: {nameVia}.");
            board.ViaCount++;
        }
        var knownPins = board.Components.SelectMany(c => c.Pads.Select(p => c.Reference + "-" + p.Id)).ToHashSet(StringComparer.Ordinal);
        foreach (var pin in assignments.Keys.Where(p => !knownPins.Contains(p))) board.Warnings.Add($"Цепь ссылается на отсутствующий вывод: {pin}");
        if (board.Components.Select(c => c.Reference).Distinct().Count() != board.Components.Count) throw new FormatException("Повторяющиеся обозначения компонентов.");
        if (doText != null)
        {
            board.Commands = DoReader.Read(doText, unit);
            board.Warnings.AddRange(board.Commands.Warnings);
            foreach (var grid in structure.Nodes("grid"))
                if (board.Commands.Grids.TryGetValue(grid.Value(0), out double doGrid) && Math.Abs(doGrid - Numbers.Read(grid.Value(1)) * ss) > 1e-6)
                    board.Warnings.Add($"Сетка {grid.Value(0)} различается в DSN и DO; для предпросмотра используется геометрия DSN.");
        }
        if (board.Shapes.Count == 0 && board.Boundaries.Count == 0) throw new FormatException("В файле нет поддерживаемой геометрии.");
        return board;
    }
}
