using RoutePcb.Core;

internal sealed class InlineProgress<T>(Action<T> action) : IProgress<T> { public void Report(T value) => action(value); }

internal static class RoutingTests
{
    private static void Check(bool ok, string message = "Assertion failed") { if (!ok) throw new Exception(message); }
    private static void Near(double expected, double? actual) => Check(actual.HasValue && Math.Abs(expected - actual.Value) < 1e-6, $"Expected {expected}, got {actual}");
    private static Shape Rect(double x, double y, double w, double h, string layer = "Top", string role = "keepout") => new("polygon", layer, [new(x, y), new(x + w, y), new(x + w, y + h), new(x, y + h)]) { Role = role };
    private static Board Board()
    {
        var b = new Board { Name = "routing-fixture", Unit = "mm", Resolution = 1000, Source = SExpression.Parse("(pcb test)"), SourceText = "(pcb test)", Width = .2, Clearance = .2 };
        b.Layers.Add(new("Top", "signal", "#ff0000", [])); b.Layers.Add(new("Bottom", "signal", "#0000ff", []));
        b.Boundaries.Add(Rect(0, 0, 12, 12, "pcb", "boundary")); return b;
    }
    private static void Net(Board b, string name, Point2[] positions, string[]? layers = null)
    {
        var pins = new List<string>();
        for (int i = 0; i < positions.Length; i++)
        {
            string reference = name + "P" + i; pins.Add(reference + "-1");
            b.Components.Add(new(reference, "pad", positions[i], "front", 0, [new("1", "pad", positions[i], name)], new(positions[i].X, positions[i].Y, 0, 0)));
            b.Shapes.Add(new("circle", layers?[i] ?? "Top", [positions[i]], Diameter: .3) { Component = reference, Pin = "1", Net = name });
        }
        b.Nets.Add(new(name, pins.ToArray(), null, null));
    }
    private static RoutingOrderResult Calculate(Board b, RoutingOrderOptions? options = null) => new RoutingOrderCalculator().Calculate(b, options ?? new(.25));
    private static void AddVia(Board b, string name = "V") => b.ViaStyles.Add(new(name, b.Layers.Select(l => new Shape("circle", l.Name, [new(0, 0)], Diameter: .5) { Role = "via" }).ToArray()));
    private static void Quality(NetRouteEstimate row, double minStraight = .25)
    {
        foreach (var wire in row.Paths)
        {
            var p = wire.Points;
            for (int i = 1; i < p.Length - 1; i++)
            {
                double ax = p[i].X - p[i - 1].X, ay = p[i].Y - p[i - 1].Y, bx = p[i + 1].X - p[i].X, by = p[i + 1].Y - p[i].Y;
                Check((ax * bx + ay * by) / (p[i].Distance(p[i - 1]) * p[i].Distance(p[i + 1])) >= Math.Sqrt(.5) - 1e-7, "Bend exceeds 45 degrees");
            }
            for (int i = 2; i < p.Length - 1; i++) Check(p[i - 1].Distance(p[i]) >= minStraight - 1e-7, "Short segment between bends");
        }
    }
    private static void ClearPaths(Board b, NetRouteEstimate row)
    {
        foreach (var wire in row.Paths) for (int i = 1; i < wire.Points.Length; i++)
        {
            var a = wire.Points[i - 1]; var c = wire.Points[i];
            foreach (var s in b.Shapes.Where(s => s.Layer == wire.Layer && s.Net != row.Net && s.KeepoutKind != "via_keepout"))
                Check(RoutingGeometry.CopperDistance(a, c, s) >= row.Width / 2 + row.Clearance - 1e-8, "Illegal obstacle crossing");
        }
    }
    public static void Run(Action<string, Action> test)
    {
        test("Via fanout reaches a legal pocket between coarse search-grid nodes", () =>
        {
            var b = Board(); Net(b, "N", [new(3.37, 3), new(9, 9)], ["Top", "Bottom"]); AddVia(b);
            b.Commands = DoReader.Read("grid via .01\ngrid wire .5\n");
            b.Shapes.Add(Rect(0, 0, 2.9, 12, "signal") with { KeepoutKind = "via_keepout" });
            b.Shapes.Add(Rect(3.84, 0, 8.16, 12, "signal") with { KeepoutKind = "via_keepout" });
            var options = new RoutingOrderOptions(.5, 100000, 10000, MinStraightMm: .05, RefinementPasses: 0);
            var row = Calculate(b, options).Nets.Single();
            Check(row.Status == "routed", row.Reason); Check(row.Vias.Length > 0);
            Check(row.Vias.All(v => v.Position.X > 3.34 && v.Position.X < 3.40));
            Quality(row, .05);
            var session = new ManualRouteSession(b, "N", options);
            session.Apply(0, row.Paths.Select((p, i) => new ManualEdit("set_path", Path: "p" + i, Layer: p.Layer,
                Width: p.Width, Nodes: p.Points.Select(at => new ManualNode(at)).ToArray()))
                .Concat(row.Vias.Select((v, i) => new ManualEdit("insert_via", Via: "v" + i, Position: v.Position, Padstack: v.Padstack))).ToArray());
            Check(session.Check().CanCommit, "Fanout must pass the independent manual validator");
        });
        test("Bent fanout reaches an off-grid via pocket beyond a rectangular pad exit", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 3), new(9, 9)], ["Top", "Bottom"]); AddVia(b);
            b.Commands = DoReader.Read("grid via .01\ngrid wire .5\n");
            b.Shapes[0] = b.Shapes[0] with { Kind = "polygon", Diameter = 0,
                Points = [new(1.5, 2.85), new(2.5, 2.85), new(2.5, 3.15), new(1.5, 3.15)] };
            b.Shapes.Add(Rect(0, 0, 3.34, 12, "signal") with { KeepoutKind = "via_keepout", CopperClearance = 0 });
            b.Shapes.Add(Rect(3.86, 0, 8.14, 12, "signal") with { KeepoutKind = "via_keepout", CopperClearance = 0 });
            b.Shapes.Add(Rect(0, 0, 12, 3.54, "signal") with { KeepoutKind = "via_keepout", CopperClearance = 0 });
            b.Shapes.Add(Rect(0, 4.06, 12, 7.94, "signal") with { KeepoutKind = "via_keepout", CopperClearance = 0 });
            var options = new RoutingOrderOptions(.5, 100000, 10000, MinStraightMm: .05, RefinementPasses: 0);
            var row = Calculate(b, options).Nets.Single();
            Check(row.Status == "routed", row.Reason);
            Check(row.Vias.Any(v => Math.Abs(v.Position.X - 3.6) < .011 && Math.Abs(v.Position.Y - 3.8) < .011));
            Quality(row, .05);
            var session = new ManualRouteSession(b, "N", options);
            session.Apply(0, row.Paths.Select((p, i) => new ManualEdit("set_path", Path: "p" + i, Layer: p.Layer,
                Width: p.Width, Nodes: p.Points.Select(at => new ManualNode(at)).ToArray()))
                .Concat(row.Vias.Select((v, i) => new ManualEdit("insert_via", Via: "v" + i, Position: v.Position, Padstack: v.Padstack))).ToArray());
            Check(session.Check().CanCommit, Bridge.Encode(session.Check().Issues));
        });
        test("Sideways fanout finds a via pocket outside the forward escape cone", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 3), new(9, 9)], ["Top", "Bottom"]); AddVia(b);
            b.Commands = DoReader.Read("grid via .01\ngrid wire .5\n");
            b.Shapes[0] = b.Shapes[0] with { Kind = "polygon", Diameter = 0,
                Points = [new(1.5, 2.85), new(2.5, 2.85), new(2.5, 3.15), new(1.5, 3.15)] };
            foreach (var obstacle in new[] { Rect(0, 0, 2.64, 12, "signal"), Rect(3.16, 0, 8.84, 12, "signal"),
                Rect(0, 0, 12, 3.84, "signal"), Rect(0, 4.36, 12, 7.64, "signal") })
                b.Shapes.Add(obstacle with { KeepoutKind = "via_keepout", CopperClearance = 0 });
            var options = new RoutingOrderOptions(.5, 100000, 10000, MinStraightMm: .05, RefinementPasses: 0);
            var row = Calculate(b, options).Nets.Single();
            Check(row.Status == "routed", row.Reason);
            Check(row.Vias.Any(v => Math.Abs(v.Position.X - 2.9) < .011 && Math.Abs(v.Position.Y - 4.1) < .011));
            Quality(row, .05);
            var session = new ManualRouteSession(b, "N", options);
            session.Apply(0, row.Paths.Select((p, i) => new ManualEdit("set_path", Path: "p" + i, Layer: p.Layer,
                Width: p.Width, Nodes: p.Points.Select(at => new ManualNode(at)).ToArray()))
                .Concat(row.Vias.Select((v, i) => new ManualEdit("insert_via", Via: "v" + i, Position: v.Position, Padstack: v.Padstack))).ToArray());
            Check(session.Check().CanCommit, Bridge.Encode(session.Check().Issues));
        });
        test("Rotated square pads preserve board-aligned 45-degree routing", () =>
        {
            var b = Board(); Net(b, "N", [new(3, 3), new(9, 9)]);
            var pad = b.Shapes[0];
            b.Shapes[0] = pad with { Kind = "polygon", Diameter = 0,
                Points = new Point2[] { new(-.9, -.9), new(.9, -.9), new(.9, .9), new(-.9, .9) }
                    .Select(p => p.Rotate(37.5)).Select(p => new Point2(p.X + 3, p.Y + 3)).ToArray() };
            var row = Calculate(b).Nets.Single(); Check(row.Status == "routed");
            foreach (var path in row.Paths) foreach (var pair in path.Points.Zip(path.Points.Skip(1)))
            {
                double dx = Math.Abs(pair.First.X - pair.Second.X), dy = Math.Abs(pair.First.Y - pair.Second.Y);
                Check(Math.Min(dx, dy) < 1e-7 || Math.Abs(dx - dy) < 1e-7, "Off-angle square-pad escape");
            }
        });
        test("Wide traces escape pads when their radius exceeds the configured lead", () =>
        {
            var b = Board(); Net(b, "Power", [new(3, 6), new(9, 6)]); b.Width = 2;
            var row = Calculate(b, new(.25, PadExitMm: .3)).Nets.Single();
            Check(row.Status == "routed"); Near(6, row.LengthMm);
            var manual = new ManualRouteSession(b, "Power", new(.25, PadExitMm: .3));
            manual.Apply(0, new ManualEdit("set_path", Path: "power", Layer: "Top", Width: 2,
                Nodes: [new(new(3, 6)), new(new(9, 6))]));
            Check(manual.Check().CanCommit);
        });
        test("Scoped keepouts permit only their allowed nets in routing and manual checks", () =>
        {
            var b = Board(); Net(b, "Allowed", [new(2, 4), new(10, 4)]); Net(b, "Blocked", [new(2, 8), new(10, 8)]);
            b.Shapes.Add(Rect(5, 0, 2, 12, "signal") with { KeepoutNets = ["Blocked"], CopperClearance = 0 });
            var result = Calculate(b, new(.5, 10000, 2000, AllowVias: false, RefinementPasses: 0));
            Near(8, result.Nets.Single(n => n.Net == "Allowed").LengthMm);
            Check(result.Nets.Single(n => n.Net == "Blocked").Status != "routed");
            foreach (string net in new[] { "Allowed", "Blocked" })
            {
                double y = net == "Allowed" ? 4 : 8;
                var manual = new ManualRouteSession(b, net, new(.5));
                manual.Apply(0, new ManualEdit("set_path", Path: "p", Layer: "Top", Nodes: [new(new(2, y)), new(new(10, y))]));
                Check(manual.Check().CanCommit == (net == "Allowed"));
            }
        });
        test("DSN scoped keepout properties and edge clearance survive board copies", () =>
        {
            var b = DsnReader.Read("""
                (pcb test (unit mm) (structure (layer Top (type signal))
                  (boundary (rect pcb 0 0 12 12)) (rule (width .2) (clearance .2))
                  (property (pcb_gpt_copper_edge .5))
                  (keepout (rect signal 5 0 7 12) (property (pcb_gpt_id isolation)
                    (pcb_gpt_nets B) (pcb_gpt_kinds track via) (pcb_gpt_clearance 0))))
                  (network (net A) (net B)))
                """);
            var copy = RoutingCopper.Copy(b); Near(.5, copy.CopperEdgeClearance);
            var ko = copy.Shapes.Single(); Check(ko.Id == "isolation" && ko.Forbids("B", "wire") && ko.Forbids("B", "via"));
            Check(!ko.Forbids("A", "wire") && !ko.Forbids("B", "pad")); Near(0, ko.CopperClearance);
            var fixture = Board(); fixture.CopperEdgeClearance = .5;
            Net(fixture, "N", [new(2, .35), new(10, .35)]);
            Check(Calculate(fixture, new(.5, 10000, 1000, AllowVias: false)).Nets.Single().Status != "routed");
        });
        test("Sequential routing commits short nets before searching longer nets and preserves clearance", () =>
        {
            var b = Board(); Net(b, "Long", [new(2, 6), new(10, 6)]); Net(b, "Short", [new(6, 3), new(6, 9)]);
            var options = new RoutingOrderOptions(.25, AllowVias: false); var order = Calculate(b, options);
            string original = Bridge.Encode(b.Shapes); var copper = RoutingCopper.Copy(b); var events = new List<string>();
            var r = new SequentialRouter().Route(b, order, options, new(1), new InlineProgress<RoutingOrderEvent>(e =>
            {
                if (e.Kind is "net_started" or "net_committed") events.Add(e.Kind + ":" + e.Net);
                if (e.Result is { Committed: true } row) { ClearPaths(copper, row); RoutingCopper.Commit(copper, row); }
            }));
            Check(events.SequenceEqual(new[] { "net_started:Short", "net_committed:Short", "net_started:Long", "net_committed:Long" }));
            Check(r.Nets.All(n => n.Committed)); Near(6, r.Nets[0].LengthMm); Check(r.Nets[1].LengthMm > 8);
            Check(r.Nets[1].EstimatedLengthMm == 8 && r.Nets[1].Order == 2);
            Check(copper.WireCount > 0 && b.WireCount == 0 && Bridge.Encode(b.Shapes) == original);
        });
        test("Sequential failure policy counts attempts, stops, and resumes without duplicating committed nets", () =>
        {
            var b = Board(); Net(b, "A", [new(1, 1), new(3, 1)]); Net(b, "Blocked", [new(2, 6), new(10, 6)]); Net(b, "C", [new(2, 2), new(2, 10)]);
            var options = new RoutingOrderOptions(.5, 10000, 1000, AllowVias: false, RefinementPasses: 0); var order = Calculate(b, options);
            Check(order.Nets.All(r => r.Status == "routed")); b.Shapes.Add(Rect(5, 0, 2, 12));
            var stop = new SequentialRouter().Route(b, order, options, new(2, "stop"));
            Check(stop.StoppedOnFailure && !stop.Cancelled); Check(stop.Nets[0].Net == "A" && stop.Nets[0].Committed);
            var fail = stop.Nets.Single(n => n.Net == "Blocked"); Check(!fail.Committed && fail.Paths.Length == 0 && fail.RoutingAttempts == 2);
            Check(fail.Attempts.Select(a => a.Cycle).Distinct().SequenceEqual(new[] { 1, 2 }));
            Check(stop.Nets.Single(n => n.Net == "C").Status == "pending");
            RoutingCopper.Commit(b, stop.Nets[0]); var commits = new List<string>();
            var resumed = new SequentialRouter().Route(b, order, options, new(1, "continue", false), new InlineProgress<RoutingOrderEvent>(e => { if (e.Kind == "net_committed") commits.Add(e.Net!); }), previous: stop.Nets);
            Check(!resumed.StoppedOnFailure && !resumed.Cancelled && resumed.Nets.All(n => n.Status != "pending"));
            Check(commits.SequenceEqual(new[] { "C" })); Check(resumed.Nets[0].RoutingAttempts == 1);
            Check(resumed.Nets.Single(n => n.Net == "Blocked").RoutingAttempts == 3);
        });
        test("Sequential cancellation discards current net and keeps only whole committed nets", () =>
        {
            var b = Board(); Net(b, "A", [new(2, 2), new(4, 2)]); Net(b, "B", [new(2, 6), new(7, 6), new(7, 9)]);
            var options = new RoutingOrderOptions(.5); var order = Calculate(b, options); using var cts = new CancellationTokenSource();
            var r = new SequentialRouter().Route(b, order, options, new(3), new InlineProgress<RoutingOrderEvent>(e => { if (e.Kind == "attempt" && e.Net == "B") cts.Cancel(); }), cts.Token);
            Check(r.Cancelled && r.Nets[0].Committed && r.Nets[1].Status == "pending" && r.Nets[1].Paths.Length == 0 && b.WireCount == 0);
            var partial = order with { Cancelled = true };
            try { SequentialRouter.Queue(b, partial); } catch (InvalidOperationException) { return; }
            throw new Exception("Incomplete stage-1 order accepted");
        });
        test("Sequential via routes publish all-layer copper and explicit plane clearances", () =>
        {
            var b = Board(); b.Layers.Insert(1, new("Gnd", "power", "#00ff00", ["GND"])); Net(b, "N", [new(2, 6), new(10, 6)], ["Top", "Bottom"]); AddVia(b);
            b.Shapes.Add(Rect(0, 0, 12, 12, "Gnd", "plane") with { Net = "GND" });
            var options = new RoutingOrderOptions(.5, 100000, 10000, RefinementPasses: 0); var order = Calculate(b, options);
            var result = new SequentialRouter().Route(b, order, options, new(1)); var row = result.Nets.Single(); Check(row.Committed && row.ViaCount == 1);
            RoutingCopper.Commit(b, row); Check(b.ViaCount == 1 && b.Shapes.Count(s => s.Role == "via") == 3 && b.Shapes.Count(s => s.Role == "plane_clearance") == 1);
            Check(b.WireCount == row.Paths.Length); Check(b.Shapes.Where(s => s.Role is "wire" or "via").All(s => s.Net == "N"));
        });
        test("Routing straight shortest path, independent trials and ascending order", () =>
        {
            var b = Board(); Net(b, "Long", [new(2, 6), new(10, 6)]); Net(b, "Short", [new(6, 3), new(6, 9)]);
            string before = Bridge.Encode(b.Shapes); var r = Calculate(b);
            Check(r.Nets[0].Net == "Short" && r.Nets[0].Order == 1); Near(6, r.Nets[0].LengthMm); Near(8, r.Nets[1].LengthMm);
            Check(Bridge.Encode(b.Shapes) == before && b.WireCount == 0 && b.ViaCount == 0);
        });
        test("Routing detours around copper with full segment clearance", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)]); b.Shapes.Add(Rect(5, 4, 2, 4));
            var row = Calculate(b).Nets.Single(); Check(row.Status == "routed" && row.LengthMm > 8); ClearPaths(b, row);
        });
        test("A-star matches a known shortest eight-direction detour", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)]); b.Shapes.Add(Rect(5, 4, 2, 4));
            var row = Calculate(b, new(.5)).Nets.Single(); Near(3 + 5 * Math.Sqrt(2), row.LengthMm); ClearPaths(b, row);
        });
        test("Routing chooses shorter legal layer, without vias", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)], ["signal", "signal"]); b.Shapes.Add(Rect(5, 4, 2, 4));
            var row = Calculate(b).Nets.Single(); Check(row.Layer == "Bottom"); Near(8, row.LengthMm); Check(row.Paths.All(p => p.Layer == "Bottom"));
        });
        test("Routing rejects mixed surface pins without common layer", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)], ["Top", "Bottom"]);
            var row = Calculate(b).Nets.Single(); Check(row.Status == "no_common_layer" && row.LengthMm == null && row.Order == null);
        });
        test("Routing honours DO exclusion and class overrides", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)]);
            b.Commands = DoReader.Read("unit mm\ndefine (class C N)\nrule class C (width .4) (clearance .3)\nunselect net N\n");
            var row = Calculate(b).Nets.Single(); Check(row.Status == "excluded"); Near(.4, row.Width); Near(.3, row.Clearance);
        });
        test("Routing separates exhausted search budget from blocked path", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)]); b.Shapes.Add(Rect(5, 0, 2, 12));
            var limit = Calculate(b, new(.1, 100)); Check(limit.Nets[0].Status == "limit" && limit.Nets[0].LengthMm == null);
            var done = Calculate(b, new(.5)); Check(done.Nets[0].Status == "unreachable");
        });
        test("Routing retains a checked route when the improvement search hits its node limit", () =>
        {
            var b = Board(); b.Boundaries[0] = Rect(0, 0, 32, 12, "pcb", "boundary");
            Net(b, "N", [new(2, 4), new(28, 6)]);
            for (int i = 0; i < b.Shapes.Count; i++)
            {
                var pad = b.Shapes[i]; var p = pad.Points[0];
                b.Shapes[i] = Rect(p.X - 1, p.Y - .15, 2, .3, "Top", "pad") with
                    { Net = pad.Net, Component = pad.Component, Pin = pad.Pin };
            }
            var row = Calculate(b, new(.02, 100, 10000, AllowVias: false, RefinementPasses: 0)).Nets.Single();
            Check(row.Status == "routed" && row.Attempts.Single().LimitReached && row.ExpandedNodes == 100, row.Reason);
            Near(24 + 2 * Math.Sqrt(2), row.LengthMm);
            ClearPaths(b, row); Quality(row);
        });
        test("Sequential routing skips a fully exhausted graph on the same effective grid", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)]);
            b.Commands = DoReader.Read("unit mm\ngrid wire .5\n");
            b.Shapes.Add(Rect(5, 0, 2, 12));
            var options = new RoutingOrderOptions(.1, 10000, 10000, AllowVias: false);
            var result = new SequentialRouter().Route(b, Calculate(b, options), options, new(3));
            var row = result.Nets.Single();
            Check(row.Status == "unreachable" && row.RoutingAttempts == 1, row.Reason);
            Near(.5, row.Attempts.Single().SearchStepMm);
        });
        test("Routing keeps a completed imported wire and connects only the remaining gap", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)]);
            b.Shapes.Add(new("path", "Top", [new(2, 6), new(6, 6)], .2) { Role = "wire", Net = "N", FixedType = "fix" });
            b.WireCount = 1;
            var options = new RoutingOrderOptions(.5, AllowVias: false);
            var order = Calculate(b, options); Near(4, order.Nets.Single().LengthMm);
            var result = new SequentialRouter().Route(b, order, options, new(1));
            var partial = result.Nets.Single();
            Check(partial.Committed && partial.Paths.Single().Points[0].Distance(new(6, 6)) < 1e-8);
            RoutingCopper.Commit(b, partial);
            var next = new SequentialRouter().Route(b, Calculate(b, options), options, new(1)).Nets.Single();
            Check(next.Committed && next.Paths.Length == 0 && next.RoutingAttempts == 0);
            Near(0, next.LengthMm);
            RoutingCopper.Commit(b, next);
            Check(b.WireCount == 2 && b.Shapes.Count(s => s.FixedType == "fix") == 1);
        });
        test("Routing uses a copper group present on both sides before trying new vias", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(6, 6), new(10, 6)], ["Top", "signal", "Bottom"]);
            var row = Calculate(b, new(.5, AllowVias: false)).Nets.Single();
            Check(row.Status == "routed" && row.ViaCount == 0, row.Reason);
            Check(row.Paths.Select(w => w.Layer).ToHashSet().SetEquals(["Top", "Bottom"]));
            Near(8, row.LengthMm);
        });
        test("A diagonal turn uses the minimum legal length in millimetres", () =>
        {
            var b = Board();
            b.Width = .02; b.Clearance = .01;
            b.Boundaries[0] = new("polygon", "pcb",
                [new(.8, .95), new(2, .95), new(2.2, 1.15), new(3, 1.15), new(3.2, 1.35), new(4.7, 1.35),
                 new(4.7, 1.45), new(3.2, 1.45), new(3, 1.25), new(2.2, 1.25), new(2, 1.05), new(.8, 1.05)])
                { Role = "boundary" };
            Net(b, "N", [new(1, 1), new(4.5, 1.4)]);
            for (int i = 0; i < b.Shapes.Count; i++) b.Shapes[i] = b.Shapes[i] with { Diameter = .03 };
            var row = Calculate(b, new(.1, 10000, 5000, PadExitMm: .05, AllowVias: false, RefinementPasses: 0)).Nets.Single();
            Check(row.Status == "routed", row.Reason);
            Quality(row);
            var points = row.Paths.Single().Points;
            Check(points.Zip(points.Skip(1), (a, c) => a.Distance(c)).Count(d => Math.Abs(d - .2 * Math.Sqrt(2)) < 1e-7) == 2);
        });
        test("Routing cancellation retains completed estimates and source", () =>
        {
            var b = Board(); Net(b, "A", [new(2, 3), new(5, 3)]); Net(b, "B", [new(2, 9), new(5, 9)]);
            using var cts = new CancellationTokenSource();
            var r = new RoutingOrderCalculator().Calculate(b, new(), new InlineProgress<RoutingOrderEvent>(e => { if (e.Result != null) cts.Cancel(); }), cts.Token);
            Check(r.Cancelled && r.Nets.Length == 1 && b.WireCount == 0);
        });
        test("Routing multi-pin branches connect all terminals", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 2), new(8, 2), new(8, 8)]); var row = Calculate(b).Nets.Single();
            Near(12, row.LengthMm); Check(row.Paths.Length == 2); ClearPaths(b, row);
        });
        test("Routing board cutouts are obstacles, via-only keepouts allow traces", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)]);
            b.Shapes.Add(Rect(5, 0, 2, 12) with { KeepoutKind = "via_keepout" }); Near(8, Calculate(b).Nets[0].LengthMm);
            b.Boundaries[0] = b.Boundaries[0] with { Windows = [Rect(5, 4, 2, 4).Points] };
            var row = Calculate(b).Nets[0]; Check(row.Status == "routed" && row.LengthMm > 8);
            foreach (var p in row.Paths) for (int i = 1; i < p.Points.Length; i++) Check(RoutingGeometry.RingDistance(p.Points[i - 1], p.Points[i], b.Boundaries[0].Windows[0], true) >= .3 - 1e-8);
        });
        test("Routing detects sub-grid obstacles and polygon windows", () =>
        {
            Near(0, RoutingGeometry.CopperDistance(new(0, 0), new(1, 1), Rect(.49, 0, .02, 1)));
            var area = Rect(0, 0, 10, 10) with { Windows = [Rect(2, 2, 6, 6).Points] };
            Near(2, RoutingGeometry.CopperDistance(new(4, 4), new(6, 6), area));
            Near(0, RoutingGeometry.CopperDistance(new(4, 4), new(9, 9), area));
        });
        test("Routing does not silently ignore unsupported constraints", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)]); b.Commands = DoReader.Read("set unknown_constraint on\n");
            try { Calculate(b); } catch (InvalidOperationException) { return; }
            throw new Exception("Unsupported rule accepted");
        });
        test("Routing rejects typed DO clearances instead of using a plain value", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)]);
            b.Commands = DoReader.Read("unit mm\ndefine (class C N)\nrule class C (clearance .3 (type smd_smd))\n");
            try { Calculate(b); } catch (InvalidOperationException) { return; }
            throw new Exception("Typed clearance accepted");
        });
        test("Off-grid dense pads escape straight past their edge", () =>
        {
            var b = Board(); Net(b, "N", [new(2.05, 6.05), new(10, 9.2)]);
            for (int i = 0; i < b.Shapes.Count; i++) { var s = b.Shapes[i]; var p = s.Points[0]; b.Shapes[i] = Rect(p.X - .8, p.Y - .16, 1.6, .32, "Top", "pad") with { Component = s.Component, Pin = s.Pin, Net = s.Net }; }
            b.Shapes.Add(Rect(1.25, 6.39, 1.6, .32, "Top", "pad") with { Net = "foreign" });
            b.Shapes.Add(Rect(1.25, 5.39, 1.6, .32, "Top", "pad") with { Net = "foreign" });
            var row = Calculate(b, new(.1, RefinementPasses: 0, AllowVias: false)).Nets[0]; Check(row.Status == "routed", row.Reason); ClearPaths(b, row); Quality(row);
            var path = row.Paths[0].Points; Near(path[0].Y, path[1].Y); Check(path[0].Distance(path[1]) >= 1.1 - 1e-7, "Turn inside pad escape");
        });
        test("Vias are attempted only after all no-via passes and connect both layers", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)]); AddVia(b); b.Shapes.Add(Rect(5, 0, 2, 12));
            string original = Bridge.Encode(b.Shapes); var row = Calculate(b, new(.5, 100000, 10000, RefinementPasses: 1)).Nets[0];
            Check(row.Status == "routed", row.Reason); Check(row.ViaCount == 2, $"Expected two vias, got {row.ViaCount}");
            Check(row.Attempts.Length >= 3 && row.Attempts[^1].WithVias && row.Attempts.Take(row.Attempts.Length - 1).All(a => !a.WithVias));
            Check(row.Paths.Any(w => w.Layer == "Bottom")); ClearPaths(b, row); Quality(row);
            foreach (var via in row.Vias) foreach (var layer in new[] { "Top", "Bottom" }) Check(row.Paths.Where(w => w.Layer == layer).Any(w => w.Points.Any(p => p.Distance(via.Position) < 1e-8)), "Disconnected via");
            Check(Bridge.Encode(b.Shapes) == original && b.ViaCount == 0 && b.WireCount == 0);
        });
        test("A finer via pass finds centres between nodes of the initial grid", () =>
        {
            // Keep the via pocket beyond the local fanout reach of both pads.
            var b = Board(); b.Boundaries[0] = Rect(0, 0, 24, 12, "pcb", "boundary");
            Net(b, "N", [new(.5, 6), new(23.5, 6)], ["Top", "Bottom"]); AddVia(b);
            b.Commands = DoReader.Read("unit mm\ngrid via .25\n");
            b.Shapes.Add(Rect(0, 0, 10.79, 12) with { KeepoutKind = "via_keepout" });
            b.Shapes.Add(Rect(11.71, 0, 24 - 11.71, 12) with { KeepoutKind = "via_keepout" });
            var row = Calculate(b, new(.5, 100000, 10000, RefinementPasses: 1)).Nets.Single();
            Check(row.Status == "routed" && row.ViaCount == 1, row.Reason);
            Check(row.Attempts.All(a => a.WithVias));
            Check(row.Attempts.Select(a => a.Status).SequenceEqual(["unreachable", "routed"]));
            Near(.25, row.Attempts[^1].SearchStepMm);
            Near(11.25, row.Vias[0].Position.X);
        });
        test("Via fallback obeys via keepouts and DO allowed styles", () =>
        {
            var b = Board(); Net(b, "N", [new(2, 6), new(10, 6)], ["Top", "Bottom"]); AddVia(b);
            b.Commands = DoReader.Read("unit mm\ndefine (class C N)\ncircuit class C (use_via forbidden)\n");
            Check(Calculate(b, new(.5, 10000, 2000, RefinementPasses: 0)).Nets[0].Status != "routed");
            b.Commands = new(); b.Shapes.Add(Rect(0, 0, 12, 12, "Bottom") with { KeepoutKind = "via_keepout" });
            var row = Calculate(b, new(.5, 10000, 2000, RefinementPasses: 0)).Nets[0]; Check(row.Status != "routed" && row.ViaCount == 0);
        });
        test("Through-vias check internal layers and carry explicit power-plane clearances", () =>
        {
            var b = Board(); b.Layers.Insert(1, new("Gnd", "power", "#00ff00", ["GND"])); Net(b, "N", [new(2, 6), new(10, 6)], ["Top", "Bottom"]); AddVia(b);
            b.Shapes.Add(Rect(0, 0, 12, 12, "Gnd", "plane") with { Net = "GND" });
            var row = Calculate(b, new(.5, 100000, 10000, RefinementPasses: 0)).Nets[0]; Check(row.Status == "routed", row.Reason); Check(row.ViaCount == 1);
            Check(row.Vias[0].Pads.Length == 3 && row.Vias[0].PlaneClearances.Length == 1); Near(.9, row.Vias[0].PlaneClearances[0].Diameter);
            b.Shapes.Add(Rect(0, 0, 12, 12, "Gnd", "pad") with { Net = "foreign" });
            Check(Calculate(b, new(.5, 10000, 2000, RefinementPasses: 0)).Nets[0].Status != "routed", "Via crossed inner copper");
        });
    }
}
