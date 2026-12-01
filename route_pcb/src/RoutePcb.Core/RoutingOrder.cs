using System.Diagnostics;

namespace RoutePcb.Core;

public sealed record RoutingOrderOptions(double SearchStepMm = .1, int MaxExpandedNodes = 250000, int MaxNetMilliseconds = 30000,
    double PadExitMm = .3, double MinStraightMm = .25, double BendPenaltyMm = .25, bool AllowVias = true, double ViaPenaltyMm = 10, int RefinementPasses = 2);
public sealed record RoutingAttempt(double SearchStepMm, bool WithVias, string Status, long ExpandedNodes, double ElapsedMs, string Reason)
{
    public double HeuristicWeight { get; init; } = 1;
    public int Cycle { get; init; } = 1;
    public string? Layer { get; init; }
    public bool LimitReached { get; init; } = Status == "limit";
}
public sealed record NetRouteEstimate(string Net, int Pins, string Status, double? LengthMm, string? Layer, string Reason, RoutedWire[] Paths, double Width, double Clearance, long ExpandedNodes, double ElapsedMs)
{
    public int? Order { get; set; }
    public bool Committed { get; init; }
    public int RoutingAttempts { get; init; }
    public double? EstimatedLengthMm { get; init; }
    public RoutedVia[] Vias { get; init; } = [];
    public ManualDraft? ManualDraft { get; init; }
    public RoutingAttempt[] Attempts { get; init; } = [];
    public int ViaCount => Vias.Length;
    public string StatusText => Status switch { "routed" => Committed ? "Проложена" : ViaCount > 0 ? "С переходами" : "Без переходов", "pending" => "Ожидает", "excluded" => "Исключена DO", "no_common_layer" => "Нет общего слоя", "limit" => "Лимит поиска", "invalid" => "Ошибка данных", "escape_blocked" => "Нет выхода из площадки", _ => "Путь не найден" };
}
public sealed record RoutingOrderEvent(string Kind, int Completed, int Total, string? Net, string Message, NetRouteEstimate? Result = null);
public sealed record RoutingOrderResult(double SearchStepMm, NetRouteEstimate[] Nets, bool Cancelled, double ElapsedMs);

public sealed class RoutingOrderCalculator
{
    public static void ValidateOptions(RoutingOrderOptions o)
    {
        if (!double.IsFinite(o.SearchStepMm) || o.SearchStepMm < .005 || o.SearchStepMm > 2) throw new ArgumentException("Шаг поиска: от 0,005 до 2 мм.");
        if (o.MaxExpandedNodes < 100 || o.MaxExpandedNodes > 5000000 || o.MaxNetMilliseconds < 100 || o.MaxNetMilliseconds > 600000) throw new ArgumentException("Некорректные лимиты поиска.");
        if (!double.IsFinite(o.PadExitMm) || o.PadExitMm < .05 || o.PadExitMm > 5 || !double.IsFinite(o.MinStraightMm) || o.MinStraightMm < .05 || o.MinStraightMm > 5) throw new ArgumentException("Выход из площадки и минимальный прямой участок: 0,05–5 мм.");
        if (!double.IsFinite(o.BendPenaltyMm) || o.BendPenaltyMm < 0 || o.BendPenaltyMm > 10 || !double.IsFinite(o.ViaPenaltyMm) || o.ViaPenaltyMm <= 0 || o.ViaPenaltyMm > 1000 || o.RefinementPasses < 0 || o.RefinementPasses > 3) throw new ArgumentException("Некорректные параметры оптимизации.");
    }
    public RoutingOrderResult Calculate(Board board, RoutingOrderOptions options, IProgress<RoutingOrderEvent>? progress = null, CancellationToken cancellationToken = default, IReadOnlySet<string>? netNames = null)
        => Calculate(board, options, progress, cancellationToken, netNames, 1, null);

    internal RoutingOrderResult Calculate(Board board, RoutingOrderOptions options, IProgress<RoutingOrderEvent>? progress,
        CancellationToken cancellationToken, IReadOnlySet<string>? netNames, int maxCycles, int? previousCycles)
    {
        ValidateOptions(options); RoutingRules.Validate(board); var rules = RoutingRules.Resolve(board); var watch = Stopwatch.StartNew();
        double step = RoutingPasses.EffectiveStep(options.SearchStepMm, RoutingPaths.Grid(board, "wire"));
        var layers = board.Layers.Where(l => l.Type == "signal").ToArray();
        var spaces = layers.Select(l => new RoutingSpace(board, l.Name, rules)).ToArray(); var viaEngine = new RoutingVias(board, rules);
        var knownPins = board.Components.SelectMany(c => c.Pads.Select(p => c.Reference + "-" + p.Id)).ToHashSet();
        var results = new List<NetRouteEstimate>();
        var nets = board.Nets.Where(n => netNames == null || netNames.Contains(n.Name)).ToArray();
        progress?.Report(new("started", 0, board.Nets.Count, null, $"Этап 1. Шаг {step:G6} мм; прямой выход {options.PadExitMm:G} мм; углы 45°; переходы — после попыток без них."));
        try
        {
            foreach (var net in nets)
            {
                cancellationToken.ThrowIfCancellationRequested(); var netWatch = Stopwatch.StartNew(); var rule = rules[net.Name];
                progress?.Report(new("net_started", results.Count, board.Nets.Count, net.Name, "Расчёт " + net.Name));
                NetRouteEstimate Row(string status, string reason, TrialRoute? route = null, RoutingAttempt[]? attempts = null, int cycles = 0) =>
                    new(net.Name, net.Pins.Length, status,
                        route == null ? null : RoutingPaths.UnionLength(route.Wires),
                        route == null ? null : string.Join(" + ", route.Wires.Select(w => w.Layer).Distinct()),
                        reason, route?.Wires ?? [], rule.Width, rule.Clearance,
                        attempts?.Sum(a => a.ExpandedNodes) ?? 0, netWatch.Elapsed.TotalMilliseconds)
                    {
                        Vias = route?.Vias ?? [],
                        Attempts = attempts ?? [],
                        RoutingAttempts = previousCycles.HasValue ? previousCycles.Value + cycles : 0
                    };
                NetRouteEstimate Estimate()
                {
                    if (board.Commands.ExcludedNets.Contains(net.Name)) return Row("excluded", "Цепь исключена командой unselect net.");
                    if (net.Pins.Any(p => !knownPins.Contains(p))) return Row("invalid", "Не найдены площадки цепи.");
                    if (net.Pins.Length < 2) return Row("routed", "", new([], []));
                    var connectivity = new ManualConnectivity(board, net.Name, [], []);
                    if (!connectivity.HasAllPins) return Row("escape_blocked", "Нет геометрии площадок: " +
                        string.Join(", ", net.Pins.Except(connectivity.PinGroups.SelectMany(g => g))));
                    if (connectivity.PinsConnected) return Row("routed", "Выводы уже соединены медью платы.", new([], []));

                    int terminals = connectivity.PinGroupCount;
                    var ports = RoutingPaths.Ports(board, net.Name, net.Pins, layers, spaces, rule, options.PadExitMm)
                        .Select(p => p with { Terminal = connectivity.GroupForPin(p.Pin) })
                        .Concat(RoutingPaths.CopperPorts(net.Name, connectivity, terminals, layers, spaces, rule, cancellationToken))
                        .Distinct().ToArray();
                    var groupsWithPorts = ports.Select(p => p.Terminal).ToHashSet();
                    var blocked = connectivity.PinGroups.Take(terminals).Where((_, i) => !groupsWithPorts.Contains(i)).SelectMany(g => g).ToArray();
                    if (blocked.Length > 0) return Row("escape_blocked", "Нет допустимого выхода для группы: " + string.Join(", ", blocked));
                    var search = RoutingPasses.Run(board, net.Name, rule, layers, spaces, ports, terminals, viaEngine, options,
                        netWatch, cancellationToken, maxCycles, previousCycles ?? 0,
                        message => progress?.Report(new("attempt", results.Count, board.Nets.Count, net.Name, message)));
                    return Row(search.Status, search.Reason, search.Route, search.Attempts, search.Cycles);
                }
                var result = Estimate();
                results.Add(result);
                progress?.Report(new("net_completed", results.Count, board.Nets.Count, net.Name, result.Status == "routed" ? $"{net.Name}: {result.LengthMm:F3} мм; переходов {result.ViaCount}; {result.Layer}" : $"{net.Name}: {result.StatusText}. {result.Reason}", result));
            }
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested) { return new(step, Sort(results), true, watch.Elapsed.TotalMilliseconds); }
        return new(step, Sort(results), false, watch.Elapsed.TotalMilliseconds);
    }
    public static NetRouteEstimate[] Sort(IEnumerable<NetRouteEstimate> results)
    {
        var rows = results.OrderBy(r => r.Status == "routed" ? 0 : 1).ThenBy(r => r.LengthMm ?? double.PositiveInfinity).ThenBy(r => r.Net, StringComparer.Ordinal).ToArray();
        int order = 0; foreach (var row in rows) row.Order = row.Status == "routed" ? ++order : null; return rows;
    }
}
