using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using Microsoft.Win32;
using RoutePcb.Core;

namespace RoutePcb.Desktop;

public partial class RulesEditorWindow : Window
{
    private readonly Board original;
    private readonly DoEditor editor;
    private readonly string? expectedText;
    private readonly Action<Board> apply;
    public string SessionId { get; } = Guid.NewGuid().ToString("N");
    public int Revision => editor.Revision;

    public RulesEditorWindow(Board board, Action<Board> apply)
    {
        original = board;
        this.apply = apply;
        // Re-read on opening, so changes made outside the app are not overwritten by stale UI data.
        expectedText = board.DoPath != null ? File.ReadAllText(board.DoPath) : null;
        editor = new DoEditor(expectedText ?? DoEditor.Create(board), board.Unit);
        InitializeComponent(); DataContext = editor;
        FileNameText.Text = board.DoPath == null ? "Новые правила" : Path.GetFileName(board.DoPath);
        ClassList.ItemsSource = editor.Classes;
        ViasEditor.ItemsSource = (board.Source.Node("structure")?.Node("via")?.Values ?? []).Select(DoEditor.Quote).ToArray();
        if (editor.Classes.Count > 0) ClassList.SelectedIndex = 0;
        ClassFields.IsEnabled = editor.Classes.Count > 0;
        SyncFlags();
    }
    private static bool? Flag(string value) => value.ToLowerInvariant() switch { "on" => true, "off" => false, _ => null };
    private void SyncFlags()
    {
        NeckingToggle.IsChecked = Flag(editor.Necking.Text);
        BestSaveToggle.IsChecked = Flag(editor.BestSave.Text);
    }
    public object Status(bool opening = false) => new
    {
        opening,
        active = true,
        sessionId = SessionId,
        revision = Revision,
        dirty = editor.HasChanges,
        original.DoPath,
        tab = RulesTabs.SelectedIndex == 1 ? "routing" : "classes",
        selectedClass = (ClassList.SelectedItem as EditableNetClass)?.Name,
        classes = editor.Classes.Select(c => new { c.Name, c.Nets, widthMmText = c.Width.Text, clearanceMmText = c.Clearance.Text, viasText = c.Vias.Text }).ToArray(),
        wireGridMmText = editor.WireGrid.Text,
        viaGridMmText = editor.ViaGrid.Text,
        necking = Flag(editor.Necking.Text),
        bestSave = Flag(editor.BestSave.Text),
        attemptsPerNetText = editor.RoutingAttempts.Text,
        onFailure = editor.OnRoutingFailure.Text,
        manualHelp = Flag(editor.ManualHelp.Text),
        steps = editor.Steps.Select((s, index) => new { index, s.Command, arguments = s.Arguments.Text }).ToArray(),
        viaStyles = original.ViaStyles.Select(v => v.Name).ToArray()
    };
    public void Edit(Action<DoEditor>? update, string? tab, string? selectClass)
    {
        int? selectedTab = tab switch
        {
            null => selectClass == null ? null : 0,
            "classes" => 0,
            "routing" => 1,
            _ => throw new ArgumentException("Неизвестная вкладка: " + tab)
        };
        var cls = selectClass == null ? null : (editor.Classes.SingleOrDefault(c => c.Name == selectClass)
            ?? throw new ArgumentException("Не найден класс: " + selectClass));
        if (update != null)
        {
            editor.ApplyChanges(update);
            SyncFlags();
            ErrorText.Visibility = Visibility.Collapsed;
        }
        if (cls != null) ClassList.SelectedItem = cls;
        if (selectedTab is { } index) RulesTabs.SelectedIndex = index;
    }
    public void SaveTo(string? path)
    {
        path ??= original.DoPath ?? throw new ArgumentException("Укажите savePath для нового DO.");
        StepsGrid.CommitEdit();
        apply(RulesFile.SaveForBoard(original, path, editor.Build(), expectedText));
        Close();
    }
    private void ClassChanged(object sender, SelectionChangedEventArgs e) { if (ClassFields != null) ClassFields.DataContext = ClassList.SelectedItem; }
    private void FlagChanged(object sender, RoutedEventArgs e)
    {
        var field = ReferenceEquals(sender, NeckingToggle) ? editor.Necking : editor.BestSave;
        var checkbox = (CheckBox)sender;
        if (checkbox.IsChecked == null) checkbox.IsChecked = false;
        field.Text = checkbox.IsChecked == true ? "on" : "off";
    }
    private void SaveClick(object sender, RoutedEventArgs e) => Save(false);
    private void SaveAsClick(object sender, RoutedEventArgs e) => Save(true);
    private void Save(bool saveAs)
    {
        try
        {
            string? path = original.DoPath;
            if (saveAs || path == null)
            {
                StepsGrid.CommitEdit();
                editor.Build();
                var dialog = new SaveFileDialog { Title = "Сохранить правила", Filter = "Правила DO (*.do)|*.do", DefaultExt = ".do", AddExtension = true, FileName = path == null ? Path.GetFileNameWithoutExtension(original.Name) + ".do" : Path.GetFileName(path), InitialDirectory = Path.GetDirectoryName(path ?? original.DsnPath) };
                if (dialog.ShowDialog(this) != true) return;
                path = dialog.FileName;
            }
            SaveTo(path);
        }
        catch (Exception ex) when (ex is FormatException or IOException or UnauthorizedAccessException or ArgumentException)
        {
            ErrorText.Text = ex.Message; ErrorText.Visibility = Visibility.Visible;
        }
    }
    private void OnKeyDown(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.S && Keyboard.Modifiers == ModifierKeys.Control) { Save(false); e.Handled = true; }
    }
}
