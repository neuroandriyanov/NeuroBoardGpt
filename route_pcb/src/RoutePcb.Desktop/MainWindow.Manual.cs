using System.Text.Json;
using System.Windows;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public partial class MainWindow
{
    private ManualRoutingWindow? manualWindow;
    private ManualRouteSession? manualSession;
    private ManualCheck? manualCheck;
    private readonly Dictionary<string, ManualDraft> parkedManualDrafts = [];
    private Board? manualOriginalBoard;
    private CancellationTokenSource? manualSearchCancellation;
    private string? manualPath, manualVia;
    private int? manualNode;
    private Point2? manualDragStart;
    private bool finishAfterManualSearch;
    private string? manualSearchError;

    private void RequestManualHelp(string net)
    {
        currentRoutingNet = net; routingState = "awaiting_help"; routingFinished = null;
        routingMessage = net + " · Требуется помощь в прокладке маршрута";
        LogRouting(routingMessage); SelectNet(net); ViewTabs.SelectedIndex = 0;
        var pads = board!.Components.SelectMany(c => c.Pads).Where(p => p.Net == net).Select(p => p.Position).ToArray();
        if (pads.Length > 0) Canvas.Fit(Bounds2.From(pads).Inflate(4));
        ShowManualWindow();
    }
    private void ShowManualWindow()
    {
        reportWindow?.Hide();
        if (manualWindow == null)
        {
            manualWindow = new(this) { Owner = this };
            manualWindow.Closing += (_, e) => { if (!closing.IsCancellationRequested && manualWindow != null) { e.Cancel = true; manualWindow.Hide(); } };
        }
        bool first = !manualWindow.IsLoaded;
        RefreshManual(); manualWindow.Show();
        if (first) { manualWindow.Left = Math.Max(SystemParameters.WorkArea.Left, Left + ActualWidth - manualWindow.Width - 15); manualWindow.Top = Math.Max(SystemParameters.WorkArea.Top, Top + 80); }
        manualWindow.Activate();
    }
    private void CloseManual()
    {
        manualSearchCancellation?.Cancel();
        if (manualOriginalBoard != null) { SetWorkingBoard(manualOriginalBoard); manualOriginalBoard = null; }
        manualSession = null; manualCheck = null; manualPath = manualVia = null; manualNode = null;
        Canvas.ManualDraft = null; Canvas.ManualCheck = null; Canvas.ManualPathId = null; Canvas.ManualNodeIndex = null;
        foreach (var c in layerCanvases) { c.ManualDraft = null; c.ManualCheck = null; c.RefreshScene(); }
        if (manualWindow != null) { var window = manualWindow; manualWindow = null; window.Close(); }
        Canvas.RefreshScene();
    }
    internal void BeginManual(string? net = null)
    {
        if (boardEdit != null) throw new InvalidOperationException("Сначала завершите правку платы.");
        if (routingState == "manual") { if (net != null && net != manualSession?.Net) throw new InvalidOperationException("Сначала завершите текущую ручную правку."); ShowManualWindow(); return; }
        if (routingState is "running" or "cancelling" or "manual_search") throw new InvalidOperationException("Дождитесь остановки поиска.");
        if (loadGate.CurrentCount == 0 || rulesEditor != null) throw new InvalidOperationException("Дождитесь загрузки и закройте редактор правил.");
        net ??= currentRoutingNet ?? parkedManualDrafts.Keys.FirstOrDefault() ?? routingRows.FirstOrDefault(r => !r.Committed && r.Status is not "pending" and not "excluded")?.Net;
        if (routingStage != 2 || net == null || board == null || routingBase == null) throw new InvalidOperationException("Ручная помощь доступна после расчёта порядка и начала этапа 2.");
        var row = routingRows.SingleOrDefault(r => r.Net == net) ?? throw new ArgumentException("Нет цепи в очереди.");
        var source = RoutingCopper.Copy(board);
        if (row.Committed)
        {
            source = RoutingCopper.Copy(routingBase);
            foreach (var other in routingRows.Where(r => r.Committed && r.Net != net)) RoutingCopper.Commit(source, other);
        }
        var draft = parkedManualDrafts.GetValueOrDefault(net) ?? row.ManualDraft ?? (row.Committed
            ? new ManualDraft(net, row.Paths.Select((p, i) => new ManualPath("p" + i, p.Layer, p.Width, p.Points.Select(q => new ManualNode(q)).ToArray())).ToArray(), row.Vias.Select((v, i) => new ManualVia("v" + i, v.Position, v.Padstack)).ToArray()) : null);
        var session = new ManualRouteSession(source, net, routingOptions ?? new(), draft);
        // The old committed version stays available for cancellation, atomically replaced only on commit.
        if (row.Committed) { manualOriginalBoard = board; SetWorkingBoard(source); }
        manualSession = session; routingState = "manual"; currentRoutingNet = net; routingFinished = null;
        manualSearchError = null; routingMessage = net + " · Ручная прокладка";
        Canvas.PreviewPaths = []; Canvas.PreviewVias = []; foreach (var c in layerCanvases) { c.PreviewPaths = []; c.PreviewVias = []; }
        ViewTabs.SelectedIndex = 0; SelectNet(net); LogRouting(routingMessage); ShowManualWindow(); RefreshRouting();
    }
    internal void RefreshManual()
    {
        if (manualSession != null)
        {
            manualCheck = manualSession.Check();
            if (!manualSession.Draft.Paths.Any(p => p.Id == manualPath)) { manualPath = null; manualNode = null; }
            var path = manualSession.Draft.Paths.FirstOrDefault(p => p.Id == manualPath);
            if (manualNode is { } n && (path == null || n >= path.Nodes.Length)) manualNode = null;
            if (!manualSession.Draft.Vias.Any(v => v.Id == manualVia)) manualVia = null;
            Canvas.ManualDraft = manualSession.Draft; Canvas.ManualCheck = manualCheck; Canvas.ManualPathId = manualPath; Canvas.ManualNodeIndex = manualNode;
            bool changed = false;
            foreach (var layer in manualSession.Draft.Paths.Select(p => p.Layer)) changed |= view.VisibleLayers.Add(layer);
            if (changed) { SyncLayerChecks(); Redraw(); }
            foreach (var c in layerCanvases) { c.ManualDraft = manualSession.Draft; c.ManualCheck = manualCheck; c.InvalidateVisual(); }
            Canvas.InvalidateVisual();
        }
        manualWindow?.Refresh(currentRoutingNet ?? "Трассировка", routingRows.FirstOrDefault(r => r.Net == currentRoutingNet)?.Reason ?? "", manualSession, manualCheck, manualPath, manualNode, routingState == "manual_search");
    }
    internal void SelectManual(string? path, int? node) { manualPath = path; manualNode = node; RefreshManual(); }
    internal void ManualShowLayer(string layer)
    {
        if (board?.Layers.Any(l => l.Name == layer) == true) { view.VisibleLayers.Add(layer); SyncLayerChecks(); Redraw(); }
    }
    private ManualRouteSession NeedManual()
    {
        if (routingState != "manual" || manualSession == null) throw new InvalidOperationException("Сначала выберите «Помочь»; во время достройки правка недоступна.");
        return manualSession;
    }
    internal void ManualUiEdit(ManualEdit edit, bool wholeNet = false)
    {
        var session = NeedManual();
        session.Apply(session.Revision, edit with { Path = wholeNet ? null : edit.Path ?? manualPath, Node = edit.Node ?? manualNode, Via = edit.Via ?? manualVia });
        revision++; manualSearchError = null; RefreshManual();
    }
    internal void ManualSwitchLayer(string layer, string? padstack) =>
        SwitchManualLayer(NeedManual(), manualPath, manualNode, layer, padstack);

    private void SwitchManualLayer(ManualRouteSession session, string? pathId, int? node, string layer, string? padstack)
    {
        var path = session.Draft.Paths.SingleOrDefault(p => p.Id == pathId) ?? throw new InvalidOperationException("Выберите конец дорожки.");
        if (path.Layer == layer || !session.Layers.Contains(layer)) throw new ArgumentException("Выберите другой сигнальный слой.");
        if (node != null && node != path.Nodes.Length - 1) throw new ArgumentException("Смена слоя выполняется в конце дорожки.");
        var position = session.Snap(path.Nodes[^1].Position, path.Layer, 0, true);
        var existing = session.Draft.Vias.FirstOrDefault(v => v.Position.Distance(position) < 1e-7);
        string next = Guid.NewGuid().ToString("N")[..12]; var edits = new List<ManualEdit>();
        if (position.Distance(path.Nodes[^1].Position) > 1e-7) edits.Add(new("move_node", Path: path.Id, Node: path.Nodes.Length - 1, Position: position));
        if (existing == null) edits.Add(new("insert_via", Position: position, Padstack: padstack));
        edits.Add(new("set_path", Path: next, Layer: layer, Width: path.Width, Nodes: [new(position)]));
        session.Apply(session.Revision, edits.ToArray());
        manualPath = next; manualNode = 0; manualDragStart = null; manualSearchError = null;
        manualWindow?.SetControls(layer: layer);
        ManualShowLayer(layer); RefreshManual(); revision++;
    }
    private void SetManualControls(ManualRouteSession session, JsonElement args)
    {
        string? Text(string key) => args.TryGetProperty(key, out var value) ? value.GetString() : null;
        double? Number(string key) => args.TryGetProperty(key, out var value) ? value.GetDouble() : null;
        string? layer = Text("layer"), padstack = Text("padstack");
        if (layer != null && !session.Layers.Contains(layer)) throw new ArgumentException("Недопустимый слой: " + layer);
        if (padstack != null && !session.ViaStyles.Contains(padstack)) throw new ArgumentException("Недопустимый тип перехода: " + padstack);
        double? width = Number("widthMm"), step = Number("stepMm"), radius = Number("radiusMm");
        if (width is { } w && (!double.IsFinite(w) || w < session.Rule.Width - 1e-9 || w > 20))
            throw new ArgumentException($"Ширина: от {session.Rule.Width:G6} до 20 мм.");
        if (step is { } s && (!double.IsFinite(s) || s <= 0 || s > 10)) throw new ArgumentException("Шаг: больше 0 и до 10 мм.");
        if (radius is { } r && (!double.IsFinite(r) || r < 0 || r > 100)) throw new ArgumentException("Радиус: от 0 до 100 мм.");

        string? pathId = args.TryGetProperty("path", out var pathValue) ? pathValue.GetString() : manualPath;
        var path = session.Draft.Paths.FirstOrDefault(p => p.Id == pathId);
        if (pathId != null && path == null) throw new ArgumentException("Дорожка не найдена.");
        int? node = pathId == manualPath ? manualNode : null;
        if (args.TryGetProperty("node", out var nodeValue)) node = nodeValue.ValueKind == JsonValueKind.Null ? null : nodeValue.GetInt32();
        if (node is { } n && (path == null || n < 0 || n >= path.Nodes.Length)) throw new ArgumentException("Узел не найден.");
        string? viaId = args.TryGetProperty("via", out var viaValue) ? viaValue.GetString() : manualVia;
        if (viaId != null && !session.Draft.Vias.Any(v => v.Id == viaId)) throw new ArgumentException("Переход не найден.");

        var window = manualWindow ?? throw new InvalidOperationException("Нет окна ручной трассировки.");
        bool? snap = args.TryGetProperty("snap", out var snapValue) ? snapValue.GetBoolean() : null;
        window.SetControls(Text("mode"), layer, padstack, snap, width, step, radius);
        manualPath = pathId; manualNode = node; manualVia = viaId; manualDragStart = null;
        if (layer != null) ManualShowLayer(layer);
        RefreshManual();
        revision++;
    }
    private void ManualPointer(string phase, Point2 world)
    {
        if (manualSession == null || manualWindow == null || routingState != "manual") return;
        try
        {
            var session = manualSession; string mode = manualWindow.Mode;
            Point2 Snap(Point2 p, bool via = false) => manualWindow.SnapEnabled ? session.Snap(p, manualWindow.Layer, Math.Min(2, 9 / Canvas.Zoom), via) : p;
            if (phase == "down")
            {
                manualWindow.Error(""); manualDragStart = world;
                if (mode == "draw")
                {
                    var target = Snap(world); var path = session.Draft.Paths.FirstOrDefault(p => p.Id == manualPath);
                    if (path != null && path.Layer != manualWindow.Layer) throw new InvalidOperationException("Для смены слоя нажмите «→ На слой», либо начните новую ветвь.");
                    path ??= new(Guid.NewGuid().ToString("N")[..12], manualWindow.Layer, manualWindow.WidthMm, []);
                    var nodes = path.Nodes.Length == 0 ? new[] { new ManualNode(target) } : session.Append(path, target);
                    session.Apply(session.Revision, new ManualEdit("set_path", Path: path.Id, Layer: path.Layer, Width: path.Width, Nodes: nodes));
                    manualPath = path.Id; manualNode = nodes.Length - 1; revision++; RefreshManual();
                }
                else if (mode == "via")
                {
                    manualVia = Guid.NewGuid().ToString("N")[..12]; session.Apply(session.Revision, new ManualEdit("insert_via", Position: Snap(world, true), Via: manualVia, Padstack: manualWindow.ViaStyle)); revision++; RefreshManual();
                }
                else if (mode == "move_via")
                {
                    var nearest = session.Draft.Vias.OrderBy(v => v.Position.Distance(world)).FirstOrDefault();
                    manualVia = nearest != null && nearest.Position.Distance(world) * Canvas.Zoom < 12 ? nearest.Id : null;
                    if (manualVia == null) throw new InvalidOperationException("Выберите переход на плате.");
                }
                else
                {
                    var candidates = session.Draft.Paths.Where(p => p.Layer == manualWindow.Layer).ToArray();
                    if (mode is "path" or "insert")
                    {
                        var segment = candidates.SelectMany(p => Enumerable.Range(1, p.Nodes.Length - 1).Select(i => new { Path = p, Node = i, Distance = RoutingGeometry.PointSegment(world, p.Nodes[i - 1].Position, p.Nodes[i].Position) })).OrderBy(p => p.Distance).FirstOrDefault();
                        if (segment == null || segment.Distance * Canvas.Zoom > 12) throw new InvalidOperationException("Выберите участок дорожки.");
                        manualPath = segment.Path.Id; manualNode = segment.Node;
                        if (mode == "insert") session.Apply(session.Revision, new ManualEdit("insert_node", Path: manualPath, Node: manualNode, Position: Snap(world)));
                    }
                    else if (mode == "point")
                    {
                        var point = candidates.SelectMany(p => p.Nodes.Select((n, i) => new { p.Id, Index = i, Distance = n.Position.Distance(world) })).OrderBy(p => p.Distance).FirstOrDefault();
                        if (point == null || point.Distance * Canvas.Zoom > 12) throw new InvalidOperationException("Выберите узел дорожки.");
                        manualPath = point.Id; manualNode = point.Index;
                    }
                    RefreshManual();
                }
            }
            else if (phase == "up" && manualDragStart is { } start)
            {
                manualDragStart = null; if (start.Distance(world) * Canvas.Zoom < 3) { RefreshManual(); return; }
                var target = Snap(world, mode == "move_via"); var origin = Snap(start);
                if (mode == "point") ManualUiEdit(new("move_node", Position: target));
                if (mode == "move_via") ManualUiEdit(new("move_via", Position: target));
                if (mode is "path" or "net") ManualUiEdit(new(mode == "path" ? "move_path" : "move_net", Dx: target.X - origin.X, Dy: target.Y - origin.Y));
            }
            else if (phase == "move" && manualDragStart is { } origin)
            {
                var target = Snap(world, mode == "move_via"); var delta = new Point2(target.X - Snap(origin).X, target.Y - Snap(origin).Y);
                Point2 Shift(Point2 p) => new(p.X + delta.X, p.Y + delta.Y);
                var draft = session.Draft;
                var via = draft.Vias.FirstOrDefault(v => v.Id == manualVia);
                var paths = draft.Paths.Select(p => p with
                {
                    Nodes = p.Nodes.Select((n, i) =>
                    mode == "point" && p.Id == manualPath && i == manualNode ? n with { Position = target } :
                    mode == "net" || mode == "path" && p.Id == manualPath ? n with { Position = Shift(n.Position) } :
                    mode == "move_via" && via != null && n.Position.Distance(via.Position) < 1e-7 ? n with { Position = target } : n).ToArray()
                }).ToArray();
                Canvas.ManualDraft = draft with { Paths = paths, Vias = draft.Vias.Select(v => mode == "net" ? v with { Position = Shift(v.Position) } : mode == "move_via" && v.Id == manualVia ? v with { Position = target } : v).ToArray() };
                Canvas.InvalidateVisual();
            }
        }
        catch (Exception ex) { manualDragStart = null; RefreshManual(); manualWindow.Error(ex.Message); }
    }
    internal void AutoCompleteManual(RoutingOrderOptions? options = null, string[]? searchLayers = null, int? maxConnections = null, string? startPin = null)
    {
        if (maxConnections is < 1 or > 1000) throw new ArgumentException("Лимит добавляемых соединений: 1–1000.");
        var session = NeedManual(); var search = new ManualRouteSession(session.Board, session.Net, options ?? session.Options, session.Draft);
        if (startPin != null && !session.Board.Nets.Single(n => n.Name == session.Net).Pins.Contains(startPin))
            throw new ArgumentException("Вывод не принадлежит выбранной цепи: " + startPin);
        if (searchLayers != null && (searchLayers.Length == 0 || searchLayers.Any(l => !session.Layers.Contains(l))))
            throw new ArgumentException("Выберите хотя бы один разрешённый сигнальный слой для достройки.");
        if (!session.Check().Valid) throw new InvalidOperationException("Сначала исправьте ошибки черновика.");
        routingState = "manual_search"; routingMessage = session.Net + " · Достройка ручного маршрута"; manualSearchError = null;
        if (searchLayers != null) routingMessage += " · " + string.Join(", ", searchLayers);
        if (startPin != null) { routingMessage += " · от " + startPin; manualWindow?.SelectStartPin(startPin); }
        manualSearchCancellation?.Dispose(); manualSearchCancellation = CancellationTokenSource.CreateLinkedTokenSource(closing.Token); finishAfterManualSearch = false;
        RefreshManual(); RefreshRouting();
        _ = RunManualSearch(session, search, manualSearchCancellation.Token, searchLayers, maxConnections, startPin);
    }
    private async Task RunManualSearch(ManualRouteSession session, ManualRouteSession search, CancellationToken token, string[]? searchLayers, int? maxConnections, string? startPin)
    {
        try
        {
            var result = await Task.Run(() => search.AutoComplete(token, searchLayers, maxConnections, startPin), token); token.ThrowIfCancellationRequested();
            if (manualSession != session) return;
            var edits = new List<ManualEdit> { new("clear") };
            edits.AddRange(result.Paths.Select(p => new ManualEdit("set_path", Path: p.Id, Layer: p.Layer, Width: p.Width, Nodes: p.Nodes)));
            edits.AddRange(result.Vias.Select(v => new ManualEdit("insert_via", Position: v.Position, Via: v.Id, Padstack: v.Padstack)));
            session.Apply(session.Revision, edits.ToArray()); revision++;
            LogRouting(session.Net + (session.Check().Connected ? ": ручной маршрут достроен, ожидает применения." : ": добавлены соединения; цепь ещё не завершена."));
        }
        catch (OperationCanceledException) { manualSearchError = "Достройка отменена. Черновик сохранён."; }
        catch (Exception ex) { manualSearchError = ex.Message; LogRouting("Достройка: " + ex.Message); }
        finally
        {
            if (manualSession == session && !closing.IsCancellationRequested)
            {
                routingState = "manual"; routingMessage = session.Net + " · Ручная прокладка";
                RefreshManual(); manualWindow?.Error(manualSearchError ?? ""); RefreshRouting();
                if (finishAfterManualSearch) FinishManual();
            }
        }
    }
    internal void CommitManual(bool resume)
    {
        var session = NeedManual(); var previous = routingRows.Single(r => r.Net == session.Net); var row = session.Result(previous);
        var committed = RoutingCopper.Copy(session.Board); RoutingCopper.Commit(committed, row);
        manualOriginalBoard = null; parkedManualDrafts.Remove(session.Net); CloseManual();
        routingRows[routingRows.FindIndex(r => r.Net == row.Net)] = row; SetWorkingBoard(committed);
        routingState = "stopped"; currentRoutingNet = null; routingFinished = DateTimeOffset.Now; routingMessage = row.Net + " · Ручной маршрут применён";
        LogRouting(routingMessage); RefreshRouting();
        if (resume && routingRows.Any(r => !r.Committed && r.Status != "excluded")) StartSequential(routingOptions);
        else if (routingRows.All(r => r.Committed || r.Status == "excluded")) { routingState = "completed"; routingMessage = "Завершено: все разрешённые цепи проложены"; RefreshRouting(); }
    }
    internal object ApplyManualProgress()
    {
        var session = NeedManual(); var check = session.Check();
        if (check.CanCommit) { string completedNet = session.Net; CommitManual(false); return new { applied = true, net = completedNet, complete = true, routing = RoutingStatus() }; }
        var committed = session.ProgressBoard();
        var nextBase = RoutingCopper.Copy(routingBase ?? throw new InvalidOperationException("Нет исходной платы трассировки."));
        // Only this net changes baseline ownership. Other completed rows and
        // imported copper retain their existing representation without duplication.
        nextBase.Shapes.RemoveAll(s => BoardEditing.IsCopper(s) && s.Net == session.Net);
        nextBase.Shapes.AddRange(committed.Shapes.Where(s => BoardEditing.IsCopper(s) && s.Net == session.Net));
        BoardEditing.Recount(nextBase);
        int index = routingRows.FindIndex(r => r.Net == session.Net);
        routingRows[index] = routingRows[index] with { Committed = false, Status = "pending", Paths = [], Vias = [],
            LengthMm = null, Layer = null, ManualDraft = null, Reason = "Промежуточная медь сохранена; цепь требует достройки." };
        string net = session.Net;
        manualOriginalBoard = null; parkedManualDrafts.Remove(net); CloseManual();
        routingBase = nextBase; boardEdited = true; SetWorkingBoard(committed);
        routingState = "stopped"; currentRoutingNet = null; routingFinished = DateTimeOffset.Now;
        routingMessage = net + " · Промежуточная медь сохранена, цепь ещё не завершена";
        LogRouting(routingMessage); RefreshLists(); RefreshInspector(); RefreshRouting();
        return new { applied = true, net, complete = false, remainingGroups = check.PinGroups.Length,
            addedWires = check.Wires.Length, addedVias = check.Vias.Length, routing = RoutingStatus() };
    }
    internal void FinishManual()
    {
        if (routingState == "manual_search") { finishAfterManualSearch = true; manualSearchCancellation?.Cancel(); return; }
        if (routingState is not "manual" and not "awaiting_help") throw new InvalidOperationException("Сейчас нет запроса ручной помощи.");
        if (manualSession != null) parkedManualDrafts[manualSession.Net] = manualSession.Draft;
        CloseManual(); routingState = "stopped"; routingFinished = DateTimeOffset.Now; currentRoutingNet = null;
        routingMessage = "Прокладка остановлена. Готовые цепи сохранены" + (parkedManualDrafts.Count > 0 ? "; ручной черновик отложен" : "");
        LogRouting(routingMessage); RefreshRouting();
    }
    private object ManualStatus(bool compact = false)
    {
        var session = manualSession;
        string? activeNet = session?.Net ?? currentRoutingNet;
        return new
        {
            routing = RoutingStatus(),
            active = session != null,
            sessionId = session?.Id,
            revision = session?.Revision,
            net = activeNet,
            draft = compact ? null : session?.Draft ?? parkedManualDrafts.Values.FirstOrDefault(),
            parkedDrafts = compact ? null : parkedManualDrafts.Values.ToArray(),
            validation = compact && manualCheck != null ? new { manualCheck.Valid, manualCheck.Connected, manualCheck.CanCommit,
                manualCheck.PinGroups, manualCheck.Issues } : (object?)manualCheck,
            canUndo = session?.CanUndo ?? false,
            canRedo = session?.CanRedo ?? false,
            layers = session?.Layers,
            viaStyles = session?.ViaStyles,
            rule = session?.Rule,
            options = session?.Options,
            controls = manualWindow?.Controls(),
            selection = new { path = manualPath, node = manualNode, via = manualVia },
            wireGridMm = session?.Grid(),
            viaGridMm = session?.Grid(true),
            padExits = compact ? null : session?.PadExits(),
            searchError = manualSearchError,
            pins = board!.Components.SelectMany(c => c.Pads.Where(p => !compact && activeNet != null && p.Net == activeNet).Select(p => new
            {
                pin = c.Reference + "-" + p.Id,
                p.Position,
                shapes = board.Shapes.Where(s => s.Role == "pad" && s.Component == c.Reference && s.Pin == p.Id).ToArray()
            })).ToArray()
        };
    }
    private object ManualTool(string name, JsonElement args)
    {
        string? Str(string key) => args.TryGetProperty(key, out var v) ? v.GetString() : null;
        double Num(string key, double fallback) => args.TryGetProperty(key, out var v) ? v.GetDouble() : fallback;
        ManualRouteSession Guard()
        {
            var session = NeedManual();
            if (Str("sessionId") != session.Id || !args.TryGetProperty("expectedRevision", out var r) || r.GetInt32() != session.Revision)
                throw new InvalidOperationException("Сеанс или версия черновика изменились. Прочитайте pcb_manual_status.");
            return session;
        }
        switch (name)
        {
            case "pcb_manual_begin": BeginManual(Str("net")); return ManualStatus();
            case "pcb_manual_status": return ManualStatus(args.TryGetProperty("compact", out var compact) && compact.GetBoolean());
            case "pcb_manual_set_controls": SetManualControls(Guard(), args); return ManualStatus();
            case "pcb_manual_switch_layer":
                SwitchManualLayer(Guard(), Str("path"), null, Str("layer") ?? throw new ArgumentException("Укажите слой."), Str("padstack") ?? manualWindow?.ViaStyle);
                return ManualStatus();
            case "pcb_manual_edit":
                var session = Guard();
                session.Apply(session.Revision, args.GetProperty("operations").Deserialize<ManualEdit[]>(Bridge.Json) ?? []);
                revision++; manualDragStart = null; manualSearchError = null; RefreshManual(); return ManualStatus();
            case "pcb_manual_check": RefreshManual(); return ManualStatus();
            case "pcb_manual_snap":
                var snapSession = manualSession ?? throw new InvalidOperationException("Нет ручного сеанса.");
                return new { position = snapSession.Snap(args.GetProperty("position").Deserialize<Point2>(Bridge.Json), Str("layer") ?? snapSession.Layers[0], Num("toleranceMm", .25), args.TryGetProperty("via", out var isVia) && isVia.GetBoolean()) };
            case "pcb_manual_autocomplete":
                Guard(); var o = manualSession!.Options;
                AutoCompleteManual(o with { SearchStepMm = Num("searchStepMm", o.SearchStepMm), MaxExpandedNodes = (int)Num("maxExpandedNodes", o.MaxExpandedNodes), MaxNetMilliseconds = (int)Num("maxNetMilliseconds", o.MaxNetMilliseconds) },
                    args.TryGetProperty("searchLayers", out var searchLayers) ? searchLayers.EnumerateArray().Select(v => v.GetString()!).ToArray() : null,
                    args.TryGetProperty("maxConnections", out var maxConnections) ? maxConnections.GetInt32() : null, Str("startPin")); return ManualStatus();
            case "pcb_manual_commit": Guard(); CommitManual(!args.TryGetProperty("resume", out var resume) || resume.GetBoolean()); return RoutingStatus();
            case "pcb_manual_apply_progress": Guard(); return ApplyManualProgress();
            case "pcb_manual_finish": FinishManual(); return RoutingStatus();
            case "pcb_manual_context":
                var bounds = new Bounds2(Num("x", board!.Bounds.X), Num("y", board!.Bounds.Y), Num("width", board!.Bounds.Width), Num("height", board!.Bounds.Height));
                if (!double.IsFinite(bounds.X) || !double.IsFinite(bounds.Y) || !double.IsFinite(bounds.Width) || !double.IsFinite(bounds.Height) || bounds.Width <= 0 || bounds.Height <= 0) throw new ArgumentException("Некорректная область.");
                var shapes = board!.Shapes.Where(s => (Str("layer") == null || s.Layer == Str("layer") || s.Layer is "signal" or "pcb") &&
                    s.Bounds.X <= bounds.X + bounds.Width && s.Bounds.X + s.Bounds.Width >= bounds.X && s.Bounds.Y <= bounds.Y + bounds.Height && s.Bounds.Y + s.Bounds.Height >= bounds.Y).ToArray();
                return new { boundaries = board.Boundaries, rules = RoutingRules.Resolve(board), total = shapes.Length, items = shapes.Skip((int)Math.Max(0, Num("offset", 0))).Take((int)Math.Clamp(Num("limit", 200), 1, 1000)), draft = manualSession?.Draft };
            default: throw new ArgumentException("Неизвестный инструмент ручной трассировки.");
        }
    }
    private void EditRouteClick(object sender, RoutedEventArgs e)
    {
        try { BeginManual(view.SelectedNet); } catch (Exception ex) { MessageBox.Show(this, ex.Message, "Ручная прокладка", MessageBoxButton.OK, MessageBoxImage.Warning); }
    }
    private bool ManualKey(System.Windows.Input.KeyEventArgs e)
    {
        if (manualSession == null || !Canvas.IsKeyboardFocusWithin) return false;
        try
        {
            bool ctrl = (System.Windows.Input.Keyboard.Modifiers & System.Windows.Input.ModifierKeys.Control) != 0;
            if (ctrl && e.Key == System.Windows.Input.Key.Z) ManualUiEdit(new("undo"));
            else if (ctrl && e.Key == System.Windows.Input.Key.Y) ManualUiEdit(new("redo"));
            else if (e.Key is System.Windows.Input.Key.Escape or System.Windows.Input.Key.Enter) SelectManual(null, null);
            else if (e.Key == System.Windows.Input.Key.Delete) ManualUiEdit(new(manualNode != null ? "delete_node" : "delete_path"));
            else return false;
        }
        catch (Exception ex) { manualWindow?.Error(ex.Message); }
        return true;
    }
}
