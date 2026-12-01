using System.Globalization;
using System.IO;
using System.Text.Json;
using System.Windows;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public partial class MainWindow
{
    private RulesEditorWindow CreateRulesEditor()
    {
        RequireRoutingIdle();
        if (board == null || loadGate.CurrentCount == 0)
            throw new InvalidOperationException("Откройте плату и дождитесь её загрузки.");
        var editor = new RulesEditorWindow(board, ApplyRules) { Owner = this };
        rulesEditor = editor;
        editor.Closed += (_, _) => { if (rulesEditor == editor) rulesEditor = null; };
        return editor;
    }

    private void ShowRulesEditor(RulesEditorWindow editor)
    {
        if (rulesEditor != editor) return;
        try { editor.ShowDialog(); }
        finally { if (rulesEditor == editor) rulesEditor = null; }
    }

    private void EditRulesClick(object sender, RoutedEventArgs e)
    {
        if (rulesEditor != null) { rulesEditor.Activate(); return; }
        try { ShowRulesEditor(CreateRulesEditor()); }
        catch (Exception ex) { MessageBox.Show(this, ex.Message, "Редактор правил", MessageBoxButton.OK, MessageBoxImage.Warning); }
    }

    private object OpenRulesEditor()
    {
        if (rulesEditor != null) { rulesEditor.Activate(); return rulesEditor.Status(opening: true); }
        var editor = CreateRulesEditor();
        _ = Dispatcher.BeginInvoke(() =>
        {
            try { ShowRulesEditor(editor); }
            catch (Exception ex) { StatusText.Text = ex.Message; }
        });
        return editor.Status(opening: true);
    }

    private object RulesTool(string name, JsonElement args)
    {
        if (name == "pcb_rules_status") return rulesEditor?.Status() ?? new { active = false };
        var editor = rulesEditor ?? throw new InvalidOperationException("Сначала откройте редактор через pcb_open_rules_editor.");
        if (args.GetProperty("sessionId").GetString() != editor.SessionId || args.GetProperty("expectedRevision").GetInt32() != editor.Revision)
            throw new InvalidOperationException("Сеанс или версия правил изменились. Прочитайте pcb_rules_status.");
        switch (name)
        {
            case "pcb_rules_edit":
                string? tab = args.TryGetProperty("tab", out var tabValue) ? tabValue.GetString() : null;
                string? selectClass = args.TryGetProperty("selectClass", out var classValue) ? classValue.GetString() : null;
                editor.Edit(args.TryGetProperty("changes", out var changes) ? draft => ApplyRuleFields(draft, changes) : null,
                    tab, selectClass);
                return editor.Status();
            case "pcb_rules_save":
                string? path = args.TryGetProperty("savePath", out var p) ? p.GetString() : null;
                if (path != null && !Path.IsPathFullyQualified(path)) throw new ArgumentException("Укажите абсолютный путь DO.");
                editor.SaveTo(path);
                return Summary();
            case "pcb_rules_cancel":
                editor.Close();
                return new { active = false };
            default: throw new ArgumentException("Неизвестный инструмент редактора правил.");
        }
    }

    private void UpdateRules(JsonElement args)
    {
        RequireRoutingIdle();
        if (loadGate.CurrentCount == 0) throw new InvalidOperationException("Дождитесь загрузки платы.");
        if (rulesEditor != null) throw new InvalidOperationException("Открыт редактор правил. Используйте pcb_rules_edit и pcb_rules_save.");
        var source = board!;
        string path = args.TryGetProperty("savePath", out var p) ? p.GetString() ?? "" : source.DoPath ?? throw new ArgumentException("Укажите savePath для нового DO.");
        string? expected = source.DoPath != null ? source.Commands.SourceText : null;
        var edit = new DoEditor(expected ?? DoEditor.Create(source), source.Unit);
        ApplyRuleFields(edit, args);
        ApplyRules(RulesFile.SaveForBoard(source, path, edit.Build(), expected));
    }

    private static void ApplyRuleFields(DoEditor edit, JsonElement args)
    {
        static void Dimension(JsonElement a, string key, RuleValue field)
        {
            if (a.TryGetProperty(key, out var v)) field.Text = v.GetDouble().ToString("G17", CultureInfo.InvariantCulture);
        }
        if (args.TryGetProperty("classes", out var classes))
        {
            foreach (var cls in classes.EnumerateArray())
            {
                string name = cls.GetProperty("name").GetString() ?? "";
                var c = edit.Classes.SingleOrDefault(c => c.Name == name) ?? throw new ArgumentException("Не найден класс: " + name);
                Dimension(cls, "widthMm", c.Width);
                Dimension(cls, "clearanceMm", c.Clearance);
                if (cls.TryGetProperty("vias", out var vias))
                    c.Vias.Text = string.Join(' ', vias.EnumerateArray().Select(v => DoEditor.Quote(v.GetString() ?? "")));
            }
        }
        Dimension(args, "wireGridMm", edit.WireGrid);
        Dimension(args, "viaGridMm", edit.ViaGrid);
        if (args.TryGetProperty("attemptsPerNet", out var attempts)) edit.RoutingAttempts.Text = attempts.GetInt32().ToString(CultureInfo.InvariantCulture);
        if (args.TryGetProperty("onFailure", out var failure)) edit.OnRoutingFailure.Text = failure.GetString() ?? "";
        if (args.TryGetProperty("manualHelp", out var help)) edit.ManualHelp.Text = help.GetBoolean() ? "on" : "off";
        if (args.TryGetProperty("necking", out var neck)) edit.Necking.Text = neck.GetBoolean() ? "on" : "off";
        if (args.TryGetProperty("bestSave", out var best)) edit.BestSave.Text = best.GetBoolean() ? "on" : "off";
        if (args.TryGetProperty("steps", out var steps))
        {
            foreach (var step in steps.EnumerateArray())
            {
                int index = step.GetProperty("index").GetInt32();
                if (index < 0 || index >= edit.Steps.Count) throw new ArgumentException("Не найден проход: " + index);
                edit.Steps[index].Arguments.Text = step.GetProperty("arguments").GetString() ?? "";
            }
        }
    }
}
