using System.IO;
using System.IO.Pipes;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Microsoft.Win32;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public partial class MainWindow : Window
{
    private Board? board;
    private readonly BoardViewState view = new();
    private readonly List<BoardCanvas> layerCanvases = [];
    private readonly CancellationTokenSource closing = new();
    private readonly SemaphoreSlim loadGate = new(1);
    private bool updating;
    private readonly string pipe;
    private int revision;
    private RulesEditorWindow? rulesEditor;

    public MainWindow(string pipeName)
    {
        pipe = pipeName; InitializeComponent(); Canvas.State = view;
        Canvas.PickComponent += r => SelectComponent(r, false);
        Canvas.PickNet += SelectNet;
        Canvas.Status += s => StatusText.Text = s;
        Canvas.ManualPointer += ManualPointer;
        Closed += (_, _) => { routingCancellation?.Cancel(); closing.Cancel(); };
        _ = ServeAsync();
    }
    public async Task OpenBoardAsync(string dsn, string? commands = null, string? routingReportPath = null)
    {
        RequireRoutingIdle();
        if (rulesEditor != null) throw new InvalidOperationException("Закройте редактор правил перед открытием платы.");
        await loadGate.WaitAsync();
        try
        {
            RequireRoutingIdle();
            StatusText.Text = "Чтение платы…";
            commands = ResolveDoPath(dsn, commands);
            var loaded = await Task.Run(() => DsnReader.Load(dsn, commands));
            var restored = routingReportPath == null ? null : ReadRoutingRestore(loaded, routingReportPath);
            ResetRouting(); board = loaded; boardEdited = false; view.VisibleLayers.Clear();
            if (restored != null) RestoreRouting(restored);
            EditRulesButton.IsEnabled = true;
            RouteButton.IsEnabled = true;
            foreach (var layer in board.Layers) view.VisibleLayers.Add(layer.Name);
            view.SelectedComponent = null; view.SelectedNet = null;
            Canvas.Board = board; BuildLayers(); RefreshLists(); RefreshInspector(); RefreshRules();
            FileTitle.Text = board.Name;
            Title = $"{board.Name} — Route PCB";
            BoardSubtitle.Text = $"{board.Bounds.Width:F2} × {board.Bounds.Height:F2} мм   ·   {board.Components.Count} деталей   ·   {board.Nets.Count} цепей   ·   {board.Layers.Count} слоя";
            Canvas.Fit(); revision++; Redraw();
            ContactBoardChanged();
            StatusText.Text = $"Загружено {board.Name}. Колесо — масштаб · перетаскивание — сдвиг · F — вписать";
        }
        catch { StatusText.Text = "Не удалось открыть файл. Предыдущая плата сохранена в окне."; throw; }
        finally { loadGate.Release(); }
    }
    private async Task UiOperation(Func<Task> action)
    {
        try { await action(); } catch (Exception e) { MessageBox.Show(this, e.Message, "Route PCB — ошибка", MessageBoxButton.OK, MessageBoxImage.Warning); }
    }
    private async void OpenClick(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog { Title = "Открыть плату DSN (можно выбрать DO вместе с ней)", Filter = "Плата и команды (*.dsn;*.do)|*.dsn;*.do|DSN (*.dsn)|*.dsn", Multiselect = true };
        if (dialog.ShowDialog(this) != true) return;
        var dsn = dialog.FileNames.FirstOrDefault(f => Path.GetExtension(f).Equals(".dsn", StringComparison.OrdinalIgnoreCase));
        if (dsn == null) { MessageBox.Show(this, "Выберите файл DSN.", "Route PCB"); return; }
        await UiOperation(() => OpenBoardAsync(dsn, dialog.FileNames.FirstOrDefault(f => Path.GetExtension(f).Equals(".do", StringComparison.OrdinalIgnoreCase))));
    }
    private async void OpenDoClick(object sender, RoutedEventArgs e)
    {
        if (board?.DsnPath == null) { MessageBox.Show(this, "Сначала откройте DSN.", "Route PCB"); return; }
        var dialog = new OpenFileDialog { Title = "Подключить команды DO", Filter = "Команды (*.do)|*.do" };
        if (dialog.ShowDialog(this) == true) await UiOperation(() => AttachDoAsync(dialog.FileName));
    }
    private Task AttachDoAsync(string path) =>
        OpenBoardAsync(board?.DsnPath ?? throw new InvalidOperationException("Сначала откройте DSN."), path);
    private async void OnDrop(object sender, DragEventArgs e)
    {
        if (e.Data.GetData(DataFormats.FileDrop) is not string[] paths) return;
        var dsn = paths.FirstOrDefault(p => Path.GetExtension(p).Equals(".dsn", StringComparison.OrdinalIgnoreCase));
        var commands = paths.FirstOrDefault(p => Path.GetExtension(p).Equals(".do", StringComparison.OrdinalIgnoreCase));
        dsn ??= commands != null ? board?.DsnPath : null;
        if (dsn != null) await UiOperation(() => OpenBoardAsync(dsn, commands));
    }
    private void BuildLayers()
    {
        LayersPanel.Children.Clear(); LayerViews.Children.Clear(); layerCanvases.Clear();
        if (board == null) return;
        LayerViews.Rows = (int)Math.Ceiling(board.Layers.Count / 2d);
        foreach (var layer in board.Layers)
        {
            var row = new DockPanel();
            var label = new TextBlock { Text = layer.Type == "power" ? "питание" : "сигнал", Foreground = Brushes.SlateGray, FontSize = 11, VerticalAlignment = VerticalAlignment.Center };
            DockPanel.SetDock(label, Dock.Right); row.Children.Add(label);
            var check = new CheckBox { Content = layer.Name, IsChecked = view.VisibleLayers.Contains(layer.Name), Tag = layer.Name, Foreground = new SolidColorBrush((Color)ColorConverter.ConvertFromString(layer.Color)) };
            check.Click += (_, _) => { if (check.IsChecked == true) view.VisibleLayers.Add(layer.Name); else view.VisibleLayers.Remove(layer.Name); revision++; Redraw(); };
            row.Children.Add(check); LayersPanel.Children.Add(row);
            var canvas = new BoardCanvas { Board = board, State = view, OnlyLayer = layer.Name };
            canvas.PickComponent += r => SelectComponent(r, false); canvas.PickNet += SelectNet;
            canvas.Status += s => StatusText.Text = layer.Name + "  |  " + s;
            layerCanvases.Add(canvas);
            var panel = new DockPanel { Background = new SolidColorBrush(Color.FromRgb(21, 34, 46)) };
            var heading = new TextBlock { Text = $"{layer.Name}   /   {(layer.Type == "power" ? "питание" : "сигнальный")}", Foreground = new SolidColorBrush((Color)ColorConverter.ConvertFromString(layer.Color)), Margin = new Thickness(12, 8, 12, 8), FontWeight = FontWeights.SemiBold };
            DockPanel.SetDock(heading, Dock.Top); panel.Children.Add(heading); panel.Children.Add(canvas);
            LayerViews.Children.Add(new Border { Child = panel, BorderThickness = new Thickness(1), BorderBrush = new SolidColorBrush(Color.FromRgb(35, 53, 65)), Margin = new Thickness(3) });
        }
    }
    private void SyncLayerChecks()
    {
        foreach (var row in LayersPanel.Children.OfType<DockPanel>())
            foreach (var cb in row.Children.OfType<CheckBox>()) cb.IsChecked = view.VisibleLayers.Contains((string)cb.Tag);
    }
    private void Redraw()
    {
        Canvas.RefreshScene(); foreach (var c in layerCanvases) c.RefreshScene();
        ViewLabel.Text = view.VisibleLayers.Count == board?.Layers.Count ? "Совмещённые слои" : view.VisibleLayers.Count == 0 ? "Медь скрыта" : string.Join(" + ", view.VisibleLayers);
    }
    private void FitClick(object sender, RoutedEventArgs e) { Canvas.Fit(); foreach (var c in layerCanvases) c.Fit(); }
    private void SetLayers(IEnumerable<string> names)
    {
        var list = names.ToArray();
        if (board == null) throw new InvalidOperationException("Сначала откройте плату.");
        var unknown = list.Where(n => !board.Layers.Any(l => l.Name == n)).ToArray();
        if (unknown.Length > 0) throw new ArgumentException("Неизвестные слои: " + string.Join(", ", unknown));
        view.VisibleLayers.Clear(); foreach (var n in list) view.VisibleLayers.Add(n);
        SyncLayerChecks(); revision++; Redraw();
    }
    private void AllLayersClick(object sender, RoutedEventArgs e) { if (board != null) SetLayers(board.Layers.Select(l => l.Name)); }
    private void TopClick(object sender, RoutedEventArgs e) { if (board != null) SetLayers([board.Layers[0].Name]); }
    private void BottomClick(object sender, RoutedEventArgs e) { if (board != null) SetLayers([board.Layers[^1].Name]); }
    private void OptionsClick(object sender, RoutedEventArgs e)
    {
        view.Components = ComponentsToggle.IsChecked == true; view.Labels = LabelsToggle.IsChecked == true;
        view.Planes = PlanesToggle.IsChecked == true; view.Keepouts = KeepoutsToggle.IsChecked == true;
        view.Connections = ConnectionsToggle.IsChecked == true; view.Grid = GridToggle.IsChecked == true;
        revision++; Redraw();
    }
    private void RefreshLists()
    {
        if (board == null) return;
        updating = true;
        string query = SearchBox.Text.Trim();
        ComponentList.ItemsSource = board.Components.Where(c => c.Reference.Contains(query, StringComparison.OrdinalIgnoreCase) || c.Footprint.Contains(query, StringComparison.OrdinalIgnoreCase)).ToArray();
        NetList.ItemsSource = board.Nets.Where(n => n.Name.Contains(query, StringComparison.OrdinalIgnoreCase)).ToArray();
        ComponentList.SelectedItem = board.Components.FirstOrDefault(c => c.Reference == view.SelectedComponent);
        NetList.SelectedItem = board.Nets.FirstOrDefault(n => n.Name == view.SelectedNet);
        updating = false;
    }
    private void SearchChanged(object sender, TextChangedEventArgs e) { if (IsInitialized) RefreshLists(); }
    private void ComponentChanged(object sender, SelectionChangedEventArgs e) { if (!updating && ComponentList.SelectedItem is Component c) SelectComponent(c.Reference, true); }
    private void NetChanged(object sender, SelectionChangedEventArgs e) { if (!updating && NetList.SelectedItem is Net n) SelectNet(n.Name); }
    private void SelectComponent(string? reference, bool focus)
    {
        var component = board?.Components.FirstOrDefault(c => c.Reference == reference);
        if (reference != null && component == null) throw new ArgumentException("Не найдена деталь " + reference);
        view.SelectedComponent = reference; view.SelectedNet = null;
        if (focus && component != null) { ViewTabs.SelectedIndex = 0; Canvas.Fit(component.Bounds.Inflate(7)); }
        RefreshLists(); RefreshInspector(); revision++; Redraw();
    }
    private void SelectNet(string? name)
    {
        if (name != null && board?.Nets.Any(n => n.Name == name) != true) throw new ArgumentException("Не найдена цепь " + name);
        view.SelectedNet = name; view.SelectedComponent = null; RefreshLists(); RefreshInspector(); revision++; Redraw();
    }
    private void RefreshInspector()
    {
        PinsPanel.Children.Clear();
        if (board == null) return;
        if (board.Components.FirstOrDefault(c => c.Reference == view.SelectedComponent) is { } c)
        {
            InspectorTitle.Text = c.Reference;
            InspectorText.Text = $"{c.Footprint}\nX {c.Position.X:F3} · Y {c.Position.Y:F3} мм\n{(c.Side == "back" ? "Нижняя" : "Верхняя")} сторона · {c.Rotation:G}°\n{c.Pads.Length} площадок\n\nВывод / цепь";
            foreach (var p in c.Pads)
            {
                var button = new Button { Content = $"{p.Id}    {p.Net ?? "не подключён"}", HorizontalContentAlignment = HorizontalAlignment.Left, Padding = new Thickness(7, 5, 7, 5), Margin = new Thickness(0, 0, 0, 4), FontSize = 12, IsEnabled = p.Net != null };
                button.Click += (_, _) => SelectNet(p.Net); PinsPanel.Children.Add(button);
            }
        }
        else if (board.Nets.FirstOrDefault(n => n.Name == view.SelectedNet) is { } n)
        {
            InspectorTitle.Text = n.Name;
            var rules = NetProperties(n);
            InspectorText.Text = $"{n.Pins.Length} выводов\nШирина: {rules.Width?.ToString("F4") ?? "—"} мм\nЗазор: {rules.Clearance?.ToString("F4") ?? "—"} мм\nКласс DO: {rules.ClassName ?? "—"}\n{(rules.Excluded ? "Исключена из выбранных цепей в DO" : "")}\n\nПунктир показывает принадлежность выводов цепи.";
            foreach (var pin in n.Pins)
            {
                var owner = board.Components.FirstOrDefault(component => component.Pads.Any(pad => component.Reference + "-" + pad.Id == pin));
                var button = new Button { Content = pin, Margin = new Thickness(0, 0, 0, 4), Padding = new Thickness(7, 5, 7, 5), FontSize = 12, IsEnabled = owner != null };
                button.Click += (_, _) => SelectComponent(owner!.Reference, true); PinsPanel.Children.Add(button);
            }
        }
        else { InspectorTitle.Text = "Инспектор"; InspectorText.Text = "Выберите деталь или цепь.\n\nЩелчок по плате — деталь.\nCtrl + щелчок — цепь площадки.\nEsc — снять выделение."; }
    }
    private void RefreshRules()
    {
        if (board == null) return;
        RulesText.Text = $"Ширина: {board.Width?.ToString("F4") ?? "—"} мм\nЗазор: {board.Clearance?.ToString("F4") ?? "—"} мм\nДорожки: {board.WireCount}\nПереходные: {board.ViaCount}\nЕдиницы DSN: {board.Unit}\nDO: {(board.DoPath == null ? "не подключён" : Path.GetFileName(board.DoPath))}\nКлассы DO: {board.Commands.Classes.Count}";
        WarningsText.Text = string.Join("\n\n", board.Warnings.Distinct().Take(20));
        if (board.CopperEdgeClearance is { } edge) RulesText.Text += $"\nМедь — край: {edge:G6} мм";
        int scoped = board.Shapes.Count(s => s.Role == "keepout" && s.KeepoutNets != null);
        if (scoped > 0) RulesText.Text += $"\nВыборочные зоны: {scoped}";
    }
    private void OnKeyDown(object sender, KeyEventArgs e)
    {
        if (Keyboard.Modifiers == ModifierKeys.Control && e.Key == Key.O) { OpenClick(sender, e); e.Handled = true; }
        if (e.OriginalSource is TextBox) return;
        if (ManualKey(e)) { e.Handled = true; return; }
        if (e.Key == Key.F) { FitClick(sender, e); e.Handled = true; }
        if (e.Key == Key.Escape) { SelectComponent(null, false); e.Handled = true; }
    }
    private void ViewTabChanged(object sender, SelectionChangedEventArgs e)
    {
        if (e.Source != ViewTabs || !IsLoaded) return;
        Dispatcher.BeginInvoke(() => { if (ViewTabs.SelectedIndex == 1) foreach (var c in layerCanvases) c.Fit(); });
    }
    private byte[] Snapshot(int width = 1400)
    {
        if (board == null) throw new InvalidOperationException("Плата не открыта.");
        FrameworkElement target = ViewTabs.SelectedIndex == 1 ? LayerViews : Canvas;
        if (ViewTabs.SelectedIndex == 1) foreach (var canvas in layerCanvases) canvas.RenderPrecisely();
        else Canvas.RenderPrecisely();
        target.UpdateLayout();
        if (target.ActualWidth < 1 || target.ActualHeight < 1) throw new InvalidOperationException("Окно ещё не готово к снимку.");
        double scale = Math.Clamp(width, 320, 2400) / target.ActualWidth;
        var visual = new DrawingVisual();
        using (var dc = visual.RenderOpen()) dc.DrawRectangle(new VisualBrush(target), null, new Rect(0, 0, target.ActualWidth * scale, target.ActualHeight * scale));
        var bitmap = new RenderTargetBitmap((int)Math.Ceiling(target.ActualWidth * scale), (int)Math.Ceiling(target.ActualHeight * scale), 96, 96, PixelFormats.Pbgra32);
        bitmap.Render(visual); var encoder = new PngBitmapEncoder(); encoder.Frames.Add(BitmapFrame.Create(bitmap));
        using var stream = new MemoryStream(); encoder.Save(stream); return stream.ToArray();
    }
    private void SnapshotClick(object sender, RoutedEventArgs e)
    {
        if (board == null) return;
        var dialog = new SaveFileDialog { Filter = "Изображение PNG|*.png", DefaultExt = ".png", FileName = Path.GetFileNameWithoutExtension(board.Name) + ".png" };
        if (dialog.ShowDialog(this) == true)
            try { ExportPng(dialog.FileName, 1400); }
            catch (Exception ex) { MessageBox.Show(this, ex.Message, "Route PCB"); }
    }
    private object Summary() => board == null ? new { loaded = false, revision, ui = UiState() } : (object)new
    {
        loaded = true,
        revision,
        board.Name,
        board.DsnPath,
        board.DoPath,
        board.Unit,
        board.Resolution,
        dimensionsMm = board.Bounds,
        components = board.Components.Count,
        pads = board.Components.Sum(c => c.Pads.Length),
        nets = board.Nets.Count,
        layers = board.Layers,
        board.WireCount,
        board.ViaCount,
        board.Width,
        board.Clearance,
        board.CopperEdgeClearance,
        warnings = board.Warnings.Distinct(),
        visibleLayers = view.VisibleLayers,
        view.SelectedComponent,
        view.SelectedNet,
        ui = UiState(),
        display = new { view.Components, view.Labels, view.Planes, view.Keepouts, view.Connections, view.Grid, overview = ViewTabs.SelectedIndex == 1 },
        viewport = new { center = Canvas.Center, zoom = Canvas.Zoom },
        layerViewports = layerCanvases.Select(c => new { layer = c.OnlyLayer, center = c.Center, zoom = c.Zoom }).ToArray(),
        rendering = new { fast = Canvas.IsFastRendering, settleMilliseconds = BoardCanvas.ZoomSettleMilliseconds, detailedFrames = Canvas.DetailedRenderCount, fastFrames = Canvas.FastFrameCount, lastDetailedCpuMs = Canvas.LastDetailedCpuMs },
        capabilities = new { preview = true, routingOrder = true, routing = true, manualRouting = true, boardEditing = true, sesExport = true, copperContacts = true },
        editing = boardEdit == null ? null : new { sessionId = boardEdit.Id, revision = boardEdit.Revision },
        routing = RoutingStatus()
    };
    private async Task<object> ToolAsync(string name, JsonElement args)
    {
        string? Str(string key) => args.TryGetProperty(key, out var v) && v.ValueKind != JsonValueKind.Null ? v.GetString() : null;
        bool Bool(string key, bool fallback) => args.TryGetProperty(key, out var v) ? v.GetBoolean() : fallback;
        double Num(string key, double fallback) => args.TryGetProperty(key, out var v) ? v.GetDouble() : fallback;
        string Need(string key) => Str(key) ?? throw new ArgumentException("Не указан параметр " + key);
        if (name == "pcb_open")
        {
            if (rulesEditor != null) throw new InvalidOperationException("Закройте редактор правил перед открытием другой платы.");
            await OpenBoardAsync(Need("dsnPath"), Str("doPath"), Str("routingReportPath")); return Summary();
        }
        if (name == "pcb_show") { if (WindowState == WindowState.Minimized) WindowState = WindowState.Normal; Show(); Activate(); return Summary(); }
        if (name == "pcb_get_board") return Summary();
        if (name == "pcb_close") return PrepareClose(Str("routingReportPath"), Bool("discardChanges", false));
        if (name == "pcb_set_window_state") return SetWindowState(Need("state"));
        if (name == "pcb_set_panel") return SetPanel(Need("panel"), args.GetProperty("visible").GetBoolean());
        if (name == "pcb_set_search") return SetSearch(Str("query"), Str("list"));
        if (name == "pcb_show_routing_report") { ShowRoutingReport(); return RoutingStatus(); }
        if (name == "pcb_get_routing_options") return ReadRoutingControls();
        if (name == "pcb_set_routing_options") return ConfigureRouting(args);
        if (name.StartsWith("pcb_rules_", StringComparison.Ordinal)) return RulesTool(name, args);
        if (board == null) throw new InvalidOperationException("Сначала откройте плату инструментом pcb_open.");
        if (name.StartsWith("pcb_manual_", StringComparison.Ordinal)) return ManualTool(name, args);
        if (name.StartsWith("pcb_edit_", StringComparison.Ordinal)) return EditTool(name, args);
        switch (name)
        {
            case "pcb_attach_do":
                string commands = Need("doPath");
                if (!Path.IsPathFullyQualified(commands)) throw new ArgumentException("Укажите абсолютный путь DO.");
                await AttachDoAsync(commands);
                return Summary();
            case "pcb_export_ses": return ExportSes(Need("path"));
            case "pcb_export_png": return ExportPng(Need("path"), args.TryGetProperty("width", out var width) ? width.GetInt32() : 1400);
            case "pcb_list_objects": return ListObjects(args);
            case "pcb_check_contacts": case "pcb_preview_contact_repair": return await ContactToolAsync(name, args);
            case "pcb_start_routing":
                double stage = Num("stage", 1);
                if (stage is not 1 and not 2) throw new ArgumentException("Этап: 1 или 2.");
                var options = Bool("useConfiguredOptions", false) ? ReadRoutingControls(args) :
                    ReadRoutingOptions(args, stage == 2 ? routingOptions ?? new() : new(), fromControls: false);
                if (stage == 2) StartSequential(options); else StartRouting(options);
                return RoutingStatus();
            case "pcb_routing_status": return RoutingStatus();
            case "pcb_cancel_routing": CancelRouting(); return RoutingStatus();
            case "pcb_get_routing_order":
                double requestedStage = Num("stage", routingStage);
                if (requestedStage is not 1 and not 2 || requestedStage == 2 && routingStage != 2) throw new ArgumentException("Нет результатов запрошенного этапа.");
                var rows = requestedStage == 1 && routingStage == 2 ? routingResult!.Nets : ReportRows();
                return new { stage = requestedStage, status = RoutingStatus(), total = rows.Length, items = rows.Skip((int)Math.Max(0, Num("offset", 0))).Take((int)Math.Clamp(Num("limit", 100), 1, 500)).Select(r => RouteData(r, Bool("includePaths", false))) };
            case "pcb_get_routing_report":
                return new { status = RoutingStatus(), entries = routingLog.Where(l => l.Sequence > Num("afterSequence", 0)).Take((int)Math.Clamp(Num("limit", 100), 1, 500)).ToArray() };
            case "pcb_preview_route":
                var row = Str("net") is { } n ? routingRows.FirstOrDefault(r => r.Net == n) ?? throw new ArgumentException("Цепь ещё не рассчитана.") : null;
                ShowRoute(row); return new { net = row?.Net, row?.Status, row?.LengthMm, row?.Committed, paths = row?.Paths ?? [], vias = row?.Vias ?? [], attempts = row?.Attempts ?? [] };
            case "pcb_export_routing_report": return new { path = ExportRoutingReport(Need("path")) };
            case "pcb_open_rules_editor": return OpenRulesEditor();
            case "pcb_update_rules": UpdateRules(args); return Summary();
            case "pcb_list_layers": return board.Layers.Select(l => new { l.Name, l.Type, l.Color, l.Nets, visible = view.VisibleLayers.Contains(l.Name), shapes = board.Shapes.Count(s => s.Layer == l.Name) });
            case "pcb_set_layers": SetLayers(args.GetProperty("visible").EnumerateArray().Select(v => v.GetString() ?? "")); return Summary();
            case "pcb_list_components":
                var components = board.Components.Where(c => (c.Reference + " " + c.Footprint).Contains(Str("query") ?? "", StringComparison.OrdinalIgnoreCase)).ToArray();
                return new { total = components.Length, items = components.Skip((int)Math.Max(0, Num("offset", 0))).Take((int)Math.Clamp(Num("limit", 100), 1, 500)).Select(c => new { c.Reference, c.Footprint, c.Position, c.Side, c.Rotation, pads = c.Pads.Length }) };
            case "pcb_inspect_component": return board.Components.FirstOrDefault(c => c.Reference == Need("reference")) ?? throw new ArgumentException("Деталь не найдена.");
            case "pcb_select_component": SelectComponent(Str("reference"), Bool("focus", true)); return Summary();
            case "pcb_list_nets":
                var nets = board.Nets.Where(n => n.Name.Contains(Str("query") ?? "", StringComparison.OrdinalIgnoreCase)).ToArray();
                return new { total = nets.Length, items = nets.Skip((int)Math.Max(0, Num("offset", 0))).Take((int)Math.Clamp(Num("limit", 100), 1, 500)) };
            case "pcb_inspect_net": return InspectNet(Need("name"));
            case "pcb_select_net": SelectNet(Str("name")); return Summary();
            case "pcb_get_rules": return new { board.Width, board.Clearance, board.CopperEdgeClearance,
                scopedKeepouts = board.Shapes.Where(s => s.Role == "keepout" && s.KeepoutNets != null).Select(s => new { s.Id, s.KeepoutNets, s.KeepoutKinds, s.CopperClearance }),
                board.Commands, viaStyles = board.ViaStyles, steps = new DoEditor(board.Commands.SourceText, board.Unit).Steps.Select((s, i) => new { index = i, s.Command, arguments = s.Arguments.Text }), warnings = board.Warnings.Distinct() };
            case "pcb_set_display":
                ComponentsToggle.IsChecked = Bool("components", view.Components); LabelsToggle.IsChecked = Bool("labels", view.Labels);
                PlanesToggle.IsChecked = Bool("planes", view.Planes); KeepoutsToggle.IsChecked = Bool("keepouts", view.Keepouts);
                ConnectionsToggle.IsChecked = Bool("connections", view.Connections); GridToggle.IsChecked = Bool("grid", view.Grid);
                if (args.TryGetProperty("overview", out var overview)) ViewTabs.SelectedIndex = overview.GetBoolean() ? 1 : 0;
                OptionsClick(this, new RoutedEventArgs()); return Summary();
            case "pcb_set_view":
                string? layer = Str("layer");
                var target = layer == null ? Canvas :
                    layerCanvases.SingleOrDefault(c => c.OnlyLayer == layer) ?? throw new ArgumentException("Неизвестный слой: " + layer);
                if (Bool("fit", false))
                {
                    if (layer == null) FitClick(this, new RoutedEventArgs());
                    else target.Fit();
                }
                else
                {
                    double x = Num("x", target.Center.X), y = Num("y", target.Center.Y), zoom = Num("zoom", target.Zoom);
                    if (!double.IsFinite(x) || !double.IsFinite(y) || !double.IsFinite(zoom) || Math.Abs(x) > 1e9 || Math.Abs(y) > 1e9 || zoom <= 0) throw new ArgumentException("Некорректный центр или масштаб.");
                    target.SetView(new(x, y), zoom);
                }
                revision++; return Summary();
            case "pcb_get_preview": return new { kind = "image", mimeType = "image/png", data = Convert.ToBase64String(Snapshot((int)Num("width", 1400))) };
            default: throw new ArgumentException("Неизвестный инструмент: " + name);
        }
    }
    private async Task ServeAsync()
    {
        while (!closing.IsCancellationRequested)
        {
            try
            {
                await using var server = new NamedPipeServerStream(pipe, PipeDirection.InOut, 1, PipeTransmissionMode.Byte, PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
                await server.WaitForConnectionAsync(closing.Token);
                using var reader = new StreamReader(server, new UTF8Encoding(false), leaveOpen: true);
                using var writer = new StreamWriter(server, new UTF8Encoding(false), leaveOpen: true) { AutoFlush = true };
                using var requestTimeout = CancellationTokenSource.CreateLinkedTokenSource(closing.Token); requestTimeout.CancelAfter(TimeSpan.FromSeconds(60));
                object response;
                int? closeRevision = null;
                try
                {
                    string line = await reader.ReadLineAsync(requestTimeout.Token) ?? throw new IOException("Пустой запрос.");
                    if (line.Length > 1024 * 1024) throw new ArgumentException("Слишком большой запрос.");
                    using var request = JsonDocument.Parse(line); var root = request.RootElement;
                    string name = root.GetProperty("name").GetString() ?? "";
                    var args = root.TryGetProperty("arguments", out var a) ? a.Clone() : JsonSerializer.SerializeToElement(new { });
                    var result = await Dispatcher.InvokeAsync(async () =>
                    {
                        McpStatus.Text = "MCP · " + name;
                        var result = await ToolAsync(name, args);
                        if (name == "pcb_close") closeRevision = revision;
                        McpStatus.Text = "MCP · " + DateTime.Now.ToString("HH:mm:ss") + " · готов";
                        return result;
                    }).Task.Unwrap();
                    response = new { ok = true, result };
                }
                catch (Exception e) { response = new { ok = false, error = e.Message }; }
                await writer.WriteLineAsync(Bridge.Encode(response).AsMemory(), requestTimeout.Token);
                if (closeRevision is { } expected)
                {
                    await Dispatcher.InvokeAsync(() =>
                    {
                        if (revision == expected && !RoutingBusy && boardEdit == null && rulesEditor == null && loadGate.CurrentCount != 0) Close();
                        else StatusText.Text = "Закрытие отменено: состояние платы изменилось.";
                    });
                    if (closing.IsCancellationRequested) return;
                }
            }
            catch (OperationCanceledException) when (closing.IsCancellationRequested) { return; }
            catch (Exception e)
            {
                if (closing.IsCancellationRequested) return;
                await Dispatcher.InvokeAsync(() => McpStatus.Text = "MCP · " + e.Message);
                await Task.Delay(300, closing.Token).ConfigureAwait(ConfigureAwaitOptions.SuppressThrowing);
            }
        }
    }
}
