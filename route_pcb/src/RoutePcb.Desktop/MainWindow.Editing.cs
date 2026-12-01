using System.IO;
using System.Text.Json;
using System.Windows;
using Microsoft.Win32;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public partial class MainWindow
{
    private BoardEditSession? boardEdit;
    private BoardEditWindow? boardEditWindow;
    private void ExportSesClick(object sender, RoutedEventArgs e)
    {
        if (board == null) return;
        try
        {
            RequireRoutingIdle();
            var dialog = new SaveFileDialog { Filter = "Сеанс SPECCTRA (*.ses)|*.ses", FileName = Path.ChangeExtension(board.Name, ".ses") };
            if (dialog.ShowDialog(this) == true) { ExportSes(dialog.FileName); StatusText.Text = "SES сохранён: " + dialog.FileName; }
        }
        catch (Exception ex) { MessageBox.Show(this, ex.Message, "Экспорт SES"); }
    }
    private object ExportSes(string path)
    {
        RequireRoutingIdle();
        if (board == null || loadGate.CurrentCount == 0) throw new InvalidOperationException("Дождитесь загрузки платы.");
        return new { path = SesWriter.Save(board, path), wires = board.WireCount, vias = board.ViaCount, components = board.Components.Count,
            pendingNets = routingStage == 2 ? routingRows.Count(r => !r.Committed && r.Status != "excluded") : (int?)null };
    }
    private void EditBoardClick(object sender, RoutedEventArgs e)
    {
        try { BeginBoardEdit(); } catch (Exception ex) { MessageBox.Show(this, ex.Message, "Правка платы"); }
    }
    private void BeginBoardEdit()
    {
        if (boardEdit == null)
        {
            RequireRoutingIdle();
            if (board == null || loadGate.CurrentCount == 0 || rulesEditor != null) throw new InvalidOperationException("Откройте плату и закройте редактор правил.");
            boardEdit = new(board); ShowRoute(null);
        }
        if (boardEditWindow == null)
        {
            boardEditWindow = new(this) { Owner = this };
            boardEditWindow.Closed += (_, _) => { boardEditWindow = null; if (boardEdit != null) FinishBoardEdit(); };
        }
        RefreshBoardEdit(); boardEditWindow.Show();
    }
    internal BoardEditSession Editing => boardEdit ?? throw new InvalidOperationException("Сначала pcb_edit_begin.");
    internal void ApplyBoardEdit(params BoardEdit[] edits) { Editing.Apply(Editing.Revision, edits); RefreshBoardEdit(); }
    private void RefreshBoardEdit()
    {
        SetWorkingBoard(Editing.Draft); RefreshLists(); RefreshInspector(); boardEditWindow?.Refresh(Editing); RefreshRouting();
    }
    internal void FinishBoardEdit()
    {
        var original = boardEdit?.Original; boardEdit = null;
        if (original != null) SetWorkingBoard(original);
        var window = boardEditWindow; boardEditWindow = null; window?.Close(); RefreshLists(); RefreshInspector(); RefreshRouting();
    }
    internal void CommitBoardEdit(bool allowUnrouted)
    {
        var session = Editing; var check = session.Check(); var committed = session.Commit(allowUnrouted);
        // Keep the established queue; edited complete nets get fresh geometry, broken nets become pending.
        if (routingStage == 2)
        {
            var updatedRows = routingRows.ToArray();
            for (int i = 0; i < routingRows.Count; i++)
            {
                var r = routingRows[i]; if (!check.AffectedNets.Contains(r.Net) || r.Status == "excluded") continue;
                bool done = BoardEditing.Connected(committed, r.Net);
                var wires = done ? BoardEditing.Wires(committed, r.Net) : [];
                var vias = done ? BoardEditing.Vias(committed, r.Net) : [];
                updatedRows[i] = r with { Committed = done, Status = done ? "routed" : "pending", Paths = wires, Vias = vias,
                    LengthMm = done ? wires.Sum(w => w.Points.Zip(w.Points.Skip(1), (a, b) => a.Distance(b)).Sum()) : null,
                    Layer = done ? string.Join(" + ", wires.Select(w => w.Layer).Distinct()) : null,
                    ManualDraft = null, Reason = done ? "Изменена в редакторе платы." : "Соединения изменены; требуется достройка." };
            }
            routingRows.Clear(); routingRows.AddRange(updatedRows);
            routingBase = RoutingWorkspace.RebaseAfterEdit(committed, routingBase!, routingRows, check.AffectedNets.ToHashSet());
            routingState = "stopped"; routingFinished = DateTimeOffset.Now;
        }
        else
        {
            // Independent length estimates become stale when the placement/copper changes.
            routingResult = null; routingRows.Clear(); routingState = "idle"; routingBase = null;
        }
        foreach (string net in check.AffectedNets) parkedManualDrafts.Remove(net);
        boardEdited |= session.CanUndo;
        boardEdit = null; var window = boardEditWindow; boardEditWindow = null; window?.Close();
        SetWorkingBoard(committed); RefreshLists(); RefreshInspector();
        routingMessage = "Правка платы применена"; LogRouting(routingMessage); RefreshRouting();
    }
    private object EditStatus() => new { active = boardEdit != null, sessionId = boardEdit?.Id, revision = boardEdit?.Revision, selection = boardEditWindow?.Selection,
        canUndo = boardEdit?.CanUndo ?? false, canRedo = boardEdit?.CanRedo ?? false, validation = boardEdit?.Check(), routing = RoutingStatus() };
    private object EditTool(string name, JsonElement args)
    {
        void Guard()
        {
            if (!args.TryGetProperty("sessionId", out var id) || id.GetString() != Editing.Id || !args.TryGetProperty("expectedRevision", out var rev) || rev.GetInt32() != Editing.Revision)
                throw new InvalidOperationException("Сеанс или версия изменились. Прочитайте pcb_edit_status.");
        }
        switch (name)
        {
            case "pcb_edit_begin": BeginBoardEdit(); return EditStatus();
            case "pcb_edit_status": case "pcb_edit_check": return EditStatus();
            case "pcb_edit_select":
                Guard();
                boardEditWindow!.SelectObject(args.GetProperty("id").GetString() ?? "", args.TryGetProperty("kind", out var kind) ? kind.GetString() : null);
                return EditStatus();
            case "pcb_edit_apply": Guard(); ApplyBoardEdit(args.GetProperty("operations").Deserialize<BoardEdit[]>(Bridge.Json) ?? []); return EditStatus();
            case "pcb_edit_commit": Guard(); CommitBoardEdit(args.TryGetProperty("allowUnrouted", out var allow) && allow.GetBoolean()); return Summary();
            case "pcb_edit_cancel": Guard(); FinishBoardEdit(); return Summary();
            default: throw new ArgumentException("Неизвестный инструмент правки.");
        }
    }
    private object ListObjects(JsonElement args)
    {
        string? Str(string key) => args.TryGetProperty(key, out var v) ? v.GetString() : null;
        int Int(string key, int d) => args.TryGetProperty(key, out var v) ? v.GetInt32() : d;
        string? kind = Str("kind"), net = Str("net"), reference = Str("reference");
        var objects = new List<object>();
        if (kind is null or "component") objects.AddRange(board!.Components.Where(c => (reference == null || c.Reference == reference) && (net == null || c.Pads.Any(p => p.Net == net)))
            .Select(c => new { id = c.Reference, kind = "component", c.Reference, c.Position, c.Rotation, c.Side, c.Bounds, c.Pads }));
        if (kind is null or "wire") objects.AddRange(board!.Shapes.Where(s => s.Role == "wire" && (net == null || s.Net == net)).Select(s => new { s.Id, kind = "wire", s.Net, s.Layer, s.Width, s.Points, s.Bounds, geometryKind = s.Kind }));
        if (kind is null or "via") objects.AddRange(board!.Shapes.Where(s => s.Role == "via" && (net == null || s.Net == net)).GroupBy(s => s.Id).Select(g => new { id = g.Key, kind = "via", g.First().Net, position = g.First().ViaPosition, g.First().Padstack, pads = g.ToArray() }));
        return new { sessionId = boardEdit?.Id, revision = boardEdit?.Revision ?? revision, total = objects.Count, items = objects.Skip(Math.Max(0, Int("offset", 0))).Take(Math.Clamp(Int("limit", 100), 1, 500)) };
    }
}
