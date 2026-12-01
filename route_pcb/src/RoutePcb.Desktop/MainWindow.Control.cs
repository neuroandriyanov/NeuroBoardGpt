using System.IO;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public partial class MainWindow
{
    private bool boardEdited;
    private bool HasSessionChanges => boardEdited || routingId != null || routingStage == 2;
    private static string? ResolveDoPath(string dsn, string? requested)
    {
        if (requested != null) return requested;
        string adjacent = Path.ChangeExtension(dsn, ".do");
        return File.Exists(adjacent) ? adjacent : null;
    }

    private object UiState() => new
    {
        visible = IsVisible,
        windowState = WindowState.ToString().ToLowerInvariant(),
        search = new { query = SearchBox.Text, list = InspectorTabs.SelectedIndex == 1 ? "nets" : "components" },
        reportSelectedNet = reportWindow?.SelectedNet,
        selectedContact = SelectedContact(),
        panels = new
        {
            routingReport = reportWindow?.IsVisible == true,
            manualRouting = manualWindow?.IsVisible == true,
            rulesEditor = rulesEditor != null,
            boardEditor = boardEditWindow?.IsVisible == true,
            contacts = contactsWindow?.IsVisible == true
        },
        hasSessionChanges = HasSessionChanges
    };

    private object SetWindowState(string state)
    {
        switch (state)
        {
            case "hidden": Hide(); break;
            case "minimized": Show(); WindowState = System.Windows.WindowState.Minimized; break;
            case "normal": WindowState = System.Windows.WindowState.Normal; Show(); Activate(); break;
            case "maximized": WindowState = System.Windows.WindowState.Maximized; Show(); Activate(); break;
            default: throw new ArgumentException("Неизвестное состояние окна: " + state);
        }
        return Summary();
    }

    private object SetPanel(string panel, bool visible)
    {
        switch (panel)
        {
            case "routing_report":
                if (visible) ShowRoutingReport();
                else reportWindow?.Close();
                break;
            case "contacts":
                if (visible) ShowContactsWindow();
                else contactsWindow?.Close();
                break;
            case "manual":
                if (visible)
                {
                    if (routingState is not ("awaiting_help" or "manual" or "manual_search"))
                        throw new InvalidOperationException("Нет ручного сеанса трассировки.");
                    ShowManualWindow();
                }
                else manualWindow?.Hide();
                break;
            default: throw new ArgumentException("Неизвестное окно: " + panel);
        }
        return Summary();
    }

    private object SetSearch(string? query, string? list)
    {
        if (list is not (null or "components" or "nets")) throw new ArgumentException("Неизвестный список: " + list);
        if (list != null) InspectorTabs.SelectedIndex = list == "nets" ? 1 : 0;
        if (query != null) SearchBox.Text = query;
        revision++;
        return Summary();
    }

    private object PrepareClose(string? reportPath, bool discardChanges)
    {
        RequireRoutingIdle();
        if (loadGate.CurrentCount == 0 || rulesEditor != null)
            throw new InvalidOperationException("Дождитесь загрузки платы и завершите редактор правил.");
        if (reportPath != null)
        {
            if (routingStage != 2 || board?.DsnPath is not { } dsnPath || !Path.IsPathFullyQualified(reportPath) ||
                !Path.GetExtension(reportPath).Equals(".json", StringComparison.OrdinalIgnoreCase))
                throw new ArgumentException("Для восстановления укажите абсолютный путь отчёта этапа 2 (.json).");
            string? doPath = ResolveDoPath(dsnPath, board.DoPath);
            if (File.ReadAllText(dsnPath) != board.SourceText || (doPath == null ? "" : File.ReadAllText(doPath)) != board.Commands.SourceText)
                throw new InvalidOperationException("Исходные DSN или DO изменились. Восстановление такого отчёта невозможно.");
            reportPath = ExportRoutingReport(reportPath);
        }
        else if (HasSessionChanges && !discardChanges)
            throw new InvalidOperationException("В плате есть рабочие изменения. Укажите routingReportPath или явно передайте discardChanges.");
        return new { closing = true, routingReportPath = reportPath };
    }

    private object ExportPng(string path, int width)
    {
        if (!Path.IsPathFullyQualified(path) || !Path.GetExtension(path).Equals(".png", StringComparison.OrdinalIgnoreCase))
            throw new ArgumentException("Укажите абсолютный путь PNG.");
        if (width is < 320 or > 2400) throw new ArgumentException("Ширина PNG: от 320 до 2400 пикселей.");
        byte[] data = Snapshot(width);
        path = Path.GetFullPath(path);
        SaveOutput(path, temporary => File.WriteAllBytes(temporary, data));
        StatusText.Text = "Сохранено: " + path;
        return new { path, bytes = data.Length, width };
    }

    private static void SaveOutput(string path, Action<string> write)
    {
        string temporary = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            write(temporary);
            File.Move(temporary, path, true);
        }
        finally { if (File.Exists(temporary)) File.Delete(temporary); }
    }

    private (double? Width, double? Clearance, string? ClassName, bool Excluded) NetProperties(Net net)
    {
        var current = board!;
        var cls = current.Commands.Classes.LastOrDefault(c => c.Nets.Contains(net.Name));
        return (cls?.Width ?? net.Width ?? current.Width, cls?.Clearance ?? net.Clearance ?? current.Clearance,
            cls?.Name, current.Commands.ExcludedNets.Contains(net.Name));
    }

    private object InspectNet(string name)
    {
        var current = board!;
        var net = current.Nets.FirstOrDefault(n => n.Name == name) ?? throw new ArgumentException("Не найдена цепь " + name);
        var rules = NetProperties(net);
        return new
        {
            net.Name,
            net.Pins,
            rules.Width,
            rules.Clearance,
            doClass = rules.ClassName,
            rules.Excluded,
            pads = current.Components.SelectMany(c => c.Pads.Where(p => p.Net == name).Select(p => new
            {
                pin = c.Reference + "-" + p.Id,
                c.Reference,
                p.Id,
                p.Position,
                p.Padstack
            })).ToArray()
        };
    }
}
