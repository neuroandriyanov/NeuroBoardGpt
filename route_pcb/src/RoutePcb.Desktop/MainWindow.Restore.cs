using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public partial class MainWindow
{
    private static string TextHash(string text) => Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(text)));
    private sealed record RoutingRestore(RoutingOrderResult Order, NetRouteEstimate[] Nets, RoutingOrderOptions Options,
        SequentialRoutingRules Policy, string State, string Message, string? JobId, DateTimeOffset? Started,
        DateTimeOffset? Finished, double ElapsedMs, RoutingLogEntry[] Log, ManualDraft[] Drafts, Board Base);

    private static RoutingRestore ReadRoutingRestore(Board source, string path)
    {
        using var json = JsonDocument.Parse(File.ReadAllText(path)); var root = json.RootElement;
        if (root.GetProperty("dsnHash").GetString() != TextHash(source.SourceText) || root.GetProperty("doHash").GetString() != TextHash(source.Commands.SourceText))
            throw new InvalidOperationException("DSN или DO отличаются от сохранённого отчёта. Восстановление отменено.");
        if (root.TryGetProperty("workspaceBase", out var snapshot)) source = BoardEditing.Restore(source, snapshot.Deserialize<BoardSnapshot>(Bridge.Json) ?? throw new FormatException("Нет рабочей платы."));
        var status = root.GetProperty("status");
        if (status.GetProperty("stage").GetInt32() != 2) throw new InvalidOperationException("Восстановление требует отчёт этапа 2.");
        var order = root.GetProperty("stage1Order").Deserialize<RoutingOrderResult>(Bridge.Json) ?? throw new FormatException("В отчёте нет порядка цепей.");
        var rows = root.GetProperty("nets").Deserialize<NetRouteEstimate[]>(Bridge.Json) ?? throw new FormatException("В отчёте нет цепей.");
        var queue = SequentialRouter.Queue(source, order);
        if (rows.Length != queue.Length || !rows.Select(r => r.Net).SequenceEqual(queue.Select(r => r.Net))) throw new FormatException("Порядок цепей в отчёте повреждён.");
        bool PointOk(Point2 p) => double.IsFinite(p.X) && double.IsFinite(p.Y) && Math.Abs(p.X) < 1e9 && Math.Abs(p.Y) < 1e9;
        foreach (var row in rows)
        {
            if (row.Paths == null || row.Vias == null || row.Attempts == null || row.Pins != source.Nets.Single(n => n.Name == row.Net).Pins.Length || row.Order != queue.Single(n => n.Net == row.Net).Order)
                throw new FormatException("Некорректная цепь в отчёте: " + row.Net);
            if (row.Committed && row.Status != "routed" || !row.Committed && (row.Paths.Length > 0 || row.Vias.Length > 0))
                throw new FormatException("Некорректный статус меди: " + row.Net);
            foreach (var wire in row.Paths)
                if (wire.Net != row.Net || !source.Layers.Any(l => l.Name == wire.Layer) || !double.IsFinite(wire.Width) || wire.Width <= 0 || wire.Points.Length < 2 || wire.Points.Any(p => !PointOk(p)))
                    throw new FormatException("Некорректная дорожка: " + row.Net);
            foreach (var via in row.Vias)
                if (via.Net != row.Net || !PointOk(via.Position) || !source.ViaStyles.Any(v => v.Name == via.Padstack) || via.Pads.Length == 0 ||
                    via.Pads.Concat(via.PlaneClearances).Any(s => s.Net != row.Net || !source.Layers.Any(l => l.Name == s.Layer) || s.Kind != "circle" || s.Points.Length != 1 || !PointOk(s.Points[0]) || !double.IsFinite(s.Diameter) || s.Diameter <= 0))
                    throw new FormatException("Некорректный переход: " + row.Net);
        }
        // Older reports can contain a routed flag after partial baseline copper
        // was lost by an unrelated board edit. Preserve every surviving shape,
        // but never restore that flag without checking the physical connection.
        var rechecked = new List<string>();
        for (int i = 0; i < rows.Length; i++)
        {
            var row = rows[i];
            if (!row.Committed) continue;
            var working = RoutingCopper.Copy(source); RoutingCopper.Commit(working, row);
            if (BoardEditing.Connected(working, row.Net)) continue;
            RoutingCopper.Commit(source, row);
            rows[i] = row with { Committed = false, Status = "pending", Paths = [], Vias = [],
                LengthMm = null, Layer = null, ManualDraft = null, Reason = "При восстановлении обнаружен разрыв сохранённой меди; требуется достройка." };
            rechecked.Add(row.Net);
        }
        var options = status.GetProperty("options").Deserialize<RoutingOrderOptions>(Bridge.Json) ?? new(); RoutingOrderCalculator.ValidateOptions(options);
        var policy = status.GetProperty("policy").Deserialize<SequentialRoutingRules>(Bridge.Json) ?? source.Commands.Routing; policy.Validate();
        string state = status.GetProperty("state").GetString() ?? "cancelled";
        var draft = root.TryGetProperty("manualDraft", out var d) && d.ValueKind != JsonValueKind.Null ? d.Deserialize<ManualDraft>(Bridge.Json) : null;
        var drafts = root.TryGetProperty("parkedDrafts", out var parked) ? parked.Deserialize<ManualDraft[]>(Bridge.Json) ?? [] : [];
        if (draft != null) drafts = [.. drafts.Where(p => p.Net != draft.Net), draft];
        foreach (var item in drafts)
        {
            var working = RoutingCopper.Copy(source);
            foreach (var row in rows.Where(r => r.Committed && r.Net != item.Net)) RoutingCopper.Commit(working, row);
            _ = new ManualRouteSession(working, item.Net, options, item);
        }
        if (state is "manual" or "manual_search" or "awaiting_help") state = "stopped";
        if (state is not "completed" and not "stopped" and not "failed") state = "cancelled";
        if (rechecked.Count > 0) state = "stopped";
        string message = rechecked.Count > 0 ? "Восстановлены данные; проверка обнаружила разрывы: " + string.Join(", ", rechecked)
            : status.GetProperty("message").GetString() ?? "Восстановлена трассировка";
        return new(order, rows, options, policy, state, message,
            status.GetProperty("jobId").GetString(), status.GetProperty("started").Deserialize<DateTimeOffset?>(), status.GetProperty("finished").Deserialize<DateTimeOffset?>(),
            status.GetProperty("elapsedMs").GetDouble(), root.GetProperty("log").Deserialize<RoutingLogEntry[]>(Bridge.Json) ?? [], drafts, source);
    }
    private void RestoreRouting(RoutingRestore saved)
    {
        board = saved.Base;
        routingBase = RoutingCopper.Copy(board!);
        foreach (var row in saved.Nets.Where(n => n.Committed)) RoutingCopper.Commit(board!, row);
        routingStage = 2; routingResult = saved.Order; routingOptions = saved.Options; sequentialPolicy = saved.Policy;
        routingRows.AddRange(saved.Nets); routingLog.AddRange(saved.Log);
        foreach (var draft in saved.Drafts) parkedManualDrafts[draft.Net] = draft;
        routingState = saved.State; routingMessage = saved.Message; routingId = saved.JobId;
        routingStarted = saved.Started; routingFinished = saved.Finished;
        sequentialResult = new(saved.Nets, saved.State == "cancelled", saved.State == "stopped", saved.ElapsedMs);
        SetRoutingControls(saved.Options);
        LogRouting("Рабочая трассировка восстановлена из отчёта."); RefreshRouting();
    }
}
