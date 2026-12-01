using System.Globalization;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Windows;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public sealed record RoutingLogEntry(int Sequence, DateTimeOffset Time, string Message);

public partial class MainWindow
{
    private RoutingReportWindow? reportWindow;
    private CancellationTokenSource? routingCancellation;
    private readonly List<NetRouteEstimate> routingRows = [];
    private readonly List<RoutingLogEntry> routingLog = [];
    private string routingState = "idle", routingMessage = "Готов к расчёту";
    private string? routingId, currentRoutingNet;
    private RoutingOrderOptions? routingOptions;
    private RoutingOrderOptions configuredRoutingOptions = new();
    private RoutingOrderResult? routingResult;
    private SequentialRoutingResult? sequentialResult;
    private SequentialRoutingRules? sequentialPolicy;
    private Board? routingBase;
    private int routingStage = 1;
    private DateTimeOffset? routingStarted, routingFinished;
    private bool RoutingBusy => routingState is "running" or "cancelling" or "awaiting_help" or "manual" or "manual_search";

    private void RequireRoutingIdle()
    {
        if (boardEdit != null) throw new InvalidOperationException("Сначала примените или отмените правку платы.");
        if (RoutingBusy) throw new InvalidOperationException("Сначала остановите расчёт трассировки.");
    }
    private void ResetRouting()
    {
        CloseManual();
        parkedManualDrafts.Clear();
        routingCancellation?.Dispose(); routingCancellation = null;
        routingState = "idle"; routingMessage = "Готов к расчёту"; routingId = null; currentRoutingNet = null;
        routingStarted = routingFinished = null; routingResult = null; routingOptions = null;
        sequentialResult = null; sequentialPolicy = null; routingBase = null; routingStage = 1;
        routingRows.Clear(); routingLog.Clear(); ShowRoute(null); RefreshRouting();
    }
    private void LogRouting(string message) => routingLog.Add(new(routingLog.Count + 1, DateTimeOffset.Now, message));
    private object RoutingStatus() => new
    {
        jobId = routingId,
        stage = routingStage,
        state = routingState,
        message = routingMessage,
        completed = routingRows.Count(r => r.Status != "pending"),
        total = board?.Nets.Count ?? 0,
        currentNet = currentRoutingNet,
        requiresHelp = routingState is "awaiting_help" or "manual" or "manual_search",
        manual = manualSession == null ? null : new { sessionId = manualSession.Id, revision = manualSession.Revision, net = manualSession.Net, canCommit = manualCheck?.CanCommit ?? false },
        routed = routingRows.Count(r => r.Status == "routed"),
        withVias = routingRows.Count(r => r.ViaCount > 0),
        excluded = routingRows.Count(r => r.Status == "excluded"),
        unresolved = routingRows.Count(r => r.Status is not "routed" and not "excluded" and not "pending"),
        pending = routingRows.Count(r => r.Status == "pending"),
        options = routingOptions,
        policy = sequentialPolicy,
        actualSearchStepMm = routingResult?.SearchStepMm,
        started = routingStarted,
        finished = routingFinished,
        elapsedMs = (routingStage == 2 ? sequentialResult?.ElapsedMs : routingResult?.ElapsedMs) ?? (routingStarted is { } s ? ((routingFinished ?? DateTimeOffset.Now) - s).TotalMilliseconds : 0),
        committed = routingRows.Any(r => r.Committed),
        orderFinal = routingResult is { Cancelled: false },
        readyForStage2 = routingResult is { Cancelled: false } && !RoutingBusy
    };
    private static object RouteData(NetRouteEstimate r, bool includePaths) => new
    {
        r.Order,
        r.Net,
        r.Pins,
        r.Status,
        r.LengthMm,
        r.Layer,
        r.Reason,
        r.Width,
        r.Clearance,
        r.ExpandedNodes,
        r.ElapsedMs,
        paths = includePaths ? r.Paths : null,
        vias = r.ViaCount,
        viaGeometry = includePaths ? r.Vias : null,
        r.Attempts,
        r.RoutingAttempts,
        r.Committed,
        r.EstimatedLengthMm
    };
    private NetRouteEstimate[] ReportRows() => routingStage == 2 ? routingRows.ToArray() : RoutingOrderCalculator.Sort(routingRows);
    private void RefreshRouting()
    {
        RouteButton.Content = RoutingBusy ? "Остановить" : "Рассчитать порядок";
        RouteButton.IsEnabled = board != null && routingState != "cancelling";
        RouteButton.ToolTip = routingBase == null ? "Этап 1" : "Пересчёт порядка удалит дорожки этапа 2 из рабочей платы";
        PlaceRoutesButton.Content = routingState is "awaiting_help" or "manual" ? "Ручная помощь…" : routingStage == 2 && RoutingBusy ? "Остановить прокладку" : routingStage == 2 ? "Продолжить прокладку" : "Проложить трассы";
        PlaceRoutesButton.IsEnabled = routingState != "cancelling" && (routingStage == 2 && RoutingBusy || !RoutingBusy && routingResult is { Cancelled: false } && (routingStage != 2 || routingRows.Any(r => !r.Committed && r.Status != "excluded")));
        EditRulesButton.IsEnabled = board != null && !RoutingBusy;
        SearchStepBox.IsEnabled = !RoutingBusy;
        PadExitBox.IsEnabled = MinStraightBox.IsEnabled = AllowViasToggle.IsEnabled = NodeLimitBox.IsEnabled = !RoutingBusy;
        RoutingProgressBar.Maximum = Math.Max(1, board?.Nets.Count ?? 1);
        RoutingProgressBar.Value = routingRows.Count(r => r.Status != "pending");
        RoutingStatusText.Text = routingMessage;
        reportWindow?.Refresh(routingMessage, routingRows, routingLog, RoutingBusy, routingStage);
    }
    private void RouteClick(object sender, RoutedEventArgs e)
    {
        if (RoutingBusy) { CancelRouting(); return; }
        try { StartRouting(ReadRoutingControls()); }
        catch (Exception ex) { MessageBox.Show(this, ex.Message, "Трассировка", MessageBoxButton.OK, MessageBoxImage.Warning); }
    }
    private RoutingOrderOptions ReadRoutingControls(JsonElement args = default) =>
        ReadRoutingOptions(args, configuredRoutingOptions, fromControls: true);

    private RoutingOrderOptions ReadRoutingOptions(JsonElement args, RoutingOrderOptions fallback, bool fromControls)
    {
        JsonElement Value(string key) => args.ValueKind == JsonValueKind.Object && args.TryGetProperty(key, out var property) ? property : default;
        double Number(string key, double initial, string? control = null)
        {
            var value = Value(key);
            if (value.ValueKind != JsonValueKind.Undefined) return value.GetDouble();
            return fromControls && control != null ? Numbers.Read(control) : initial;
        }
        int Integer(string key, int initial, string? control = null)
        {
            var value = Value(key);
            if (value.ValueKind != JsonValueKind.Undefined) return value.GetInt32();
            return fromControls && control != null ? checked((int)Numbers.Read(control)) : initial;
        }
        var allowVias = Value("allowVias");
        return new(
            Number("searchStepMm", fallback.SearchStepMm, SearchStepBox.Text),
            Integer("maxExpandedNodes", fallback.MaxExpandedNodes, NodeLimitBox.Text),
            Integer("maxNetMilliseconds", fallback.MaxNetMilliseconds),
            Number("padExitMm", fallback.PadExitMm, PadExitBox.Text),
            Number("minStraightMm", fallback.MinStraightMm, MinStraightBox.Text),
            Number("bendPenaltyMm", fallback.BendPenaltyMm),
            allowVias.ValueKind != JsonValueKind.Undefined ? allowVias.GetBoolean() : fromControls ? AllowViasToggle.IsChecked == true : fallback.AllowVias,
            Number("viaPenaltyMm", fallback.ViaPenaltyMm),
            Integer("refinementPasses", fallback.RefinementPasses));
    }
    private void SetRoutingControls(RoutingOrderOptions options)
    {
        configuredRoutingOptions = options;
        SearchStepBox.Text = options.SearchStepMm.ToString(CultureInfo.CurrentCulture);
        PadExitBox.Text = options.PadExitMm.ToString(CultureInfo.CurrentCulture);
        MinStraightBox.Text = options.MinStraightMm.ToString(CultureInfo.CurrentCulture);
        NodeLimitBox.Text = options.MaxExpandedNodes.ToString(CultureInfo.CurrentCulture);
        AllowViasToggle.IsChecked = options.AllowVias;
    }
    private RoutingOrderOptions ConfigureRouting(JsonElement args)
    {
        RequireRoutingIdle();
        if (rulesEditor != null || loadGate.CurrentCount == 0)
            throw new InvalidOperationException("Закройте редактор правил и дождитесь загрузки платы.");
        var options = ReadRoutingControls(args);
        RoutingOrderCalculator.ValidateOptions(options);
        SetRoutingControls(options);
        return options;
    }
    private void StartRouting(RoutingOrderOptions options)
    {
        RequireRoutingIdle();
        if (loadGate.CurrentCount == 0) throw new InvalidOperationException("Дождитесь загрузки платы.");
        if (board == null) throw new InvalidOperationException("Откройте плату.");
        if (rulesEditor != null) throw new InvalidOperationException("Закройте редактор правил перед расчётом.");
        RoutingOrderCalculator.ValidateOptions(options);
        // Reject unsupported constraints before launching a job, preserving the previous report.
        RoutingRules.Validate(board); RoutingRules.Resolve(board);
        if (routingBase != null) SetWorkingBoard(routingBase);
        ResetRouting(); routingOptions = options; routingId = Guid.NewGuid().ToString("N");
        routingCancellation = CancellationTokenSource.CreateLinkedTokenSource(closing.Token);
        routingState = "running"; routingStarted = DateTimeOffset.Now; routingMessage = "Начало расчёта…";
        SetRoutingControls(options);
        LogRouting($"{board.Name} · Этап 1 · {board.Nets.Count} цепей");
        LogRouting($"Ширина и зазоры: DSN + DO. Прямой выход {options.PadExitMm:G} мм; участок между поворотами ≥ {options.MinStraightMm:G} мм. Лимит: {options.MaxExpandedNodes} узлов на попытку / {options.MaxNetMilliseconds / 1000d:G} с на цепь.");
        RefreshRouting(); ShowRoutingReport();
        var progress = new Progress<RoutingOrderEvent>(ev =>
        {
            if (closing.IsCancellationRequested) return;
            currentRoutingNet = ev.Net;
            routingMessage = ev.Kind == "started" ? ev.Message : $"{ev.Completed} / {ev.Total} · {ev.Net}";
            if (ev.Kind == "net_started") ShowRoute(null);
            if (ev.Result is { } row) routingRows.Add(row);
            if (ev.Kind != "net_started") LogRouting(ev.Message);
            RefreshRouting();
        });
        _ = RunRoutingAsync(board, options, progress, routingCancellation.Token);
    }
    private void PlaceRoutesClick(object sender, RoutedEventArgs e)
    {
        if (routingState is "awaiting_help" or "manual") { ShowManualWindow(); return; }
        if (RoutingBusy) { CancelRouting(); return; }
        try { StartSequential(ReadRoutingControls()); }
        catch (Exception ex) { MessageBox.Show(this, ex.Message, "Трассировка", MessageBoxButton.OK, MessageBoxImage.Warning); }
    }
    private void SetWorkingBoard(Board value)
    {
        board = value; Canvas.Board = value;
        foreach (var canvas in layerCanvases) canvas.Board = value;
        RefreshRules(); revision++; Redraw();
        ContactBoardChanged();
    }
    private void StartSequential(RoutingOrderOptions? options = null)
    {
        RequireRoutingIdle();
        if (loadGate.CurrentCount == 0) throw new InvalidOperationException("Дождитесь загрузки платы.");
        if (board == null || routingResult == null || routingResult.Cancelled) throw new InvalidOperationException("Сначала завершите этап 1 — расчёт порядка цепей.");
        if (rulesEditor != null) throw new InvalidOperationException("Закройте редактор правил перед прокладкой.");
        options ??= routingOptions ?? new();
        RoutingOrderCalculator.ValidateOptions(options); RoutingRules.Validate(board); board.Commands.Routing.Validate();
        var queue = SequentialRouter.Queue(board, routingResult);
        bool resume = routingStage == 2;
        if (resume && !routingRows.Any(r => !r.Committed && r.Status != "excluded")) throw new InvalidOperationException("Все разрешённые цепи уже проложены.");
        var previous = resume ? routingRows.ToArray() : null;
        routingBase ??= RoutingCopper.Copy(board);
        if (!resume) { routingRows.Clear(); routingRows.AddRange(queue); }
        routingStage = 2; routingOptions = options; sequentialPolicy = board.Commands.Routing; sequentialResult = null;
        SetRoutingControls(options);
        routingId = Guid.NewGuid().ToString("N"); routingStarted = DateTimeOffset.Now; routingFinished = null;
        routingCancellation?.Dispose(); routingCancellation = CancellationTokenSource.CreateLinkedTokenSource(closing.Token);
        routingState = "running"; routingMessage = resume ? "Продолжение прокладки…" : "Начало прокладки…";
        LogRouting($"Этап 2 · Попыток на цепь: {sequentialPolicy.AttemptsPerNet}; при неудаче: {(sequentialPolicy.OnFailure == "stop" ? "остановиться" : "продолжить")}. Уже проложено: {routingRows.Count(r => r.Committed)}.");
        ShowRoute(null); RefreshRouting(); ShowRoutingReport();
        var source = RoutingCopper.Copy(board);
        var progress = new Progress<RoutingOrderEvent>(ev =>
        {
            if (closing.IsCancellationRequested) return;
            currentRoutingNet = ev.Net; routingMessage = ev.Message;
            if (ev.Result is { } row)
            {
                int index = routingRows.FindIndex(r => r.Net == row.Net);
                if (row.Committed && !routingRows[index].Committed) RoutingCopper.Commit(board!, row);
                routingRows[index] = row; RefreshRules(); revision++; Redraw();
            }
            LogRouting(ev.Message); RefreshRouting();
        });
        _ = RunSequentialAsync(source, routingResult, options, sequentialPolicy, previous, progress, routingCancellation.Token);
    }
    private async Task RunSequentialAsync(Board source, RoutingOrderResult order, RoutingOrderOptions options, SequentialRoutingRules policy,
        NetRouteEstimate[]? previous, IProgress<RoutingOrderEvent> progress, CancellationToken token)
    {
        try
        {
            var result = await Task.Run(() => new SequentialRouter().Route(source, order, options, policy, progress, token, previous));
            // Reconcile once at completion; callbacks keep the viewport current during the run.
            var finalBoard = RoutingCopper.Copy(source);
            var existing = (previous ?? []).Where(r => r.Committed).Select(r => r.Net).ToHashSet();
            foreach (var row in result.Nets.Where(r => r.Committed && !existing.Contains(r.Net))) RoutingCopper.Commit(finalBoard, row);
            SetWorkingBoard(finalBoard); sequentialResult = result; routingRows.Clear(); routingRows.AddRange(result.Nets);
            routingState = result.Cancelled ? "cancelled" : result.HelpNet != null ? "awaiting_help" : result.StoppedOnFailure ? "stopped" : "completed";
            int good = result.Nets.Count(r => r.Committed), failed = result.Nets.Count(r => r.Status is not "routed" and not "pending" and not "excluded"), pending = result.Nets.Count(r => r.Status == "pending");
            routingMessage = $"{(result.Cancelled || result.StoppedOnFailure ? "Остановлено" : "Завершено")}: {good} проложено, {failed} не удалось, {pending} ожидает";
            LogRouting(routingMessage); LogRouting("Проложенные дорожки сохранены в рабочей плате. Исходные DSN/DO не изменены.");
            if (result.HelpNet != null) RequestManualHelp(result.HelpNet);
        }
        catch (Exception ex) { routingState = "failed"; routingMessage = ex.Message; LogRouting("Ошибка: " + ex.Message); }
        finally
        {
            if (routingState != "awaiting_help") { routingFinished = DateTimeOffset.Now; currentRoutingNet = null; ShowRoute(null); }
            RefreshRouting();
        }
    }
    private async Task RunRoutingAsync(Board source, RoutingOrderOptions options, IProgress<RoutingOrderEvent> progress, CancellationToken token)
    {
        try
        {
            var result = await Task.Run(() => new RoutingOrderCalculator().Calculate(source, options, progress, token));
            routingResult = result; routingRows.Clear(); routingRows.AddRange(result.Nets);
            routingState = result.Cancelled ? "cancelled" : "completed";
            int good = result.Nets.Count(r => r.Status == "routed"), excluded = result.Nets.Count(r => r.Status == "excluded");
            routingMessage = $"{(result.Cancelled ? "Остановлено" : "Завершено")}: {good} рассчитано, {result.Nets.Length - good - excluded} без результата, {excluded} исключено";
            LogRouting(routingMessage);
            LogRouting("Порядок: от коротких к длинным. Пробные дорожки удалены; исходная плата не изменена.");
        }
        catch (Exception ex)
        {
            routingState = "failed"; routingMessage = ex.Message; LogRouting("Ошибка: " + ex.Message);
        }
        finally
        {
            routingFinished = DateTimeOffset.Now; currentRoutingNet = null;
            ShowRoute(null); RefreshRouting();
        }
    }
    private void CancelRouting()
    {
        if (routingState is "awaiting_help" or "manual") { FinishManual(); return; }
        if (routingState == "manual_search") { manualSearchCancellation?.Cancel(); return; }
        if (!RoutingBusy) return;
        routingState = "cancelling"; routingMessage = "Остановка…"; routingCancellation?.Cancel(); RefreshRouting();
    }
    private void ReportClick(object sender, RoutedEventArgs e) => ShowRoutingReport();
    private void ShowRoutingReport()
    {
        if (reportWindow == null)
        {
            reportWindow = new RoutingReportWindow(ShowRoute, CancelRouting, ExportRoutingReport) { Owner = this };
            reportWindow.Closed += (_, _) => { reportWindow = null; ShowRoute(null); };
            RefreshRouting(); reportWindow.Show();
        }
        else { reportWindow.Show(); reportWindow.Activate(); }
    }
    private void ShowRoute(NetRouteEstimate? row)
    {
        reportWindow?.SelectRoute(row?.Net);
        if (manualSession != null) return;
        var paths = row?.Paths ?? [];
        Canvas.PreviewPaths = paths;
        Canvas.PreviewVias = row?.Vias ?? [];
        Canvas.PreviewCommitted = row?.Committed == true;
        foreach (var canvas in layerCanvases) { canvas.PreviewPaths = paths; canvas.PreviewVias = Canvas.PreviewVias; canvas.PreviewCommitted = Canvas.PreviewCommitted; }
        if (paths.Length > 0)
        {
            foreach (var layer in paths.Select(p => p.Layer)) view.VisibleLayers.Add(layer); SyncLayerChecks();
            view.SelectedNet = row!.Net; view.SelectedComponent = null; RefreshLists(); RefreshInspector();
            Canvas.Fit(Bounds2.From(paths.SelectMany(p => p.Points)).Inflate(5));
        }
        revision++; Redraw();
    }
    private string ExportRoutingReport(string path)
    {
        if (boardEdit != null) throw new InvalidOperationException("Сначала примените или отмените правку платы.");
        if (routingId == null) throw new InvalidOperationException("Сначала выполните расчёт.");
        path = Path.GetFullPath(path);
        var rows = ReportRows();
        string extension = Path.GetExtension(path).ToLowerInvariant();
        string content;
        if (extension == ".json") content = JsonSerializer.Serialize(new { board = board?.Name, dsnPath = board?.DsnPath, doPath = board?.DoPath, dsnHash = TextHash(board!.SourceText), doHash = TextHash(board.Commands.SourceText), workspaceBase = BoardEditing.Snapshot(routingBase ?? board), stage1Order = routingResult, status = RoutingStatus(), nets = rows, log = routingLog, manualDraft = manualSession?.Draft, parkedDrafts = parkedManualDrafts.Values.ToArray() }, new JsonSerializerOptions(Bridge.Json) { WriteIndented = true });
        else if (extension == ".csv")
        {
            // Quote every field and neutralise spreadsheet formula prefixes in arbitrary net names.
            static string Cell(string? s) { s ??= ""; if (s.Length > 0 && "=+-@\t\r".Contains(s[0])) s = "'" + s; return "\"" + s.Replace("\"", "\"\"") + "\""; }
            content = "Порядок;Цепь;Выводы;Длина, мм;Слой;Переходы;Попытки;Проложена;Статус;Причина\r\n" + string.Join("\r\n", rows.Select(r => string.Join(';', new[] { r.Order?.ToString(), r.Net, r.Pins.ToString(), r.LengthMm?.ToString("G17", CultureInfo.InvariantCulture), r.Layer, r.ViaCount.ToString(), r.RoutingAttempts.ToString(), r.Committed ? "Да" : "Нет", r.StatusText, r.Reason }.Select(Cell)))) + "\r\n";
        }
        else throw new ArgumentException("Формат отчёта: .json или .csv.");
        SaveOutput(path, temporary => File.WriteAllText(temporary, content, new UTF8Encoding(true)));
        return path;
    }
    private void ApplyRules(Board saved)
    {
        // Search grids and retry policy do not remove applied copper. In particular,
        // refining the via grid must leave a stopped routing queue resumable.
        static string GeometryRules(string text) => string.Join('\n', text.Split('\n').Select(l => l.Trim()).Where(l => l.Length > 0 && !l.StartsWith('#') && !l.StartsWith("grid ", StringComparison.OrdinalIgnoreCase)));
        if (board != null && GeometryRules(board.Commands.SourceText) == GeometryRules(saved.Commands.SourceText))
        {
            board.Commands = saved.Commands; board.DoPath = saved.DoPath;
            if (routingBase != null) { routingBase.Commands = saved.Commands; routingBase.DoPath = saved.DoPath; }
            RefreshRules(); RefreshRouting(); revision++; ContactBoardChanged(); return;
        }
        // Other rule changes invalidate estimates, not the user's applied work.
        // Keep all copper as the new baseline; subsequent checks report conflicts.
        if (board != null) saved = BoardEditing.Restore(saved, BoardEditing.Snapshot(board));
        ResetRouting(); board = saved; Canvas.Board = saved;
        foreach (var canvas in layerCanvases) canvas.Board = saved;
        RefreshRules(); RefreshInspector(); RefreshLists(); revision++; Redraw(); RefreshRouting();
        ContactBoardChanged();
        StatusText.Text = "Правила сохранены: " + Path.GetFileName(saved.DoPath);
    }
}
