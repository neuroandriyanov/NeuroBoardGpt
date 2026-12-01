using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Data;
using System.Windows.Media;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

// Compact native controls share the exact transaction implementation used by MCP.
public sealed class BoardEditWindow : Window
{
    private readonly MainWindow owner;
    private readonly ComboBox objects = new() { MinWidth = 285, MaxDropDownHeight = 300 }, layers = new();
    private readonly TextBox x = new(), y = new(), rotation = new(), width = new(), node = new() { Text = "0" }, radius = new() { Text = "0" }, step = new() { Text = "0,1" };
    private readonly CheckBox allowBreak = new() { Content = "Разрешить разрыв соединений", Margin = new(0, 8, 0, 8) };
    private readonly TextBlock status = new() { TextWrapping = TextWrapping.Wrap, MaxHeight = 120 };
    private readonly List<FrameworkElement> wireControls = [], componentControls = [], copperControls = [];
    private bool refreshing;
    private sealed record Item(string Id, string Kind, string Label) { public override string ToString() => Label; }
    public BoardEditWindow(MainWindow owner)
    {
        this.owner = owner; Title = "Правка платы"; Width = 390; Height = 750; MinWidth = 360; MinHeight = 560; ShowInTaskbar = false;
        Background = new SolidColorBrush(Color.FromRgb(14, 24, 34)); Foreground = new SolidColorBrush(Color.FromRgb(222, 232, 241));
        FontFamily = new FontFamily("Segoe UI"); FontSize = 13; WindowStyle = WindowStyle.ToolWindow; WindowStartupLocation = WindowStartupLocation.CenterOwner;
        foreach (var box in new[] { objects, layers })
        {
            box.Foreground = Brushes.Black; box.MinHeight = 28;
            var text = new FrameworkElementFactory(typeof(TextBlock)); text.SetBinding(TextBlock.TextProperty, new Binding(".")); text.SetValue(TextBlock.ForegroundProperty, Brushes.Black);
            box.ItemTemplate = new DataTemplate { VisualTree = text };
        }
        var panel = new StackPanel { Margin = new(16) }; Content = new ScrollViewer { Content = panel, VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
        panel.Children.Add(objects); objects.SelectionChanged += (_, _) => { if (!refreshing) Fill(); };
        FrameworkElement Field(string label, Control box) { var row = new DockPanel { Margin = new(0, 5, 0, 0) }; var text = new TextBlock { Text = label, Width = 105, VerticalAlignment = VerticalAlignment.Center }; row.Children.Add(text); row.Children.Add(box); panel.Children.Add(row); return row; }
        FrameworkElement Buttons(params (string Label, Action Action)[] items) { var row = new WrapPanel { Margin = new(0, 6, 0, 0) }; foreach (var item in items) { var b = new Button { Content = item.Label, Padding = new(8, 5, 8, 5), Margin = new(0, 0, 5, 4) }; b.Click += (_, _) => Run(item.Action); row.Children.Add(b); } panel.Children.Add(row); return row; }
        Field("X, мм", x); Field("Y, мм", y); componentControls.Add(Field("Поворот, °", rotation));
        Buttons(("Переместить", Move)); Field("Шаг, мм", step);
        Buttons(("←", () => Shift(-1, 0)), ("→", () => Shift(1, 0)), ("↑", () => Shift(0, 1)), ("↓", () => Shift(0, -1)));
        wireControls.Add(Field("Узел (с 0)", node)); wireControls.Add(Field("Радиус, мм", radius));
        wireControls.Add(Buttons(("Двигать узел", () => Node("move_node")), ("Вставить узел", () => Node("insert_node")), ("Удалить узел", () => Node("delete_node")), ("Угол / радиус", () => Node("set_corner"))));
        wireControls.Add(Field("Ширина, мм", width)); wireControls.Add(Field("Слой", layers));
        wireControls.Add(Buttons(("Ширина", () => Edit(new("set_width", Id: Selected.Id, Width: Read(width)))), ("На слой", () => Edit(new("change_layer", Id: Selected.Id, Layer: layers.SelectedItem as string)))));
        copperControls.Add(Buttons(("Удалить дорожку / via", () => Edit(new("delete", Id: Selected.Id)))));
        Buttons(("Отменить", () => Edit(new("undo"))), ("Повторить", () => Edit(new("redo"))));
        panel.Children.Add(allowBreak); panel.Children.Add(status);
        Buttons(("Применить", () => owner.CommitBoardEdit(allowBreak.IsChecked == true)), ("Закрыть без правок", owner.FinishBoardEdit));
    }
    private Item Selected => objects.SelectedItem as Item ?? throw new InvalidOperationException("Выберите объект.");
    public object? Selection => objects.SelectedItem is Item item ? new { item.Id, item.Kind } : null;
    public void SelectObject(string id, string? kind)
    {
        var matches = objects.Items.OfType<Item>().Where(item => item.Id == id && (kind == null || item.Kind == kind)).ToArray();
        if (matches.Length != 1)
            throw new ArgumentException(matches.Length == 0 ? "Объект не найден." : "Укажите тип объекта.");
        objects.SelectedItem = matches[0];
    }
    private static double Read(TextBox box) => Numbers.Read(box.Text);
    private void Run(Action action) { try { action(); } catch (Exception ex) { status.Text = ex.Message; } }
    private void Edit(BoardEdit e) => owner.ApplyBoardEdit(e);
    private void Move() => Edit(new(Selected.Kind == "component" ? "move_component" : Selected.Kind == "via" ? "move_via" : "move_wire", Id: Selected.Id, Reference: Selected.Id, Position: new(Read(x), Read(y)), Rotation: Selected.Kind == "component" ? Read(rotation) : null));
    private void Shift(int dx, int dy) => Edit(new(Selected.Kind == "component" ? "move_component" : Selected.Kind == "via" ? "move_via" : "move_wire", Id: Selected.Id, Reference: Selected.Id, Dx: dx * Read(step), Dy: dy * Read(step)));
    private void Node(string op) => Edit(new(op, Id: Selected.Id, Node: int.Parse(node.Text), Position: new(Read(x), Read(y)), RadiusMm: Read(radius)));
    public void Refresh(BoardEditSession s)
    {
        var selected = objects.SelectedItem as Item;
        var items = s.Draft.Components.Select(c => new Item(c.Reference, "component", c.Reference))
            .Concat(s.Draft.Shapes.Where(p => p.Role is "wire" or "via").GroupBy(p => p.Id).Select((g, i) => new Item(g.Key!, g.First().Role, $"{(g.First().Role == "wire" ? "Дорожка" : "Переход")} {i + 1} · {g.First().Net} · {g.First().Layer}"))).ToArray();
        refreshing = true; objects.ItemsSource = items; objects.SelectedItem = items.FirstOrDefault(i => selected != null && i.Id == selected.Id && i.Kind == selected.Kind) ?? items.FirstOrDefault();
        layers.ItemsSource = s.Draft.Layers.Where(l => l.Type == "signal").Select(l => l.Name).ToArray(); refreshing = false; Fill();
        var check = s.Check(); status.Text = check.Issues.Length > 0 ? string.Join("\n", check.Issues.Take(3).Select(i => i.Id + ": " + i.Message)) : check.BrokenConnections.Length > 0 ? "Разорваны: " + string.Join(", ", check.BrokenConnections) : "Проверка пройдена";
    }
    private void Fill()
    {
        if (objects.SelectedItem is not Item item) return;
        foreach (var control in wireControls) control.Visibility = item.Kind == "wire" ? Visibility.Visible : Visibility.Collapsed;
        foreach (var control in componentControls) control.Visibility = item.Kind == "component" ? Visibility.Visible : Visibility.Collapsed;
        foreach (var control in copperControls) control.Visibility = item.Kind != "component" ? Visibility.Visible : Visibility.Collapsed;
        Point2 position;
        if (item.Kind == "component") { var c = owner.Editing.Draft.Components.Single(c => c.Reference == item.Id); position = c.Position; rotation.Text = c.Rotation.ToString("G9"); }
        else { var s = owner.Editing.Draft.Shapes.First(s => s.Id == item.Id); position = s.ViaPosition ?? s.Bounds.Center; width.Text = s.Width.ToString("G9"); layers.SelectedItem = s.Layer; rotation.Text = "0"; }
        x.Text = position.X.ToString("G12", CultureInfo.CurrentCulture); y.Text = position.Y.ToString("G12", CultureInfo.CurrentCulture);
    }
}
