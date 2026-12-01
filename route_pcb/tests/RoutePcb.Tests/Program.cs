using System.Text.Json;
using RoutePcb.Core;

int passed = 0, failed = 0;
void Test(string name, Action test)
{
    try { test(); Console.WriteLine("PASS " + name); passed++; }
    catch (Exception e) { Console.Error.WriteLine("FAIL " + name + ": " + e); failed++; }
}
void Equal<T>(T expected, T actual) { if (!EqualityComparer<T>.Default.Equals(expected, actual)) throw new Exception($"Expected {expected}, got {actual}"); }
void Near(double expected, double actual) { if (Math.Abs(expected - actual) > 1e-6) throw new Exception($"Expected {expected}, got {actual}"); }
void Reject(Action action) { try { action(); } catch (FormatException) { return; } throw new Exception("Expected FormatException"); }
string rootPath = args.FirstOrDefault() ?? Directory.GetCurrentDirectory();
Test("Sequential policy DO round-trip, defaults, validation and preservation", () =>
{
    const string text = "# keep this comment\r\nunit mm\r\nroute 20\r\n";
    var edit = new DoEditor(text); Equal(text, edit.Build()); Equal(3, DoReader.Read(text).Routing.AttemptsPerNet);
    edit.RoutingAttempts.Text = "2"; edit.OnRoutingFailure.Text = "stop";
    string changed = edit.Build(); var policy = DoReader.Read(changed);
    Equal(2, policy.Routing.AttemptsPerNet); Equal("stop", policy.Routing.OnFailure); Equal(0, policy.Warnings.Count);
    Equal(text, string.Join("\r\n", changed.Split("\r\n").Where(l => !l.StartsWith("# route_pcb "))));
    Equal(changed, new DoEditor(changed).Build());
    edit.RoutingAttempts.Text = "0"; Reject(() => edit.Build());
    edit.RoutingAttempts.Text = "2"; edit.OnRoutingFailure.Text = "ignore"; Reject(() => edit.Build());
    Equal(1, DoReader.Read("# route_pcb attempts 0\n").Warnings.Count);
    Equal(1, DoReader.Read("# route_pcb on_failure ignore\n").Warnings.Count);
});
string samplePath = Path.Combine(rootPath, "tests", "fixtures", "demo-router.dsn");
string sampleRules = Path.ChangeExtension(samplePath, ".do");
var example = DsnReader.Load(samplePath, sampleRules);

Test("Sample board counts and dimensions", () =>
{
    Equal(4, example.Components.Count); Equal(3, example.Nets.Count); Equal(4, example.Layers.Count);
    Equal(6, example.Components.Sum(c => c.Pads.Length)); Equal(6, example.Nets.Sum(n => n.Pins.Length));
    Near(101.6, example.Bounds.Width); Near(81.28, example.Bounds.Height);
    Near(.2032, example.Width!.Value); Near(.2032, example.Clearance!.Value);
    Equal(0, example.WireCount); Equal(0, example.ViaCount);
    Equal(1, example.Shapes.Count(s => s.Role == "plane")); Equal(1, example.Shapes.Count(s => s.Role == "keepout"));
});
Test("Sample placement rotation is applied to local pin coordinates", () =>
{
    var c = example.Components.Single(c => c.Reference == "IC1");
    Near(2100 * .0254, c.Position.X); Near(1100 * .0254, c.Position.Y);
    var pad = c.Pads.Single(p => p.Id == "1");
    Near(c.Position.X, pad.Position.X); Near(1000 * .0254, pad.Position.Y);
    Equal("SIG", pad.Net);
});
Test("DO comma decimals, classes and exclusion", () =>
{
    Equal(2, example.Commands.Classes.Count); Equal(2, example.Commands.Classes[0].Nets.Length);
    Equal(1, example.Commands.Classes[1].Nets.Length); Near(11.9948 * .0254, example.Commands.Classes[1].Width!.Value);
    Equal("VIA", example.Commands.Classes[0].Vias.Single());
    Equal("VCC", example.Commands.ExcludedNets.Single()); Near(.0039 * .0254, example.Commands.Grids["wire"]);
    Equal(3, example.Warnings.Count); // Decimal locale plus two grid mismatches, no dangling references.
});
Test("Parser quotes, escapes and string_quote declaration", () =>
{
    var n = SExpression.Parse("(PCB 'name with spaces' (parser (string_quote ')) (value 'a\\'b') (empty ''))");
    Equal("name with spaces", n.Value(0)); Equal("'", n.Node("parser")!.Node("string_quote")!.Value(0));
    Equal("a'b", n.Node("value")!.Value(0)); Equal("", n.Node("empty")!.Value(0));
    Equal("hello world", SExpression.Parse("(x \"hello world\")").Value(0));
});
Test("Malformed/truncated/deep input is rejected", () =>
{
    Reject(() => SExpression.Parse("(pcb")); Reject(() => SExpression.Parse("(pcb))"));
    Reject(() => SExpression.Parse("(pcb 'bad)")); Reject(() => SExpression.Parse(new string('(', 300)));
    Reject(() => DsnReader.Read("(pcb x)")); Reject(() => Numbers.Read("NaN")); Reject(() => Numbers.UnitScale("metres"));
});
string fixture = """
    (pcb "demo board"
      (resolution mm 1000)
      (structure (layer F (type signal)) (layer B (type signal))
        (boundary (rect pcb 0 0 100 80)) (rule (width 0.2) (clearance 0.15))
        (plane GND (polygon F 0 0 0 100 0 100 80 0 80) (window (rect F 40 30 60 50))))
      (library
        (image part (outline (rect F -3 -2 3 2)) (pin smd (rotate 90) "A-1" 2 0))
        (padstack smd (shape (rect F -1 -0.5 1 0.5)))
        (padstack via (shape (circle F 0.8)) (shape (circle B 0.8))))
      (placement (component part (place U1 10 20 front 90) (place U2 30 40 back 90)))
      (network (net GND (pins U1-A-1 U2-A-1)))
      (wiring (wire (path F 0.2 10 20 20 20) (net GND)) (via via 20 20 (net GND))))
    """;
Test("Millimetres, outlines, per-pin rotation, bottom placement and layer mapping", () =>
{
    var b = DsnReader.Read(fixture);
    Near(100, b.Bounds.Width); Equal(0, b.Warnings.Count);
    Near(10, b.Components[0].Pads[0].Position.X); Near(22, b.Components[0].Pads[0].Position.Y);
    Near(30, b.Components[1].Pads[0].Position.X); Near(38, b.Components[1].Pads[0].Position.Y);
    var p = b.Shapes.Single(s => s.Role == "pad" && s.Component == "U2"); Equal("B", p.Layer);
    Near(2, p.Bounds.Width); Near(1, p.Bounds.Height);
    Equal("GND", b.Components[0].Pads[0].Net);
});
Test("Planes with windows and existing wires/vias", () =>
{
    var b = DsnReader.Read(fixture); Equal(1, b.WireCount); Equal(1, b.ViaCount);
    Equal(2, b.Shapes.Count(s => s.Role == "via")); Equal(1, b.Shapes.Single(s => s.Role == "plane").Windows.Length);
    Near(.2, b.Shapes.Single(s => s.Role == "wire").Width);
});
Test("Inch and micrometre inputs normalize to mm", () =>
{
    var b = DsnReader.Read(fixture.Replace("resolution mm", "resolution inch")); Near(2540, b.Bounds.Width);
    b = DsnReader.Read(fixture.Replace("resolution mm", "resolution um")); Near(.1, b.Bounds.Width);
});
Test("Unknown shapes produce explicit warnings, duplicates are rejected", () =>
{
    var b = DsnReader.Read(fixture.Replace("(outline (rect F -3 -2 3 2))", "(outline (qarc F 1 0 0 1 1 2 2))"));
    Equal(2, b.Warnings.Count);
    Reject(() => DsnReader.Read(fixture.Replace("place U2", "place U1")));
});
Test("Unsupported DO commands are preserved and never executed", () =>
{
    var d = DoReader.Read("# comment\nselect all nets\nunselect net 5V\nselect all nets\nroute 20\ncustom-command value\n");
    Equal(0, d.ExcludedNets.Count); Equal(5, d.Lines.Count); Equal("custom-command value", d.Lines[^1]);
});
Test("DO editor round-trip preserves the source exactly", () =>
{
    var edit = new DoEditor(example.Commands.SourceText, example.Unit);
    Equal(example.Commands.SourceText, edit.Build()); Equal(2, edit.Classes.Count); Equal(7, edit.Steps.Count);
    Near(.2032, Numbers.Read(edit.Classes[0].Width.Text)); Near(.0039 * .0254, Numbers.Read(edit.WireGrid.Text));
    Equal("25 16", edit.Steps[3].Arguments.Text);
});
Test("DO editor changes only requested values with correct units", () =>
{
    var edit = new DoEditor(example.Commands.SourceText, example.Unit);
    edit.Classes[0].Width.Text = "0,254"; edit.Classes[1].Clearance.Text = "0.1524";
    edit.ViaGrid.Text = "0.0254"; edit.Steps[3].Arguments.Text = "30 18";
    string saved = edit.Build();
    string expected = example.Commands.SourceText.Replace("rule class Signal (width 8)", "rule class Signal (width 10)")
        .Replace("rule class Power (clearance 8)", "rule class Power (clearance 6)")
        .Replace("grid via 0,0039", "grid via 1").Replace("route 25 16", "route 30 18");
    Equal(expected, saved);
    var reread = DoReader.Read(saved, example.Unit); Near(.254, reread.Classes[0].Width!.Value); Near(.1524, reread.Classes[1].Clearance!.Value);
    Equal("VCC", reread.ExcludedNets.Single());
});
Test("DO editor retains comments, quoted classes, unknown rules and strategy order", () =>
{
    string text = "unit mm\ndefine (class \"Class A\" N1)\nrule class \"Class A\" (width 0.2) (clearance 0.3) # keep me\ncustom x\nroute 20 10 # pass\n";
    var edit = new DoEditor(text); edit.Classes[0].Clearance.Text = "0.4"; edit.Steps[0].Arguments.Text = "25 11";
    Equal(text.Replace("clearance 0.3", "clearance 0.4").Replace("20 10", "25 11"), edit.Build());
});
Test("DO editor inserts missing rules before routing and honours local units", () =>
{
    string text = "define (class C N1)\nunit mm\nrule class C (width .2)\nroute 20\n";
    var edit = new DoEditor(text, "mil"); edit.Classes[0].Clearance.Text = ".3"; edit.WireGrid.Text = ".05";
    var settings = DoReader.Read(edit.Build(), "mil"); Near(.3, settings.Classes[0].Clearance!.Value); Near(.05, settings.Grids["wire"]);
    Equal(true, edit.Build().IndexOf("clearance", StringComparison.Ordinal) < edit.Build().IndexOf("route 20", StringComparison.Ordinal));
    edit = new DoEditor("define (class C N1)\nrule class C (width 8)\nunit mm\nrule class C (clearance .2)\nroute 20\n", "mil");
    edit.Classes[0].Width.Text = ".254"; edit.Classes[0].Clearance.Text = ".4";
    Equal(true, edit.Build().Contains("width 10")); Equal(true, edit.Build().Contains("clearance 0.4"));
});
Test("DO editor validates numeric values without mutating source", () =>
{
    var edit = new DoEditor(example.Commands.SourceText, example.Unit); edit.Classes[0].Width.Text = "-0.1"; Reject(() => edit.Build());
    edit.Classes[0].Width.Text = "NaN"; Reject(() => edit.Build());
    edit.Classes[0].Width.Text = ".2032"; edit.Steps[1].Arguments.Text = "two"; Reject(() => edit.Build());
    edit.Steps[1].Arguments.Text = "20\nroute 100"; Reject(() => edit.Build());
});
Test("Rules save keeps BOM/newlines and detects external changes", () =>
{
    string folder = Path.Combine(rootPath, "artifacts", "rules-test-" + Guid.NewGuid().ToString("N")); Directory.CreateDirectory(folder);
    string path = Path.Combine(folder, "rules.do");
    try
    {
        string before = "grid wire 1\r\n", after = "grid wire 2\r\n";
        File.WriteAllText(path, before, new System.Text.UTF8Encoding(true));
        RulesFile.Save(path, after, before); Equal(after, File.ReadAllText(path)); Equal((byte)0xEF, File.ReadAllBytes(path)[0]);
        bool rejected = false; try { RulesFile.Save(path, "other", before); } catch (IOException) { rejected = true; }
        Equal(true, rejected); Equal(after, File.ReadAllText(path));
        Equal(1, Directory.GetFiles(folder).Length);
    }
    finally { File.Delete(path); Directory.Delete(folder); }
});
Test("Create rules for a board without a DO file", () =>
{
    string text = DoEditor.Create(example); var rules = DoReader.Read(text, example.Unit);
    Equal(3, rules.Classes[0].Nets.Length); Near(.2032, rules.Classes[0].Width!.Value);
    Equal(text, new DoEditor(text, example.Unit).Build());
});
Test("MCP discovery schemas serialize without external SDK", () =>
{
    using var json = JsonDocument.Parse(Bridge.Encode(ToolCatalog.All));
    var names = json.RootElement.EnumerateArray().Select(tool => tool.GetProperty("name").GetString()).ToArray();
    Equal(names.Length, names.Distinct().Count());
    foreach (string name in new[] { "pcb_close", "pcb_export_png", "pcb_get_preview", "pcb_export_ses", "pcb_rules_edit", "pcb_manual_switch_layer" })
        Equal(true, ToolCatalog.Contains(name));
    foreach (var tool in json.RootElement.EnumerateArray()) Equal("object", tool.GetProperty("inputSchema").GetProperty("type").GetString());
});
RoutingTests.Run(Test);
ManualRoutingTests.Run(Test);
BoardEditingTests.Run(Test);
ContactTests.Run(Test, rootPath);
Test("Diagonal connection uses 45-degree turns and straight pad escapes", () =>
{
    var sample = DsnReader.Load(samplePath, sampleRules);
    sample.Commands.ExcludedNets.Add("GND");
    var result = new RoutingOrderCalculator().Calculate(sample, new()).Nets.Single(n => n.Net == "SIG");
    Equal("routed", result.Status); Equal(0, result.ViaCount);
    foreach (var path in result.Paths)
    {
        var points = path.Points;
        foreach (bool reverse in new[] { false, true })
        {
            var p = reverse ? points.Reverse().ToArray() : points;
            var pad = sample.Shapes.First(s => s.Role == "pad" && s.Net == "SIG" && s.Bounds.Center.Distance(p[0]) < 1e-6);
            double dx = p[1].X - p[0].X, dy = p[1].Y - p[0].Y;
            Equal(true, Math.Min(Math.Abs(dx), Math.Abs(dy)) < 1e-6);
            double half = Math.Abs(dx) > Math.Abs(dy) ? pad.Bounds.Width / 2 : pad.Bounds.Height / 2;
            Equal(true, p[0].Distance(p[1]) >= half + .3 - 1e-6);
        }
        for (int i = 2; i < points.Length - 1; i++) Equal(true, points[i - 1].Distance(points[i]) >= .25 - 1e-7);
        for (int i = 1; i < points.Length - 1; i++)
        {
            var a = points[i - 1]; var b = points[i]; var c = points[i + 1];
            double dot = (b.X - a.X) * (c.X - b.X) + (b.Y - a.Y) * (c.Y - b.Y);
            Equal(true, dot / (a.Distance(b) * b.Distance(c)) >= Math.Sqrt(.5) - 1e-7);
        }
    }
});
if (args.Contains("--route-sample"))
{
    var result = new RoutingOrderCalculator().Calculate(example, new(), new InlineProgress<RoutingOrderEvent>(e => { if (e.Result != null) Console.WriteLine($"{e.Completed}/{e.Total}: {e.Message} ({e.Result.ElapsedMs:F0}ms, {e.Result.ExpandedNodes} nodes)"); }));
    Directory.CreateDirectory(Path.Combine(rootPath, "artifacts", "qa"));
    File.WriteAllText(Path.Combine(rootPath, "artifacts", "qa", "routing-sample.json"), Bridge.Encode(result));
    Console.WriteLine("SAMPLE " + Bridge.Encode(new { result.ElapsedMs, result.SearchStepMm, statuses = result.Nets.GroupBy(r => r.Status).ToDictionary(g => g.Key, g => g.Count()) }));
}
Console.WriteLine($"{passed} passed, {failed} failed");
if (args.Contains("--sequential-sample"))
{
    var path = Path.Combine(rootPath, "artifacts", "qa", "routing-sample.json");
    var order = File.Exists(path) ? JsonSerializer.Deserialize<RoutingOrderResult>(File.ReadAllText(path), Bridge.Json)! : new RoutingOrderCalculator().Calculate(example, new());
    var copper = RoutingCopper.Copy(example); var rules = RoutingRules.Resolve(example);
    var result = new SequentialRouter().Route(example, order, new(.1, 100000, 2000), new(1), new InlineProgress<RoutingOrderEvent>(e =>
    {
        if (e.Result is not { } row) return;
        if (row.Committed)
        {
            foreach (var wire in row.Paths) for (int i = 1; i < wire.Points.Length; i++)
                foreach (var s in copper.Shapes.Where(s => s.Net != row.Net && (s.Layer == wire.Layer || s.Layer is "signal" or "pcb") &&
                    (s.Role is "pad" or "via" or "wire" or "plane" || s.Role == "keepout" && s.KeepoutKind != "via_keepout")))
                {
                    double gap = s.Net != null && rules.TryGetValue(s.Net, out var other) ? Math.Max(row.Clearance, other.Clearance) : row.Clearance;
                    if (RoutingGeometry.CopperDistance(wire.Points[i - 1], wire.Points[i], s) < wire.Width / 2 + gap - 1e-7) throw new Exception("Sequential clearance violation: " + row.Net + " / " + s.Net);
                }
            RoutingCopper.Commit(copper, row);
        }
        Console.WriteLine($"{e.Completed}/{e.Total} {e.Message}");
    }));
    Directory.CreateDirectory(Path.GetDirectoryName(path)!);
    File.WriteAllText(Path.Combine(Path.GetDirectoryName(path)!, "sequential-sample.json"), Bridge.Encode(result));
    Console.WriteLine("SEQUENTIAL SAMPLE " + Bridge.Encode(new { result.ElapsedMs, copper.WireCount, copper.ViaCount, statuses = result.Nets.GroupBy(r => r.Status).ToDictionary(g => g.Key, g => g.Count()) }));
}
return failed == 0 ? 0 : 1;
