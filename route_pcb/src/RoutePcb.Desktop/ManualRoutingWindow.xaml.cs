using System.Windows;
using System.Windows.Controls;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public partial class ManualRoutingWindow : Window
{
    private readonly MainWindow host;
    private bool updating;
    public string Mode => ModeBox.SelectedValue as string ?? "draw";
    public string Layer => LayerBox.SelectedItem as string ?? "";
    public string? ViaStyle => ViaBox.SelectedItem as string;
    public string? StartPin => StartPinBox.SelectedItem as string;
    public void SelectStartPin(string pin) => StartPinBox.SelectedItem = pin;
    public bool SnapEnabled => SnapToggle.IsChecked == true;
    public double WidthMm => Numbers.Read(WidthBox.Text);
    public ManualRoutingWindow(MainWindow host) { this.host = host; InitializeComponent(); }
    public object Controls() => new
    {
        mode = Mode,
        layer = Layer,
        padstack = ViaStyle,
        startPin = StartPin,
        snap = SnapEnabled,
        widthMmText = WidthBox.Text,
        stepMmText = StepBox.Text,
        radiusMmText = RadiusBox.Text
    };
    public void SetControls(string? mode = null, string? layer = null, string? padstack = null,
        bool? snap = null, double? width = null, double? step = null, double? radius = null)
    {
        if (mode != null && !ModeBox.Items.OfType<ComboBoxItem>().Any(item => Equals(item.Tag, mode)))
            throw new ArgumentException("Неизвестный инструмент: " + mode);
        updating = true;
        try
        {
            if (mode != null) ModeBox.SelectedValue = mode;
            if (layer != null) LayerBox.SelectedItem = layer;
            if (padstack != null) ViaBox.SelectedItem = padstack;
            if (snap is { } enabled) SnapToggle.IsChecked = enabled;
            if (width is { } w) WidthBox.Text = w.ToString();
            if (step is { } s) StepBox.Text = s.ToString();
            if (radius is { } r) RadiusBox.Text = r.ToString();
        }
        finally { updating = false; }
    }
    public void Refresh(string net, string reason, ManualRouteSession? session, ManualCheck? check, string? pathId, int? node, bool searching)
    {
        updating = true; NetTitle.Text = net; FailureText.Text = reason;
        QuestionPanel.Visibility = session == null ? Visibility.Visible : Visibility.Collapsed;
        EditorPanel.Visibility = session == null ? Visibility.Collapsed : Visibility.Visible;
        if (session == null) { Height = 300; updating = false; return; }
        Height = Math.Min(800, SystemParameters.WorkArea.Height - 40);
        var selectedPin = StartPin;
        var pins = session.Board.Nets.Single(n => n.Name == session.Net).Pins;
        StartPinBox.ItemsSource = pins;
        StartPinBox.SelectedItem = selectedPin != null && pins.Contains(selectedPin) ? selectedPin : pins.FirstOrDefault();
        if (LayerBox.Items.Count == 0)
        {
            LayerBox.ItemsSource = session.Layers; LayerBox.SelectedIndex = 0;
            ViaBox.ItemsSource = session.ViaStyles; ViaBox.SelectedIndex = session.ViaStyles.Length > 0 ? 0 : -1;
            WidthBox.Text = session.Rule.Width.ToString("G6");
        }
        PathBox.ItemsSource = session.Draft.Paths.Select((p, i) => new { p.Id, Label = $"{i + 1} · {p.Layer} · {p.Nodes.Length} узлов" }).ToArray(); PathBox.SelectedValue = pathId;
        var path = session.Draft.Paths.FirstOrDefault(p => p.Id == pathId);
        NodeBox.ItemsSource = Enumerable.Range(0, path?.Nodes.Length ?? 0).ToArray(); NodeBox.SelectedItem = node;
        if (path != null && node is { } i && i >= 0 && i < path.Nodes.Length)
        {
            var p = path.Nodes[i]; XBox.Text = p.Position.X.ToString("G9"); YBox.Text = p.Position.Y.ToString("G9");
        }
        UndoButton.IsEnabled = session.CanUndo && !searching; RedoButton.IsEnabled = session.CanRedo && !searching;
        CommitButton.IsEnabled = check?.CanCommit == true && !searching; AutoButton.IsEnabled = AutoLayerButton.IsEnabled = AutoStepButton.IsEnabled = AutoPinButton.IsEnabled = check?.Valid == true && !searching;
        ProgressButton.IsEnabled = check?.Valid == true && (session.Draft.Paths.Length > 0 || session.Draft.Vias.Length > 0) && !searching;
        CheckText.Text = searching ? "Достройка…" : check == null ? "" : check.Issues.Length > 0 ? string.Join("\n", check.Issues.Select(i => i.Message).Distinct().Take(3)) : check.Connected ? "Правила соблюдены. Все выводы соединены." : $"Осталось соединить групп: {check.PinGroups.Length}";
        updating = false;
    }
    public void Error(string text) => ErrorText.Text = text;
    private void Act(Action action) { try { ErrorText.Text = ""; action(); } catch (Exception ex) { ErrorText.Text = ex.Message; } }
    private void HelpClick(object s, RoutedEventArgs e) => Act(() => host.BeginManual());
    private void FinishClick(object s, RoutedEventArgs e) => Act(host.FinishManual);
    private void ModeChanged(object s, SelectionChangedEventArgs e) { if (!updating && IsLoaded) host.RefreshManual(); }
    private void LayerChanged(object s, SelectionChangedEventArgs e) { if (!updating && IsLoaded) host.ManualShowLayer(Layer); }
    private void PathChanged(object s, SelectionChangedEventArgs e) { if (!updating) host.SelectManual(PathBox.SelectedValue as string, null); }
    private void NodeChanged(object s, SelectionChangedEventArgs e) { if (!updating) host.SelectManual(PathBox.SelectedValue as string, NodeBox.SelectedItem as int?); }
    private void NewPathClick(object s, RoutedEventArgs e) => host.SelectManual(null, null);
    private void SwitchLayerClick(object s, RoutedEventArgs e) => Act(() => host.ManualSwitchLayer(Layer, ViaStyle));
    private void NudgeClick(object s, RoutedEventArgs e) => Act(() =>
    {
        double step = Numbers.Read(StepBox.Text); if (step <= 0 || step > 10) throw new ArgumentException("Шаг: больше 0 и до 10 мм.");
        string direction = (string)((Button)s).Tag;
        host.ManualUiEdit(new(Mode == "net" ? "move_net" : Mode == "path" ? "move_path" : Mode == "move_via" ? "move_via" : "move_node", Dx: direction == "left" ? -step : direction == "right" ? step : 0, Dy: direction == "down" ? -step : direction == "up" ? step : 0));
    });
    private void CoordinatesClick(object s, RoutedEventArgs e) => Act(() => host.ManualUiEdit(new("move_node", Position: new(Numbers.Read(XBox.Text), Numbers.Read(YBox.Text)))));
    private void RadiusClick(object s, RoutedEventArgs e) => Act(() => host.ManualUiEdit(new("set_corner", RadiusMm: Numbers.Read(RadiusBox.Text))));
    private void AngleClick(object s, RoutedEventArgs e) => Act(() => host.ManualUiEdit(new("set_corner", RadiusMm: 0)));
    private void WidthClick(object s, RoutedEventArgs e) => Act(() => host.ManualUiEdit(new("set_width", Width: WidthMm), true));
    private void DeleteNodeClick(object s, RoutedEventArgs e) => Act(() => host.ManualUiEdit(new("delete_node")));
    private void DeletePathClick(object s, RoutedEventArgs e) => Act(() => host.ManualUiEdit(new("delete_path")));
    private void DeleteViaClick(object s, RoutedEventArgs e) => Act(() => host.ManualUiEdit(new("delete_via")));
    private void UndoClick(object s, RoutedEventArgs e) => Act(() => host.ManualUiEdit(new("undo")));
    private void RedoClick(object s, RoutedEventArgs e) => Act(() => host.ManualUiEdit(new("redo")));
    private void CheckClick(object s, RoutedEventArgs e) => Act(host.RefreshManual);
    private void AutoClick(object s, RoutedEventArgs e) => Act(() => host.AutoCompleteManual());
    private void AutoLayerClick(object s, RoutedEventArgs e) => Act(() => host.AutoCompleteManual(searchLayers: [Layer]));
    private void AutoStepClick(object s, RoutedEventArgs e) => Act(() => host.AutoCompleteManual(maxConnections: 1));
    private void AutoPinClick(object s, RoutedEventArgs e) => Act(() => host.AutoCompleteManual(maxConnections: 1, startPin: StartPin ?? throw new InvalidOperationException("Выберите начальный вывод.")));
    private void CommitClick(object s, RoutedEventArgs e) => Act(() => host.CommitManual(true));
    private void ProgressClick(object s, RoutedEventArgs e) => Act(() => host.ApplyManualProgress());
}
