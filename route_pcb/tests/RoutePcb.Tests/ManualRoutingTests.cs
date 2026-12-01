using RoutePcb.Core;

internal static class ManualRoutingTests
{
    private static void Check(bool ok, string message = "Assertion failed") { if (!ok) throw new Exception(message); }
    private static void Reject(Action action) { try { action(); } catch (Exception e) when (e is ArgumentException or InvalidOperationException) { return; } throw new Exception("Expected rejection"); }
    private static Board Fixture(bool bottom = false)
    {
        var b = new Board { Name = "manual", Unit = "mm", Resolution = 1000, Source = SExpression.Parse("(pcb manual)"), SourceText = "(pcb manual)", Width = .2, Clearance = .2 };
        b.Layers.Add(new("Top", "signal", "#FF0000", [])); b.Layers.Add(new("Bottom", "signal", "#0000FF", []));
        b.Boundaries.Add(new("polygon", "pcb", [new(0, 0), new(20, 0), new(20, 20), new(0, 20)]) { Role = "boundary" });
        for (int i = 0; i < 2; i++)
        {
            Point2 p = new(i == 0 ? 2 : 18, 10); string reference = "U" + i;
            b.Components.Add(new(reference, "smd", p, "front", 0, [new("1", "P", p, "N")], new(p.X - 1, p.Y - .3, 2, .6)));
            b.Shapes.Add(new("polygon", bottom && i == 1 ? "Bottom" : "Top", [new(p.X - 1, p.Y - .3), new(p.X + 1, p.Y - .3), new(p.X + 1, p.Y + .3), new(p.X - 1, p.Y + .3)]) { Component = reference, Pin = "1", Net = "N" });
        }
        b.Nets.Add(new("N", ["U0-1", "U1-1"], null, null));
        b.ViaStyles.Add(new("V", b.Layers.Select(l => new Shape("circle", l.Name, [default], Diameter: .6) { Role = "via" }).ToArray()));
        return b;
    }
    private static ManualEdit Path(string id, Point2[] points, string layer = "Top") => new("set_path", Path: id, Layer: layer, Nodes: points.Select(p => new ManualNode(p)).ToArray());
    private static ManualRouteSession Session(Board? b = null) => new(b ?? Fixture(), "N", new(.2, 100000, 5000));
    public static void Run(Action<string, Action> test)
    {
        test("Manual help is on by default and DO can disable it without changing other policy", () =>
        {
            var e = new DoEditor("unit mm\n# route_pcb attempts 2\n# route_pcb on_failure stop\n");
            Check(e.ManualHelp.Text == "on"); e.ManualHelp.Text = "off";
            var settings = DoReader.Read(e.Build()); Check(!settings.Routing.ManualHelp && settings.Routing.AttemptsPerNet == 2 && settings.Routing.OnFailure == "stop");
            Check(new DoEditor(e.Build()).Build() == e.Build());
        });
        test("Exhausted search stops before next net and exposes help net", () =>
        {
            var b = Fixture(); b.Shapes.Add(new("polygon", "Top", [new(8, 0), new(12, 0), new(12, 20), new(8, 20)]) { Role = "keepout" });
            var options = new RoutingOrderOptions(.5, 100, 100, AllowVias: false, RefinementPasses: 0);
            var order = new RoutingOrderCalculator().Calculate(b, options);
            var r = new SequentialRouter().Route(b, order, options, new(2));
            Check(r.HelpNet == "N" && r.StoppedOnFailure && r.Nets[0].RoutingAttempts == 2 && !r.Nets[0].Committed);
        });
        test("Unrelated board edits preserve completed nets with previously saved partial copper", () =>
        {
            var s = Session();
            s.Apply(0, Path("partial", [new(2, 10), new(6, 10)]));
            var baseline = s.ProgressBoard();
            var next = Session(baseline);
            var finished = new ManualRouteSession(baseline, "N", next.Options, next.AutoComplete(default));
            var row = finished.Result(new("N", 2, "pending", null, null, "", [], .2, .2, 0, 0));
            var board = RoutingCopper.Copy(baseline); RoutingCopper.Commit(board, row);
            Check(BoardEditing.Connected(board, "N"));
            var rebased = RoutingWorkspace.RebaseAfterEdit(board, baseline, [row], new HashSet<string> { "Other" });
            Check(rebased.WireCount == baseline.WireCount);
            var restored = BoardEditing.Restore(Fixture(), BoardEditing.Snapshot(rebased));
            RoutingCopper.Commit(restored, row);
            Check(restored.WireCount == board.WireCount && BoardEditing.Connected(restored, "N"));
            Check(new ManualRouteSession(rebased, "N", next.Options, row.ManualDraft).Check().CanCommit);
            var completeRow = row with { Paths = BoardEditing.Wires(board, "N"), Vias = BoardEditing.Vias(board, "N") };
            var editedBase = RoutingWorkspace.RebaseAfterEdit(board, baseline, [completeRow], new HashSet<string> { "N" });
            Check(editedBase.WireCount == 0);
            RoutingCopper.Commit(editedBase, completeRow);
            Check(editedBase.WireCount == board.WireCount && BoardEditing.Connected(editedBase, "N"));
        });
        test("Manual complete net is detached until commit and retains pad exits", () =>
        {
            var b = Fixture(); var s = Session(b); s.Apply(0, Path("p", [new(2, 10), new(18, 10)])); var c = s.Check();
            Check(c.CanCommit, Bridge.Encode(c.Issues)); Check(b.WireCount == 0 && b.Shapes.Count == 2);
            var r = s.Result(new("N", 2, "limit", null, null, "", [], .2, .2, 0, 0));
            RoutingCopper.Commit(b, r); Check(b.WireCount == 1 && r.ManualDraft != null);
        });
        test("Disconnected endpoints and floating vias cannot be committed", () =>
        {
            var s = Session(); s.Apply(0, Path("p", [new(2, 10), new(12, 10)]));
            Check(s.Check().Valid && !s.Check().Connected);
            s.Apply(1, Path("p", [new(2, 10), new(18, 10)]), new ManualEdit("insert_via", Position: new(5, 15), Padstack: "V"));
            Check(s.Check().Valid && !s.Check().CanCommit); Reject(() => s.Result(new("N", 2, "limit", null, null, "", [], .2, .2, 0, 0)));
        });
        test("Pad sideways escape and first turn before the required offset are rejected", () =>
        {
            var s = Session(); s.Apply(0, Path("p", [new(2, 10), new(2, 12), new(16, 12), new(18, 10)])); Check(!s.Check().Valid);
            s.Apply(1, Path("p", [new(2, 10), new(3.1, 10), new(5.1, 12), new(14, 12), new(16, 10), new(18, 10)])); Check(!s.Check().Valid);
        });
        test("Two-terminal transverse lands retain long-axis exits and permit the actual lead axis", () =>
        {
            foreach (bool rotate in new[] { false, true })
            {
                Point2 Map(Point2 p) => rotate ? new(20 - p.Y, p.X) : p;
                var b = Fixture();
                b.Components.RemoveAt(1); b.Shapes.RemoveAt(1);
                b.Components[0] = b.Components[0] with { Position = Map(new(2, 10)), Pads = [new("1", "P", Map(new(2, 10)), "N")] };
                b.Shapes[0] = b.Shapes[0] with { Points = b.Shapes[0].Points.Select(Map).ToArray() };
                b.Components.Add(new("R1", "resistor", Map(new(6.5, 10)), "front", rotate ? 90 : 0,
                    [new("1", "S", Map(new(5, 10)), "N"), new("2", "S", Map(new(8, 10)), "M")], new(4, 9, 5, 2)));
                for (int i = 0; i < 2; i++)
                {
                    double x = i == 0 ? 5 : 8;
                    b.Shapes.Add(new("polygon", "Top", new Point2[] { new(x - .3, 9.2), new(x + .3, 9.2), new(x + .3, 10.8), new(x - .3, 10.8) }.Select(Map).ToArray())
                        { Component = "R1", Pin = (i + 1).ToString(), Net = i == 0 ? "N" : "M" });
                }
                b.Nets[0] = new("N", ["U0-1", "R1-1"], null, null);
                b.Nets.Add(new("M", ["R1-2"], null, null));
                var s = Session(b);
                var exits = s.PadExits().Where(p => p.Pin == "R1-1").ToArray();
                Check(exits.Any(p => Math.Abs(p.Center.X - p.End.X) < 1e-7));
                Check(exits.Any(p => Math.Abs(p.Center.Y - p.End.Y) < 1e-7));
                s.Apply(0, Path("direct", [Map(new(2, 10)), Map(new(5, 10))]));
                Check(s.Check().CanCommit, Bridge.Encode(s.Check().Issues));
                var auto = new ManualRouteSession(b, "N", s.Options with { AllowVias = false });
                Check(new ManualRouteSession(b, "N", auto.Options, auto.AutoComplete(default)).Check().CanCommit);
            }
        });
        test("Manual same-XY layer change needs an allowed, legal via", () =>
        {
            var s = Session(Fixture(true)); s.Apply(0, Path("a", [new(2, 10), new(5, 10)]), Path("b", [new(5, 10), new(18, 10)], "Bottom"));
            Check(s.Check().Valid && !s.Check().Connected);
            s.Apply(1, new ManualEdit("insert_via", Via: "v", Position: new(5, 10), Padstack: "V")); Check(s.Check().CanCommit, Bridge.Encode(s.Check().Issues));
            s.Apply(2, new ManualEdit("move_via", Via: "v", Position: new(6, 10)));
            Check(s.Draft.Paths[0].Nodes[^1].Position == new Point2(6, 10) && s.Draft.Paths[1].Nodes[0].Position == new Point2(6, 10)); Check(s.Check().CanCommit);
            Reject(() => s.Apply(3, new ManualEdit("insert_via", Position: new(7, 10), Padstack: "unknown")));
        });
        test("Manual geometry checks foreign copper, boundary, via grids and inner layers", () =>
        {
            var b = Fixture(); b.Shapes.Add(new("path", "Top", [new(10, 1), new(10, 19)], .4) { Role = "wire", Net = "Other" });
            var s = Session(b); s.Apply(0, Path("p", [new(2, 10), new(18, 10)])); Check(!s.Check().Valid);
            s.Apply(1, Path("p", [new(2, 10), new(-2, 10)])); Check(!s.Check().Valid);
            b = Fixture(true); b.Commands.Grids["via"] = .5; s = Session(b);
            s.Apply(0, new ManualEdit("insert_via", Position: new(5.1, 10), Padstack: "V")); Check(!s.Check().Valid);
            b.Layers.Add(new("Inner", "power", "#00FF00", [])); b.ViaStyles.Clear(); b.ViaStyles.Add(new("V", b.Layers.Select(l => new Shape("circle", l.Name, [default], Diameter: .6) { Role = "via" }).ToArray()));
            b.Shapes.Add(new("circle", "Inner", [new(5, 10)], Diameter: 1) { Net = "Other" }); s = Session(b);
            s.Apply(0, new ManualEdit("insert_via", Position: new(5, 10), Padstack: "V")); Check(!s.Check().Valid);
        });
        test("Circular corner has bounded chord error and supports undo/redo", () =>
        {
            var s = Session(); s.Apply(0, Path("p", [new(2, 10), new(5, 10), new(7, 12), new(13, 12), new(15, 10), new(18, 10)]));
            s.Apply(1, new ManualEdit("set_corner", Path: "p", Node: 1, RadiusMm: .5));
            var c = s.Check(); Check(c.CanCommit, Bridge.Encode(c.Issues)); Check(c.Wires[0].Points.Length > 7);
            s.Apply(2, new ManualEdit("undo")); Check(s.Draft.Paths[0].Nodes[1].RadiusMm == 0);
            s.Apply(3, new ManualEdit("redo")); Check(s.Draft.Paths[0].Nodes[1].RadiusMm == .5);
            s.Apply(4, new ManualEdit("set_corner", Path: "p", Node: 1, RadiusMm: 50)); Check(!s.Check().CanCommit);
        });
        test("Manual edit batches are atomic and reject stale revisions and narrower widths", () =>
        {
            var s = Session(); s.Apply(0, Path("p", [new(2, 10), new(18, 10)])); string before = Bridge.Encode(s.Draft);
            Reject(() => s.Apply(0, new ManualEdit("clear")));
            Reject(() => s.Apply(1, new ManualEdit("move_net", Dx: 1), new ManualEdit("set_width", Width: .1)));
            Check(Bridge.Encode(s.Draft) == before && s.Revision == 1);
            Reject(() => s.Apply(1, new ManualEdit("move_node", Path: "p", Node: 0, Position: new(double.NaN, 1))));
            Check(Bridge.Encode(s.Draft) == before);
        });
        test("Insert/delete node, move path/net, width, layer and undo preserve editable structure", () =>
        {
            var s = Session(); s.Apply(0, Path("p", [new(2, 10), new(18, 10)]));
            s.Apply(1, new ManualEdit("insert_node", Path: "p", Node: 1, Position: new(10, 10)), new ManualEdit("set_width", Width: .3)); Check(s.Check().CanCommit);
            s.Apply(2, new ManualEdit("move_path", Path: "p", Dx: 0, Dy: 2)); Check(!s.Check().Connected);
            s.Apply(3, new ManualEdit("move_net", Dy: -2), new ManualEdit("delete_node", Path: "p", Node: 1)); Check(s.Check().CanCommit);
            s.Apply(4, new ManualEdit("change_layer", Path: "p", Layer: "Bottom")); Check(!s.Check().Connected);
            s.Apply(5, new ManualEdit("undo")); Check(s.Check().CanCommit);
        });
        test("Interactive append produces straight pad exits and clean 45-degree links", () =>
        {
            var s = Session(); var p = new ManualPath("p", "Top", .2, [new(new(2, 10))]);
            var nodes = s.Append(p, new(10, 14)); Check(nodes[1].Position.Y == 10 && nodes[1].Position.X >= 3.3 - 1e-7);
            nodes = s.Append(p with { Nodes = nodes }, new(18, 10)); s.Apply(0, new ManualEdit("set_path", Path: "p", Nodes: nodes));
            Check(s.Check().CanCommit, Bridge.Encode(s.Check().Issues));
        });
        test("Autocomplete uses a partial draft and leaves it untouched until accepted", () =>
        {
            var s = Session(); s.Apply(0, Path("p", [new(2, 10), new(6, 10)]));
            string before = Bridge.Encode(s.Draft); var completed = s.AutoComplete(default); Check(Bridge.Encode(s.Draft) == before);
            var check = new ManualRouteSession(s.Board, "N", s.Options, completed).Check(); Check(check.CanCommit, Bridge.Encode(check.Issues));
        });
        test("Autocomplete cancellation retains draft and source copper", () =>
        {
            var s = Session(); var cts = new CancellationTokenSource(); cts.Cancel();
            try { s.AutoComplete(cts.Token); } catch (OperationCanceledException) { Check(s.Draft.Paths.Length == 0 && s.Board.WireCount == 0); return; }
            throw new Exception("Cancelled search did not stop");
        });
        test("Autocomplete restricts new paths to requested layers and preserves the draft on failure", () =>
        {
            var s = Session();
            s.Apply(0, Path("a", [new(2, 10), new(5, 10)]), Path("b", [new(15, 10), new(18, 10)]),
                new ManualEdit("insert_via", Via: "va", Position: new(5, 10), Padstack: "V"),
                new ManualEdit("insert_via", Via: "vb", Position: new(15, 10), Padstack: "V"));
            string before = Bridge.Encode(s.Draft);
            var result = s.AutoComplete(default, ["Bottom"]);
            Check(result.Paths.Skip(s.Draft.Paths.Length).All(p => p.Layer == "Bottom"));
            Check(new ManualRouteSession(s.Board, "N", s.Options, result).Check().CanCommit);
            Check(Bridge.Encode(s.Draft) == before);
            try { s.AutoComplete(default, ["Unknown"]); throw new Exception("Unknown layer accepted"); }
            catch (ArgumentException) { Check(Bridge.Encode(s.Draft) == before); }
            var noAnchors = Session();
            try { noAnchors.AutoComplete(default, ["Bottom"]); throw new Exception("Missing anchors accepted"); }
            catch (InvalidOperationException) { Check(noAnchors.Draft.Paths.Length == 0); }
        });
        test("MCP route-to operation matches native pad escape, snapping and construction", () =>
        {
            var s = Session(); Check(s.Snap(new(2.1, 10.05), "Top", .2) == new Point2(2, 10));
            Check(s.PadExits().All(p => Math.Abs(p.Center.Y - p.End.Y) < 1e-7 && p.Center.Distance(p.End) >= 1.3 - 1e-7));
            s.Apply(0, new ManualEdit("route_to", Path: "p", Position: new(2, 10)), new ManualEdit("route_to", Path: "p", Position: new(10, 14)), new ManualEdit("route_to", Path: "p", Position: new(18, 10)));
            Check(s.Check().CanCommit, Bridge.Encode(s.Check().Issues));
        });
        test("Incremental autocomplete retains checked partial connections until the net is complete", () =>
        {
            var b = Fixture(); b.Nets[0] = new("N", ["U0-1", "U1-1", "U2-1"], null, null);
            b.Components.Add(new("U2", "round", new(10, 15), "front", 0, [new("1", "R", new(10, 15), "N")], new(9.8, 14.8, .4, .4)));
            b.Shapes.Add(new("circle", "Top", [new(10, 15)], Diameter: .4) { Net = "N", Component = "U2", Pin = "1" });
            var s = Session(b);
            var first = s.AutoComplete(default, maxConnections: 1);
            var next = new ManualRouteSession(b, "N", s.Options, first);
            Check(next.Check().Valid && !next.Check().Connected && next.Check().PinGroups.Length == 2);
            Check(s.Draft.Paths.Length == 0);
            var second = next.AutoComplete(default, maxConnections: 1);
            Check(new ManualRouteSession(b, "N", s.Options, second).Check().CanCommit);
            Check(second.Paths.Length > first.Paths.Length);
        });
        test("Incremental routing connects accessible groups while retaining a trapped first pin", () =>
        {
            var b = Fixture(); b.Nets[0] = new("N", ["U2-1", "U0-1", "U1-1"], null, null);
            b.Components.Add(new("U2", "round", new(10, 15), "front", 0, [new("1", "R", new(10, 15), "N")], new(9.8, 14.8, .4, .4)));
            b.Shapes.Add(new("circle", "Top", [new(10, 15)], Diameter: .4) { Net = "N", Component = "U2", Pin = "1" });
            b.Shapes.Add(new("circle", "Top", [new(10, 15)], Diameter: 2) { Role = "keepout" });
            var s = Session(b);
            Reject(() => s.AutoComplete(default));
            Reject(() => s.AutoComplete(default, startPin: "U2-1"));
            var first = s.AutoComplete(default, maxConnections: 1);
            var next = new ManualRouteSession(b, "N", s.Options, first);
            var check = next.Check();
            Check(check.Valid && !check.CanCommit && check.PinGroups.Length == 2);
            Check(check.PinGroups.Any(g => g.SequenceEqual(new[] { "U2-1" })));
            string before = Bridge.Encode(next.Draft);
            Reject(() => next.AutoComplete(default, maxConnections: 1));
            Check(Bridge.Encode(next.Draft) == before && s.Draft.Paths.Length == 0);
        });
        test("Focused incremental routing joins the selected group rather than an unrelated nearest pair", () =>
        {
            var b = Fixture(); b.Nets[0] = new("N", ["U0-1", "U1-1", "U2-1"], null, null);
            b.Components.Add(new("U2", "round", new(2, 17), "front", 0, [new("1", "R", new(2, 17), "N")], new(1.8, 16.8, .4, .4)));
            b.Shapes.Add(new("circle", "Top", [new(2, 17)], Diameter: .4) { Net = "N", Component = "U2", Pin = "1" });
            var s = Session(b);
            var nearest = new ManualRouteSession(b, "N", s.Options, s.AutoComplete(default, maxConnections: 1)).Check();
            Check(nearest.PinGroups.Any(g => g.SequenceEqual(new[] { "U1-1" })));
            var result = s.AutoComplete(default, startPin: "U1-1");
            var check = new ManualRouteSession(b, "N", s.Options, result).Check();
            Check(check.Valid && check.PinGroups.Length == 2 && check.PinGroups.Any(g => g.Length > 1 && g.Contains("U1-1")));
            Reject(() => s.AutoComplete(default, startPin: "Unknown-1"));
            Check(s.Draft.Paths.Length == 0 && b.WireCount == 0);
        });
        test("Incremental routing can start away from an isolated but escapable first group", () =>
        {
            var b = Fixture(); b.Nets[0] = new("N", ["U0-1", "U1-1", "U2-1"], null, null);
            b.Components.Add(new("U2", "round", new(18, 15), "front", 0, [new("1", "R", new(18, 15), "N")], new(17.8, 14.8, .4, .4)));
            b.Shapes.Add(new("circle", "Top", [new(18, 15)], Diameter: .4) { Net = "N", Component = "U2", Pin = "1" });
            b.Shapes.Add(new("polygon", "Top", [new(8, 0), new(12, 0), new(12, 20), new(8, 20)]) { Role = "keepout" });
            var s = new ManualRouteSession(b, "N", new(.5, 10000, 1000, AllowVias: false));
            Check(s.PadExits().Any(p => p.Pin == "U0-1"));
            var result = s.AutoComplete(default, maxConnections: 1);
            var check = new ManualRouteSession(b, "N", s.Options, result).Check();
            Check(check.Valid && !check.CanCommit && check.PinGroups.Length == 2);
            Check(check.PinGroups.Any(g => g.Contains("U1-1") && g.Contains("U2-1")));
            Check(s.Draft.Paths.Length == 0);
        });
        test("Saving checked partial copper preserves incompleteness, source isolation and later clearance checks", () =>
        {
            var s = Session(); Reject(() => s.ProgressBoard());
            s.Apply(0, Path("partial", [new(2, 10), new(12, 10)]));
            var saved = s.ProgressBoard();
            Check(saved.WireCount == 1 && s.Board.WireCount == 0 && !BoardEditing.Connected(saved, "N"));
            var resume = Session(saved); Check(resume.Draft.Paths.Length == 0 && resume.Check().PinGroups.Length == 2);
            var completed = resume.AutoComplete(default);
            var finished = new ManualRouteSession(saved, "N", resume.Options, completed);
            Check(finished.Check().CanCommit && saved.WireCount == 1);
            foreach (var (reference, point) in new[] { ("M0", new Point2(10, 3)), ("M1", new Point2(10, 17)) })
            {
                saved.Components.Add(new(reference, "round", point, "front", 0, [new("1", "P", point, "M")], new(point.X - .2, point.Y - .2, .4, .4)));
                saved.Shapes.Add(new("circle", "Top", [point], Diameter: .4) { Net = "M", Component = reference, Pin = "1" });
            }
            saved.Nets.Add(new("M", ["M0-1", "M1-1"], null, null));
            var other = new ManualRouteSession(saved, "M", s.Options);
            other.Apply(0, Path("cross", [new(10, 3), new(10, 17)]));
            Check(!other.Check().Valid); Reject(() => other.ProgressBoard()); Check(saved.WireCount == 1);
            s.Apply(1, Path("partial", [new(2, 10), new(2, 12)]));
            Reject(() => s.ProgressBoard()); Check(s.Board.WireCount == 0);
        });
        test("Geometric connectivity joins a third pad to the middle of an existing branch", () =>
        {
            var b = Fixture(); b.Nets[0] = new("N", ["U0-1", "U1-1", "U2-1"], null, null);
            b.Components.Add(new("U2", "round", new(10, 15), "front", 0, [new("1", "R", new(10, 15), "N")], new(9.8, 14.8, .4, .4)));
            b.Shapes.Add(new("circle", "Top", [new(10, 15)], Diameter: .4) { Net = "N", Component = "U2", Pin = "1" });
            var s = Session(b); s.Apply(0, Path("main", [new(2, 10), new(18, 10)]), Path("branch", [new(10, 15), new(10, 10)]));
            Check(s.Check().CanCommit, Bridge.Encode(s.Check().Issues));
        });
    }
}
