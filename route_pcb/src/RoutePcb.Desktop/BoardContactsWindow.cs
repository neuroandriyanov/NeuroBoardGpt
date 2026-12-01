using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

internal sealed class BoardContactsWindow : Window
{
    private readonly MainWindow owner;
    private readonly ListBox issues = new();
    private readonly TextBlock totals = new() { FontWeight = FontWeights.SemiBold };
    private readonly TextBlock counts = new() { TextWrapping = TextWrapping.Wrap, Margin = new(0, 5, 0, 11) };
    private readonly TextBlock status = new() { TextWrapping = TextWrapping.Wrap, Margin = new(0, 6, 0, 8) };
    private readonly Canvas diagram = new() { Height = 135, ClipToBounds = true, Background = Paint("#15222E") };
    private readonly Button locate = new() { Content = "Показать на плате" };
    private readonly Button preview = new() { Content = "Предпросмотр" };
    private readonly Button apply = new() { Content = "В черновик", Background = Paint("#235F57") };
    private ContactReview? review;
    private ContactRepairPlan? plan;
    private bool busy, refreshPending, closed;

    private sealed record Entry(CopperContact Contact)
    {
        public override string ToString()
        {
            string detail = Contact.Status switch
            {
                "tangent" => "Касание",
                "shallow" => "Слабое перекрытие",
                "off_center" => "Мимо центра",
                _ => "Узкий просвет"
            };
            double mm = Contact.GapMm > 0 ? Contact.GapMm : Contact.OverlapMm;
            return $"{Contact.Layer}  ·  {Contact.Net}  ·  {Contact.WireId} ↔ {Contact.OtherId}  ·  {detail}  ·  {mm:0.######} мм";
        }
    }

    public BoardContactsWindow(MainWindow owner)
    {
        this.owner = owner;
        Title = "Примыкания меди";
        Width = 820; Height = 555; MinWidth = 610; MinHeight = 430;
        Background = Paint("#0E1822"); ShowInTaskbar = false;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        Closed += (_, _) => closed = true;
        var body = new DockPanel { Margin = new(16) };
        Content = body;
        var header = new StackPanel();
        header.Children.Add(totals); header.Children.Add(counts);
        DockPanel.SetDock(header, Dock.Top); body.Children.Add(header);
        var bottom = new StackPanel();
        bottom.Children.Add(diagram); bottom.Children.Add(status);
        var buttons = new WrapPanel();
        var refresh = new Button { Content = "Обновить" };
        foreach (var button in new[] { refresh, locate, preview, apply }) buttons.Children.Add(button);
        bottom.Children.Add(buttons);
        DockPanel.SetDock(bottom, Dock.Bottom); body.Children.Add(bottom);
        issues.Margin = new(0, 0, 0, 9);
        body.Children.Add(issues);
        refresh.Click += async (_, _) => await RefreshAsync();
        locate.Click += (_, _) => Locate();
        issues.MouseDoubleClick += (_, _) => Locate();
        preview.Click += async (_, _) => await PreviewAsync();
        apply.Click += async (_, _) => await RunAsync(() =>
        {
            if (review != null && plan != null) owner.PutContactRepairInDraft(review, plan);
            return Task.CompletedTask;
        });
        issues.SelectionChanged += (_, _) =>
        {
            plan = null;
            if (review != null) owner.SelectContact(review, Selected);
            DrawPreview();
            UpdateButtons();
        };
        diagram.SizeChanged += (_, _) => DrawPreview();
        UpdateButtons();
    }

    private static SolidColorBrush Paint(string color) => new((Color)ColorConverter.ConvertFromString(color));
    private CopperContact? Selected => (issues.SelectedItem as Entry)?.Contact;

    internal void BoardChanged()
    {
        review = null;
        plan = null;
        DrawPreview();
        UpdateButtons();
        if (!IsVisible || closed) return;
        if (busy) refreshPending = true;
        else _ = RefreshAsync();
    }

    private async Task RunAsync(Func<Task> work)
    {
        if (busy || closed) return;
        busy = true;
        UpdateButtons();
        try { await work(); }
        catch (Exception error) { if (!closed) status.Text = error.Message; }
        finally
        {
            busy = false;
            if (!closed)
            {
                UpdateButtons();
                if (refreshPending)
                {
                    refreshPending = false;
                    _ = RefreshAsync();
                }
            }
        }
    }

    internal Task RefreshAsync() => RunAsync(async () =>
    {
        status.Text = "Проверяю примыкания на всех слоях…";
        var snapshot = await owner.ReadContactsAsync();
        if (closed) return;
        if (!owner.ContactReviewCurrent(snapshot))
        {
            status.Text = "Плата обновилась. Повторите проверку.";
            return;
        }
        review = snapshot;
        plan = null;
        var objects = snapshot.Audit.Objects;
        totals.Text = $"{(snapshot.SessionId == null ? "Плата" : "Черновик")}  ·  ревизия {snapshot.Revision}  ·  " +
                      $"площадок {objects.Pads}  ·  переходов {objects.Vias}  ·  дорожек {objects.Wires}";
        string Row(string name, string kind, string baseline)
        {
            var c = snapshot.Audit.Counts[kind];
            return $"{name}  ·  {baseline} {c["centered"] + c["joined"]}  ·  касания {c["tangent"]}  ·  " +
                   $"слабые {c["shallow"]}  ·  мимо центра {c["off_center"]}  ·  просветы {c["near_gap"]}  ·  перекрыто {c["covered"]}";
        }
        counts.Text = string.Join(Environment.NewLine, Row("Площадки", "pad", "в центр"), Row("Переходы", "via", "в центр"),
                                  Row("Дорожки", "wire", "стыки"));
        var rows = snapshot.Audit.Entries.Where(row => row.IsDefect).Select(row => new Entry(row)).ToArray();
        issues.ItemsSource = rows;
        issues.SelectedIndex = rows.Length > 0 ? 0 : -1;
        DrawPreview();
        status.Text = rows.Length == 0 ? "Дефектов примыканий не найдено." : $"Дефектов примыканий {rows.Length}.";
        if (objects.NonPathWires > 0) status.Text += $" Медные фигуры без осевой линии {objects.NonPathWires}.";
    });

    private void UpdateButtons()
    {
        bool selected = !busy && review != null && Selected != null;
        locate.IsEnabled = preview.IsEnabled = selected;
        apply.IsEnabled = selected && plan?.SafeToApply == true;
    }

    private void Locate()
    {
        if (review == null || Selected is not { } row || busy) return;
        try { owner.ShowContact(review, row); Hide(); }
        catch (InvalidOperationException error) { status.Text = error.Message; }
    }

    private Task PreviewAsync() => RunAsync(async () =>
    {
        if (review == null || Selected is not { } row) return;
        plan = null;
        DrawPreview();
        status.Text = "Подбираю маршрут и проверяю зазоры и связность…";
        var result = await owner.PreviewContactAsync(review, row.Id);
        if (closed || Selected?.Id != row.Id) return;
        plan = result;
        status.Text = result.SafeToApply ? "Проверенный маршрут показан бирюзовым. Внесите его в черновик для применения."
            : "Для участка требуется ручная правка.";
        DrawPreview();
    });

    private void DrawPreview()
    {
        diagram.Children.Clear();
        if (review == null || plan?.SafeToApply != true || plan.Operations[0].Points is not { } points) return;
        var contact = plan.Contact;
        var wire = review.Board.Shapes.Single(shape => shape.Role == "wire" && shape.Id == plan.Operations[0].Id);
        Point2 center = contact.CenterMm ?? contact.AtMm;
        double width = diagram.ActualWidth, height = diagram.ActualHeight;
        double zoom = Math.Max(1, Math.Min(width / 9, height / 5));
        Point Project(Point2 point) => new(width / 2 + (point.X - center.X) * zoom, height / 2 - (point.Y - center.Y) * zoom);
        foreach (var (geometry, color) in new[] { (wire.Points, "#D9A278"), (points, "#80E0C7") })
        {
            diagram.Children.Add(new Polyline
            {
                Points = new PointCollection(geometry.Select(Project)), Stroke = Paint(color),
                StrokeThickness = Math.Max(1, wire.Width * zoom), StrokeStartLineCap = PenLineCap.Round,
                StrokeEndLineCap = PenLineCap.Round, StrokeLineJoin = PenLineJoin.Round
            });
        }
        var marker = new Ellipse { Width = 10, Height = 10, StrokeThickness = 1.5, Stroke = Paint("#FFEAA5") };
        Point at = Project(center);
        Canvas.SetLeft(marker, at.X - 5); Canvas.SetTop(marker, at.Y - 5);
        diagram.Children.Add(marker);
    }
}
