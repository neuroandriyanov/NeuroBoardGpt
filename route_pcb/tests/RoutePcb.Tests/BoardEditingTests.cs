using System.Globalization;
using RoutePcb.Core;

internal static class BoardEditingTests
{
    internal const string Fixture = """
        (pcb "" (unit mm) (resolution mm 1000)
          (structure (boundary (rect pcb 0 0 30 25)) (layer Top (type signal)) (layer Bottom (type signal))
            (via V) (grid via 0.1) (rule (width 0.2) (clearance 0.2)))
          (library (image P (outline (rect Top -0.5 -0.5 0.5 0.5)) (pin S 1 0 0))
            (padstack S (shape (circle Top 0.6)))
            (padstack V (shape (circle Top 0.8)) (shape (circle Bottom 0.8))))
          (placement (component P (place A 3 10 front 0) (place B 23 10 front 0) (place C 12 18 back 90)))
          (network (net N (pins A-1 B-1)) (net X (pins C-1)))
          (wiring (wire (path Top 0.2 3 10 10 10) (net N)) (wire (path Top 0.2 10 10 23 10) (net N))
            (via V 10 10 (net N))))
        """;
    private static Board Board() => DsnReader.Read(Fixture, name: "example board.dsn");
    private static void Check(bool value, string message = "Failed") { if (!value) throw new Exception(message); }
    private static void Reject(Action f) { bool failed = false; try { f(); } catch (ArgumentException) { failed = true; } catch (InvalidOperationException) { failed = true; } catch (FormatException) { failed = true; } Check(failed, "Expected rejection"); }
    public static void Run(Action<string, Action> test)
    {
        test("SES emits complete imported copper, database-unit scale, quoted identifiers and placement", () =>
        {
            var board = Board(); var old = CultureInfo.CurrentCulture;
            try
            {
                CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("ru-RU");
                string text = new SesWriter().Write(board);
                foreach (string scope in new[] { "placement", "routes" })
                    Check(text.Contains($"  ({scope}{Environment.NewLine}    (resolution mm 1000){Environment.NewLine}"),
                        $"Legacy readers need a standalone resolution line in {scope}");
                var root = SExpression.Parse(text);
                Check(root.Head == "session" && root.Node("base_design")!.Value(0) == "example board.dsn");
                var placement = root.Node("placement")!; var routes = root.Node("routes")!;
                Check(placement.Node("resolution")!.Values.SequenceEqual(["mm", "1000"]));
                Check(routes.Node("resolution")!.Values.SequenceEqual(["mm", "1000"]));
                var place = placement.Node("component")!.Nodes("place").Single(p => p.Value(0) == "C");
                Check(place.Value(1) == "12000" && place.Value(3) == "back" && place.Value(4) == "90");
                var net = routes.Node("network_out")!.Node("net")!;
                Check(net.Nodes("wire").Count() == 2 && net.Nodes("via").Count() == 1);
                var path = net.Node("wire")!.Node("path")!;
                Check(path.Value(1) == "200" && path.Value(2) == "3000" && path.Value(3) == "10000");
                Check(routes.Node("library_out")!.Node("padstack")!.Node("shape")!.Node("circle")!.Value(1) == "800");
            }
            finally { CultureInfo.CurrentCulture = old; }
        });
        test("SES uses the imported engineering unit and preserves source resolution", () =>
        {
            foreach (string unit in new[] { "mm", "mil", "inch", "cm", "um" })
            {
                var board = DsnReader.Read(Fixture.Replace("(unit mm) (resolution mm 1000)", $"(resolution {unit} 1000)"));
                var ses = SExpression.Parse(new SesWriter().Write(board));
                var placement = ses.Node("placement")!;
                var routes = ses.Node("routes")!;
                Check(routes.Node("resolution")!.Values.SequenceEqual([unit, "1000"]));
                Check(placement.Node("resolution")!.Values.SequenceEqual([unit, "1000"]));
                Check(placement.Node("component")!.Node("place")!.Value(1) == "3000");
                var net = routes.Node("network_out")!.Node("net")!;
                Check(net.Node("wire")!.Node("path")!.Values.SequenceEqual(["Top", "200", "3000", "10000", "10000", "10000"]));
                Check(net.Node("via")!.Values.SequenceEqual(["V", "10000", "10000"]));
                Check(routes.Node("library_out")!.Node("padstack")!.Node("shape")!.Node("circle")!.Value(1) == "800");
            }

            var mixedUnits = DsnReader.Read(Fixture.Replace("(resolution mm 1000)", "(resolution um 10)"));
            var mixedRoutes = SExpression.Parse(new SesWriter().Write(mixedUnits)).Node("routes")!;
            Check(mixedRoutes.Node("resolution")!.Values.SequenceEqual(["mm", "10000"]));
            Check(mixedRoutes.Node("network_out")!.Node("net")!.Node("wire")!.Node("path")!.Value(2) == "30000");

            mixedUnits.Warnings.Add("Неподдерживаемая геометрия qarc");
            Reject(() => new SesWriter().Write(mixedUnits));
        });
        test("SES leaves simple names bare in the single-quote dialect and preserves escaped names", () =>
        {
            foreach (char quote in new[] { '\'', '"' })
            {
                string input = Fixture.Replace("(pcb \"\"", $"(pcb {quote}{quote} (parser (string_quote {quote}))");
                const string name = "board 'single' \"double\" \\ name.dsn";
                var b = DsnReader.Read(input, name: name);
                string text = new SesWriter().Write(b);
                Check(text == text.ReplaceLineEndings(), "SES contains mixed line endings");
                Check(text.Contains($"(string_quote {quote})"));
                foreach (var (head, nameToken) in new[] { ("component", "P"), ("place", "A"), ("net", "N"),
                    ("padstack", "V"), ("path", "Top"), ("via", "V"), ("circle", "Bottom") })
                {
                    string identifier = quote == '\'' ? nameToken : $"{quote}{nameToken}{quote}";
                    string prefix = $"({head} {identifier}";
                    Check(text.Contains(prefix + " ") || text.Contains(prefix + Environment.NewLine),
                        $"Missing identifier {identifier} in {head}");
                }
                string expectedName = name.Replace("\\", "\\\\").Replace(quote.ToString(), "\\" + quote);
                Check(text.Contains($"(base_design {quote}{expectedName}{quote})"));
                var ses = SExpression.Parse(text);
                Check(ses.Node("base_design")!.Value(0) == name);
                Check(ses.Node("routes")!.Node("network_out")!.Node("net")!.Nodes("wire").Count() == 2);
                Check(ses.Node("routes")!.Node("parser")!.Node("string_quote")!.Value(0) == quote.ToString());
            }
            string defaults = new SesWriter().Write(Board());
            Check(defaults.StartsWith("(session \"example board.ses\"") && defaults.Contains("(string_quote \")"));
            Reject(() => new SesWriter().Write(DsnReader.Read(Fixture.Replace("(pcb \"\"", "(pcb \"\" (parser (string_quote invalid))"))));
        });
        test("Whole-board moves imported and excluded copper, checks stale revision, batch rollback and undo", () =>
        {
            var b = Board(); b.Commands.ExcludedNets.Add("N"); var s = new BoardEditSession(b); string id = b.Shapes.First(p => p.Role == "wire").Id!;
            s.Apply(0, new BoardEdit("move_wire", Id: id, Dy: 2));
            Check(b.Shapes.Single(p => p.Id == id).Points[0].Y == 10 && s.Draft.Shapes.Single(p => p.Id == id).Points[0].Y == 12);
            Reject(() => s.Apply(0, new BoardEdit("delete", Id: id))); string before = Bridge.Encode(BoardEditing.Snapshot(s.Draft));
            Reject(() => s.Apply(1, new BoardEdit("move_wire", Id: id, Dx: 2), new BoardEdit("delete", Id: "bad")));
            Check(before == Bridge.Encode(BoardEditing.Snapshot(s.Draft)) && s.Revision == 1);
            s.Apply(1, new BoardEdit("undo")); Check(s.Draft.Shapes.Single(p => p.Id == id).Points[0].Y == 10);
            s.Apply(2, new BoardEdit("redo")); Check(s.Draft.Shapes.Single(p => p.Id == id).Points[0].Y == 12);
        });
        test("Component move transforms pads and bounds; disconnected pins need explicit allowance", () =>
        {
            var b = Board(); var s = new BoardEditSession(b); s.Apply(0, new BoardEdit("move_component", Reference: "A", Position: new(3, 13), Rotation: 45));
            var c = s.Check(); Check(c.Valid && c.BrokenConnections.SequenceEqual(["N"]), Bridge.Encode(c)); Reject(() => s.Commit());
            var result = s.Commit(true); Check(result.Components[0].Pads[0].Position == new Point2(3, 13));
            var restored = BoardEditing.Restore(b, BoardEditing.Snapshot(result));
            Check(restored.Components[0].Rotation == 45 && restored.Components[0].Position == new Point2(3, 13));
            Check(restored.WireCount == 2 && restored.ViaCount == 1);
            var ses = SExpression.Parse(new SesWriter().Write(result));
            Check(ses.Node("placement")!.Node("component")!.Node("place")!.Value(2) == "13000");
        });
        test("Component boundary and foreign-copper collisions cannot bypass DRC even with allowUnrouted", () =>
        {
            var s = new BoardEditSession(Board()); s.Apply(0, new BoardEdit("move_component", Reference: "A", Position: new(0, 1)));
            Check(s.Check().Issues.Any(i => i.Code == "edge")); Reject(() => s.Commit(true));
            s.Apply(1, new BoardEdit("undo"));
            s.Apply(2, new BoardEdit("move_component", Reference: "C", Position: new(10, 10)));
            Check(s.Check().Issues.Any(i => i.Code == "clearance")); Reject(() => s.Commit(true));
        });
        test("Via move carries attached endpoints and enforces via grid and pad separation", () =>
        {
            var s = new BoardEditSession(Board()); string id = s.Draft.Shapes.First(p => p.Role == "via").Id!;
            s.Apply(0, new BoardEdit("move_via", Id: id, Position: new(11, 10)));
            Check(s.Check().CanCommit, Bridge.Encode(s.Check())); var result = s.Commit();
            Check(BoardEditing.Vias(result).Single().Position == new Point2(11, 10));
            Check(result.Shapes.Where(p => p.Role == "wire").All(p => p.Points.Contains(new(11, 10))));
            s.Apply(1, new BoardEdit("move_via", Id: id, Position: new(11.03, 10))); Check(s.Check().Issues.Any(i => i.Code == "via_grid"));
            s.Apply(2, new BoardEdit("move_via", Id: id, Position: new(3, 10))); Check(s.Check().Issues.Any(i => i.Code == "clearance"));
        });
        test("Whole-board editing rejects narrower wires and detects broken multilayer connectivity", () =>
        {
            var s = new BoardEditSession(Board()); string id = s.Draft.Shapes.First(p => p.Role == "wire").Id!;
            s.Apply(0, new BoardEdit("set_width", Id: id, Width: .1)); Check(!s.Check().Valid); Reject(() => s.Commit(true));
            s.Apply(1, new BoardEdit("undo")); s.Apply(2, new BoardEdit("change_layer", Id: id, Layer: "Bottom"));
            Check(s.Check().Valid && s.Check().BrokenConnections.Contains("N")); Reject(() => s.Commit());
        });
        test("SES atomic overwrite never truncates an existing file after validation fails", () =>
        {
            string dir = Path.Combine(Path.GetTempPath(), "RoutePcbSes-" + Guid.NewGuid().ToString("N")); Directory.CreateDirectory(dir);
            string path = Path.Combine(dir, "board.ses");
            try { var b = Board(); SesWriter.Save(b, path); string old = File.ReadAllText(path); b.Warnings.Add("Неизвестный padstack missing"); Reject(() => SesWriter.Save(b, path)); Check(File.ReadAllText(path) == old); }
            finally { File.Delete(path); Directory.Delete(dir); }
        });
    }
}
