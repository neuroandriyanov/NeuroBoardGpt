using RoutePcb.Core;

internal static class ContactTests
{
    private static void Check(bool value, string message) { if (!value) throw new Exception(message); }

    public static void Run(Action<string, Action> test, string root)
    {
        Board Load() => DsnReader.Load(Path.Combine(root, "tests", "fixtures", "contact-audit.dsn"));
        test("Contact audit detects a same-net gap on one layer and previews a safe centered route", () =>
        {
            Board board = Load();
            ContactAudit before = CopperContacts.Scan(board);
            CopperContact issue = before.Entries.Single(row => row.IsDefect);
            Check(issue is { Kind: "via", Layer: "Top", Status: "near_gap", GapMm: .0743 }, Bridge.Encode(issue));
            Check(before.Objects is { Pads: 2, Vias: 2, Wires: 2, PadsWithCenteredWire: 2, ViasWithCenteredWire: 2 },
                  Bridge.Encode(before.Objects));
            Check(before.Layers["Bottom"]["via"]["centered"] == 2, "Bottom via entries");
            string original = Bridge.Encode(BoardEditing.Snapshot(board));
            ContactRepairPlan plan = ContactRepair.Preview(board, issue.Id, before);
            Check(plan is { SafeToApply: true, Strategy: "center" } && plan.Operations.Length == 1, Bridge.Encode(plan));
            Check(original == Bridge.Encode(BoardEditing.Snapshot(board)), "Preview mutated the board");
            var edit = new BoardEditSession(board);
            edit.Apply(0, plan.Operations);
            Check(edit.Check().CanCommit, Bridge.Encode(edit.Check()));
            ContactAudit after = CopperContacts.Scan(edit.Draft);
            Check(!after.Entries.Any(row => row.IsDefect) && after.Layers["Top"]["via"]["centered"] == 2, "Draft contact audit");
        });
        test("Pad contact groups distinguish a tangent, a shallow touch and an off-center entry", () =>
        {
            var board = Load();
            int i = board.Shapes.FindIndex(s => s.Role == "wire" && s.Layer == "Top");
            Shape original = board.Shapes[i];
            foreach (var (endpoint, status) in new[] { (3.45,"near_gap"), (3.4,"tangent"), (3.37,"shallow"),
                         (3.14,"off_center"), (3.0,"centered") })
            {
                board.Shapes[i] = original with { Points = [new(endpoint, 10), new(23, 10)] };
                CopperContact contact = CopperContacts.Scan(board).Entries.Single(row => row.OtherId == "A-1");
                Check(contact.Status == status, Bridge.Encode(contact));
            }
            board.Shapes[i] = original with { Points = [new(3,10), new(3,12), new(3.45,12), new(3.45,10), new(23,10)] };
            var entries = CopperContacts.Scan(board).Entries.Where(row => row.OtherId == "A-1").Select(row => row.Status).ToHashSet();
            Check(entries.SetEquals(["centered", "near_gap"]), string.Join(", ", entries));
        });
        test("Contact audit requires physical neck width and recognises a covered gap", () =>
        {
            var board = Load();
            var bridge = new Shape("path", "Top", [new(13.25, 10), new(13.25, 10.5743)], .2)
                { Role = "wire", Net = "N", Id = "probe-bridge" };
            board.Shapes.Add(bridge);
            var covered = CopperContacts.Scan(board);
            Check(covered.Counts["via"]["covered"] == 1 && !covered.Entries.Any(row => row.IsDefect), "Covered gap");
            board.Shapes.Remove(bridge);
            int index = board.Shapes.FindIndex(s => s.Role == "wire" && s.Layer == "Top");
            Shape wire = board.Shapes[index];
            board.Shapes[index] = wire with { Points = [new(3, 10), new(6.97, 10)] };
            board.Shapes.Add(wire with { Id = "probe-tail", Points = [new(7.03, 10), new(23, 10)] });
            CopperContact neck = CopperContacts.Scan(board).Entries.Single(row => row.Kind == "wire" && row.IsDefect);
            Check(neck is { Status: "shallow", RequiredMm: .2 } && neck.OverlapMm > .1, Bridge.Encode(neck));
        });
    }
}
