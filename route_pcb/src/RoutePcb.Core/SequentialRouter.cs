using System.Diagnostics;

namespace RoutePcb.Core;

public sealed record SequentialRoutingRules(int AttemptsPerNet = 3, string OnFailure = "continue", bool ManualHelp = true)
{
    public void Validate()
    {
        if (AttemptsPerNet is < 1 or > 10) throw new ArgumentException("Попыток на цепь: от 1 до 10.");
        if (OnFailure is not "continue" and not "stop") throw new ArgumentException("При неудаче: continue или stop.");
    }
}
public sealed record SequentialRoutingResult(NetRouteEstimate[] Nets, bool Cancelled, bool StoppedOnFailure, double ElapsedMs)
{
    public string? HelpNet { get; init; }
}

// Only successful whole nets are published. Each next search gets freshly indexed committed copper.
public sealed class SequentialRouter
{
    private sealed class Forward(Action<RoutingOrderEvent> action) : IProgress<RoutingOrderEvent>
    { public void Report(RoutingOrderEvent value) => action(value); }

    public static NetRouteEstimate[] Queue(Board board, RoutingOrderResult order)
    {
        if (order.Cancelled || order.Nets.Length != board.Nets.Count ||
            !order.Nets.Select(n => n.Net).ToHashSet(StringComparer.Ordinal).SetEquals(board.Nets.Select(n => n.Name)) ||
            order.Nets.Select(n => n.Net).Distinct().Count() != order.Nets.Length)
            throw new InvalidOperationException("Сначала завершите этап 1 для этой платы.");
        int position = 0;
        return order.Nets.OrderBy(n => n.Status == "routed" ? 0 : n.Status == "excluded" ? 2 : 1)
            .ThenBy(n => n.LengthMm ?? double.PositiveInfinity).ThenBy(n => n.Net, StringComparer.Ordinal)
            .Select(n => n with
            {
                Order = n.Status == "excluded" ? null : ++position,
                Status = n.Status == "excluded" ? "excluded" : "pending",
                EstimatedLengthMm = n.LengthMm,
                LengthMm = null,
                Paths = [],
                Vias = [],
                Attempts = [],
                ExpandedNodes = 0,
                ElapsedMs = 0,
                Reason = n.Status == "excluded" ? n.Reason : "",
                Committed = false,
                RoutingAttempts = 0
            }).ToArray();
    }

    public SequentialRoutingResult Route(Board source, RoutingOrderResult order, RoutingOrderOptions options,
        SequentialRoutingRules policy, IProgress<RoutingOrderEvent>? progress = null, CancellationToken cancellationToken = default,
        IReadOnlyList<NetRouteEstimate>? previous = null)
    {
        policy.Validate(); RoutingOrderCalculator.ValidateOptions(options); RoutingRules.Validate(source);
        var rows = Queue(source, order); var working = RoutingCopper.Copy(source); var watch = Stopwatch.StartNew();
        // On resume, source already contains every successful net. Failed nets are retried in the original order.
        foreach (var old in previous ?? [])
        {
            int index = Array.FindIndex(rows, r => r.Net == old.Net);
            if (index >= 0) rows[index] = old with { Order = rows[index].Order };
        }
        int Completed() => rows.Count(r => r.Status != "pending");
        progress?.Report(new("started", Completed(), rows.Length, null, "Этап 2. Последовательная прокладка от коротких цепей к длинным."));
        bool stopped = false; string? helpNet = null;
        try
        {
            for (int i = 0; i < rows.Length; i++)
            {
                if (rows[i].Committed || rows[i].Status == "excluded") continue;
                cancellationToken.ThrowIfCancellationRequested();
                var queued = rows[i]; var netWatch = Stopwatch.StartNew();
                progress?.Report(new("net_started", Completed(), rows.Length, queued.Net, "Прокладка " + queued.Net));
                var events = new Forward(e => { if (e.Kind == "attempt") progress?.Report(e with { Completed = Completed(), Total = rows.Length }); });
                var result = new RoutingOrderCalculator().Calculate(working, options, events, cancellationToken,
                    new HashSet<string>([queued.Net]), policy.AttemptsPerNet, queued.RoutingAttempts);
                if (result.Cancelled) cancellationToken.ThrowIfCancellationRequested();
                var row = result.Nets.Single();
                row = row with
                {
                    Order = queued.Order,
                    EstimatedLengthMm = queued.EstimatedLengthMm,
                    Attempts = [.. queued.Attempts, .. row.Attempts],
                    ExpandedNodes = queued.ExpandedNodes + row.ExpandedNodes,
                    ElapsedMs = queued.ElapsedMs + netWatch.Elapsed.TotalMilliseconds,
                    Committed = row.Status == "routed"
                };
                cancellationToken.ThrowIfCancellationRequested();
                if (row.Committed)
                {
                    RoutingCopper.Commit(working, row);
                    rows[i] = row;
                    string description = $"{row.Net}: проложена, {row.LengthMm:F3} мм, переходов {row.ViaCount}.";
                    progress?.Report(new("net_committed", Completed(), rows.Length, row.Net, (description + " " + row.Reason).TrimEnd(), row));
                    continue;
                }
                rows[i] = row;
                progress?.Report(new("net_failed", Completed(), rows.Length, row.Net, $"{row.Net}: {row.StatusText}. {row.Reason}", row));
                stopped = policy.ManualHelp || policy.OnFailure == "stop";
                if (policy.ManualHelp) helpNet = row.Net;
                if (stopped) break;
            }
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        { return new(rows, true, false, watch.Elapsed.TotalMilliseconds); }
        return new(rows, false, stopped, watch.Elapsed.TotalMilliseconds) { HelpNet = helpNet };
    }
}

public static class RoutingCopper
{
    public static bool PinsConnected(Board board, string net, RoutedWire[] wires, RoutedVia[] vias) =>
        new ManualConnectivity(board, net, wires, vias).PinsConnected;

    public static Board Copy(Board source)
    {
        var copy = new Board
        {
            Name = source.Name,
            Unit = source.Unit,
            Resolution = source.Resolution,
            Source = source.Source,
            SourceText = source.SourceText,
            DsnPath = source.DsnPath,
            DoPath = source.DoPath,
            Commands = source.Commands,
            Width = source.Width,
            Clearance = source.Clearance,
            CopperEdgeClearance = source.CopperEdgeClearance,
            WireCount = source.WireCount,
            ViaCount = source.ViaCount
        };
        copy.Layers.AddRange(source.Layers); copy.Components.AddRange(source.Components); copy.Nets.AddRange(source.Nets);
        copy.Shapes.AddRange(source.Shapes); copy.Boundaries.AddRange(source.Boundaries); copy.ViaStyles.AddRange(source.ViaStyles); copy.Warnings.AddRange(source.Warnings);
        return copy;
    }
    public static void Commit(Board board, NetRouteEstimate row)
    {
        if (row.Status != "routed" || !row.Committed) throw new ArgumentException("Можно добавить только полностью проложенную цепь.");
        AppendChecked(board, row.Paths, row.Vias);
    }
    internal static void AppendChecked(Board board, RoutedWire[] wires, RoutedVia[] vias)
    {
        board.Shapes.AddRange(wires.Select(w => new Shape("path", w.Layer, w.Points, w.Width) { Role = "wire", Net = w.Net, Id = "wire-" + Guid.NewGuid().ToString("N") }));
        foreach (var via in vias)
        {
            string id = "via-" + Guid.NewGuid().ToString("N");
            board.Shapes.AddRange(via.Pads.Select(p => p with { Role = "via", Id = id, Padstack = via.Padstack, ViaPosition = via.Position }));
            board.Shapes.AddRange(via.PlaneClearances.Select(p => p with { Id = id }));
        }
        board.WireCount += wires.Length; board.ViaCount += vias.Length;
    }
}
