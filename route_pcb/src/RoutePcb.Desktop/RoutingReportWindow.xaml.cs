using System.Windows;
using System.Windows.Controls;
using Microsoft.Win32;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public partial class RoutingReportWindow : Window
{
    private readonly Action<NetRouteEstimate?> preview;
    private readonly Action stop;
    private readonly Func<string, string> export;
    private int logCount = -1, rowCount = -1;
    private bool wasBusy, refreshing;
    public string? SelectedNet => (RoutesGrid.SelectedItem as NetRouteEstimate)?.Net;
    public RoutingReportWindow(Action<NetRouteEstimate?> preview, Action stop, Func<string, string> export)
    {
        this.preview = preview; this.stop = stop; this.export = export; InitializeComponent();
    }
    public void Refresh(string message, List<NetRouteEstimate> rows, List<RoutingLogEntry> log, bool busy, int stage)
    {
        StateText.Text = message; StopButton.IsEnabled = busy;
        StageTitle.Text = stage == 2 ? "Этап 2 · Прокладка трасс" : "Этап 1 · Порядок цепей";
        CountsText.Text = $"{(stage == 2 ? "Проложено" : "Рассчитано")}: {rows.Count(r => r.Status == "routed")} / {rows.Count}";
        if (rowCount != rows.Count || wasBusy != busy || stage == 2)
        {
            refreshing = true;
            string? selected = SelectedNet;
            RoutesGrid.ItemsSource = busy || stage == 2 ? rows.ToArray() : RoutingOrderCalculator.Sort(rows);
            RoutesGrid.SelectedItem = rows.FirstOrDefault(r => r.Net == selected);
            refreshing = false;
            rowCount = rows.Count; wasBusy = busy;
        }
        if (log.Count != logCount) { LogText.Text = string.Join('\n', log.Select(l => $"{l.Time:HH:mm:ss}  {l.Message}")); LogText.ScrollToEnd(); logCount = log.Count; }
    }
    public void SelectRoute(string? net)
    {
        if (SelectedNet == net) return;
        refreshing = true;
        try { RoutesGrid.SelectedItem = RoutesGrid.Items.OfType<NetRouteEstimate>().FirstOrDefault(row => row.Net == net); }
        finally { refreshing = false; }
    }
    private void RouteSelected(object sender, SelectionChangedEventArgs e) { if (!refreshing) preview(RoutesGrid.SelectedItem as NetRouteEstimate); }
    private void ClearClick(object sender, RoutedEventArgs e) => preview(null);
    private void StopClick(object sender, RoutedEventArgs e) => stop();
    private void ExportClick(object sender, RoutedEventArgs e)
    {
        var dialog = new SaveFileDialog { Filter = "Полный отчёт JSON|*.json|Таблица CSV|*.csv", FileName = "routing-report", AddExtension = true };
        if (dialog.ShowDialog(this) != true) return;
        try { export(dialog.FileName); }
        catch (Exception ex) { MessageBox.Show(this, ex.Message, "Отчёт трассировки", MessageBoxButton.OK, MessageBoxImage.Warning); }
    }
}
