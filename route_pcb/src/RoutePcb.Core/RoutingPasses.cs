using System.Diagnostics;

namespace RoutePcb.Core;

internal static class RoutingPasses
{
    private readonly record struct Pass(double Step, int Layer, bool WithVias, double Weight);
    public sealed record Result(TrialRoute? Route, string Status, string Reason, RoutingAttempt[] Attempts, int Cycles);

    public static double EffectiveStep(double requested, double wireGrid)
    {
        double step = Math.Max(.005, requested);
        return wireGrid > 0 ? Math.Max(wireGrid, Math.Ceiling(step / wireGrid - 1e-10) * wireGrid) : step;
    }

    private static int[] WithoutVias(EscapePort[] ports, int terminals, int layerCount)
    {
        var groupsByLayer = ports.GroupBy(p => p.Layer).ToDictionary(g => g.Key, g => g.Select(p => p.Terminal).Distinct().ToArray());
        var common = Enumerable.Range(0, layerCount)
            .Where(l => groupsByLayer.TryGetValue(l, out var groups) && groups.Length == terminals).ToArray();
        if (common.Length != 0) return common;

        // Existing copper can bridge layers without placing a new via.
        var layersByGroup = ports.GroupBy(p => p.Terminal).ToDictionary(g => g.Key, g => g.Select(p => p.Layer).Distinct().ToArray());
        var seen = new HashSet<int> { 0 }; var visitedLayers = new HashSet<int>();
        var remaining = new Queue<int>(seen);
        while (remaining.TryDequeue(out int group))
            foreach (int layer in layersByGroup[group])
                if (visitedLayers.Add(layer))
                    foreach (int neighbor in groupsByLayer[layer])
                        if (seen.Add(neighbor)) remaining.Enqueue(neighbor);
        return seen.Count == terminals ? [-1] : [];
    }

    public static Result Run(Board board, string net, NetRoutingRules rule, Layer[] layers, RoutingSpace[] spaces,
        EscapePort[] ports, int terminals, RoutingVias viaEngine, RoutingOrderOptions options, Stopwatch watch,
        CancellationToken token, int maxCycles = 1, int previousCycles = 0, Action<string>? progress = null, bool includeUnpinnedCopper = false, int? maxConnections = null, bool startGroupOnly = false)
    {
        int searchTerminals = terminals;
        var accessible = ports.Select(p => p.Terminal).Distinct().Order().ToArray();
        if (maxConnections.HasValue && accessible.Length >= 2 && accessible.Length < terminals)
        {
            // One trapped pad must not prevent useful checked progress elsewhere.
            // Keep the original group count for the independent connectivity check.
            var indexes = accessible.Select((group, index) => (group, index)).ToDictionary(v => v.group, v => v.index);
            ports = ports.Select(p => p with { Terminal = indexes[p.Terminal] }).ToArray();
            searchTerminals = accessible.Length;
        }
        if (ports.Select(p => p.Terminal).Distinct().Count() != searchTerminals)
            return new(null, "escape_blocked", "У одной из групп меди нет допустимого выхода.", [], 0);
        var withoutVias = WithoutVias(ports, searchTerminals, layers.Length);
        var styles = options.AllowVias && layers.Length > 1 ? viaEngine.Allowed(net) : [];
        bool canVia = styles.Length > 0;
        if (withoutVias.Length == 0 && !canVia)
            return new(null, "no_common_layer", "Нет общего сигнального пути и разрешённого поддерживаемого перехода.", [], 0);

        double wireGrid = RoutingPaths.Grid(board, "wire");
        var exhausted = new HashSet<Pass>();
        var attempts = new List<RoutingAttempt>();
        string failure = "На проверенных сетках допустимый путь не найден.";
        int cycles = 0;
        for (int cycle = 0; cycle < maxCycles; cycle++)
        {
            token.ThrowIfCancellationRequested();
            double scale = Math.Pow(2, cycle);
            var steps = Enumerable.Range(0, options.RefinementPasses + 1)
                .Select(i => EffectiveStep(options.SearchStepMm / (scale * Math.Pow(2, i)), wireGrid)).Distinct().ToArray();
            var plan = steps.SelectMany((step, i) => withoutVias.Select(l => new Pass(step, l, false, i == 0 ? 1 : 1.15)))
                .Concat(canVia ? steps.Select(step => new Pass(step, -1, true, 2)) : [])
                .Where(p => !exhausted.Contains(p)).ToArray();
            if (plan.Length == 0) continue;
            double elapsed = watch.Elapsed.TotalMilliseconds;
            double remaining = options.MaxNetMilliseconds - elapsed;
            if (remaining <= 0) return new(null, "limit", "Лимит времени цепи. Отсутствие пути не доказано.", attempts.ToArray(), cycles);

            double cycleTime = remaining / (maxCycles - cycle);
            int noViaLeft = plan.Count(p => !p.WithVias), viaLeft = plan.Length - noViaLeft;
            double noViaDeadline = elapsed + cycleTime * (viaLeft > 0 ? .35 : 1);
            double viaDeadline = elapsed + cycleTime;
            var retry = options with { MaxExpandedNodes = (int)Math.Min(5000000, options.MaxExpandedNodes * scale) };
            int attemptCycle = previousCycles + ++cycles;
            TrialRoute? best = null;
            RoutingAttempt? bestAttempt = null;
            double bestLength = double.PositiveInfinity;
            foreach (var pass in plan)
            {
                if (bestAttempt != null && (bestAttempt.WithVias != pass.WithVias || bestAttempt.SearchStepMm != pass.Step)) break;
                token.ThrowIfCancellationRequested();
                string? layer = pass.Layer < 0 ? null : layers[pass.Layer].Name;
                string mode = pass.WithVias ? "с переходами" : "без переходов";
                progress?.Invoke($"{net}: цикл {attemptCycle}, {mode}, шаг {pass.Step:G6} мм{(layer == null ? "" : ", " + layer)}.");
                token.ThrowIfCancellationRequested();
                double time = pass.WithVias ? (viaDeadline - watch.Elapsed.TotalMilliseconds) / viaLeft--
                    : (noViaDeadline - watch.Elapsed.TotalMilliseconds) / noViaLeft--;
                if (time <= 0)
                {
                    attempts.Add(new(pass.Step, pass.WithVias, "limit", 0, 0, "Время попытки исчерпано.")
                    { Cycle = attemptCycle, HeuristicWeight = pass.Weight, Layer = layer, LimitReached = true });
                    continue;
                }
                var availablePorts = pass.Layer < 0 ? ports : ports.Where(p => p.Layer == pass.Layer).ToArray();
                var attemptWatch = Stopwatch.StartNew();
                var search = new RoutingSearch(board, net, rule, layers, spaces, availablePorts, pass.Step, retry, viaEngine, styles, pass.WithVias, time, token, pass.Weight);
                var route = search.Route(searchTerminals, maxConnections, startGroupOnly);
                failure = search.LimitReason ?? search.Failure;
                if (route != null)
                {
                    var connectivity = new ManualConnectivity(board, net, route.Wires, route.Vias);
                    bool connected = includeUnpinnedCopper ? connectivity.Connected : connectivity.PinsConnected;
                    bool progressMade = maxConnections.HasValue && (includeUnpinnedCopper ? connectivity.GroupCount : connectivity.PinGroupCount) < terminals;
                    if (!connected && !progressMade)
                    {
                        route = null;
                        failure = "Геометрия найденного маршрута не соединила все требуемые группы меди.";
                    }
                }
                string status = route != null ? "routed" : search.LimitReason == null ? "unreachable" : "limit";
                var attempt = new RoutingAttempt(pass.Step, pass.WithVias, status, search.Expanded, attemptWatch.Elapsed.TotalMilliseconds,
                    status == "routed" && search.LimitReason == null ? "" : failure)
                { Cycle = attemptCycle, HeuristicWeight = pass.Weight, Layer = layer, LimitReached = search.LimitReason != null };
                attempts.Add(attempt);
                if (status == "unreachable") exhausted.Add(pass);
                if (route == null) continue;
                double length = RoutingPaths.UnionLength(route.Wires);
                if (length >= bestLength) continue;
                best = route;
                bestAttempt = attempt;
                bestLength = length;
            }
            if (best != null)
            {
                string reason = bestAttempt!.LimitReached ? bestAttempt.Reason + " Сохранён проверенный маршрут."
                    : best.Vias.Length > 0 && attempts.Any(a => !a.WithVias && a.LimitReached)
                        ? "Поиск без переходов достиг лимита, найден проверенный маршрут с via." : "";
                return new(best, "routed", reason, attempts.ToArray(), cycles);
            }
        }
        if (attempts.LastOrDefault(a => a.LimitReached) is { } limit)
            return new(null, "limit", limit.Reason + " Отсутствие пути не доказано.", attempts.ToArray(), cycles);
        return new(null, "unreachable", failure, attempts.ToArray(), cycles);
    }
}
