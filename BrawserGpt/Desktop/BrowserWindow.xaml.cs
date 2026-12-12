using System.IO;
using System.Text.Json;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.Wpf;

namespace BrawserGpt;

public partial class BrowserWindow : Window
{
    internal static readonly JsonSerializerOptions Wire = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
    private readonly string _profile;
    private readonly string? _fixtures;
    private readonly DispatcherTimer _inspectTimer;
    private readonly List<BrowserTab> _tabs = [];
    private CoreWebView2Environment? _environment;
    private Task<CoreWebView2Environment>? _environmentStart;
    private BrowserTab _active = null!;
    private ManualMode? _manual;
    private string? _operation;
    private string _status = "Выберите магазин или откройте веб-адрес.";
    private bool _inspecting;
    private bool _closed;
    private long _selection;

    private sealed class BrowserTab
    {
        public string Id { get; } = Guid.NewGuid().ToString("N")[..12];
        public WebView2? View;
        public Task? Starting;
        public CoreWebView2? Core => View?.CoreWebView2;
        public string? Error;
        public bool Loading;
        public ulong NavigationId;
        public long Revision;
        public Uri? Uri => View?.Source;
        public bool Empty => Uri is null || Uri.Scheme == "about";
        public string Title => string.IsNullOrWhiteSpace(Core?.DocumentTitle) ? (Empty ? "Новая вкладка" : Uri!.Host) : Core.DocumentTitle;
        public required Button Button;
        public required DockPanel Header;
    }

    private sealed record ManualMode(BrowserTab Tab, string Reason, long? ReadyRevision = null);
    private sealed class BrowserIssue(string code, string message) : Exception(message)
    {
        public string Code { get; } = code;
    }

    public BrowserWindow(string data, string? fixtures)
    {
        _profile = Path.Combine(data, "profile");
        _fixtures = fixtures;
        InitializeComponent();
        AddTab();
        _inspectTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
        _inspectTimer.Tick += InspectActive;
        _inspectTimer.Start();
    }

    private BrowserTab AddTab()
    {
        var button = new Button { Padding = new Thickness(11, 5, 7, 5), MaxWidth = 200, Height = 32 };
        var close = new Button { Content = "×", FontSize = 17, Width = 26, Height = 32, Padding = new Thickness(0) };
        var header = new DockPanel { Margin = new Thickness(0, 0, 6, 0) };
        DockPanel.SetDock(close, Dock.Right);
        header.Children.Add(close);
        header.Children.Add(button);
        var tab = new BrowserTab { Button = button, Header = header };
        AutomationProperties.SetAutomationId(button, "Tab-" + tab.Id);
        AutomationProperties.SetName(close, "Закрыть вкладку");
        button.Click += (_, _) => SelectTab(tab);
        close.Click += (_, _) => CloseTab(tab);
        _tabs.Add(tab);
        TabStrip.Children.Add(header);
        SelectTab(tab);
        return tab;
    }

    private void SelectTab(BrowserTab tab)
    {
        if (_active != tab)
        {
            _active = tab;
            _selection++;
            Address.Text = tab.Empty ? "" : tab.Uri!.AbsoluteUri;
        }
        UpdateUi();
    }

    private void CloseTab(BrowserTab tab)
    {
        int index = _tabs.IndexOf(tab);
        if (index < 0) return;
        InvalidatePreview(tab);
        _tabs.RemoveAt(index);
        TabStrip.Children.Remove(tab.Header);
        if (tab.View is { } view)
        {
            Viewport.Children.Remove(view);
            view.Dispose();
        }
        if (_tabs.Count == 0) AddTab();
        else if (_active == tab) SelectTab(_tabs[Math.Min(index, _tabs.Count - 1)]);
        else UpdateUi();
    }

    private void UpdateUi()
    {
        if (_closed) return;
        foreach (var tab in _tabs)
        {
            if (tab.View is { } view)
                view.Visibility = tab == _active ? Visibility.Visible : Visibility.Hidden;
            tab.Button.Content = new TextBlock { Text = tab.Title, TextTrimming = TextTrimming.CharacterEllipsis };
            tab.Button.ToolTip = tab.Title;
            tab.Button.Background = (Brush)FindResource(tab == _active ? "Panel" : "Header");
            tab.Button.BorderBrush = (Brush)FindResource(tab == _active ? "Mint" : "Divider");
        }
        Home.Visibility = _active.Empty && !_active.Loading ? Visibility.Visible : Visibility.Collapsed;
        BackButton.IsEnabled = _active.Core?.CanGoBack == true;
        ForwardButton.IsEnabled = _active.Core?.CanGoForward == true;
        RefreshButton.IsEnabled = !_active.Empty || _active.Loading;
        RefreshButton.Content = _active.Loading ? "\uE711" : "\uE72C";
        RefreshButton.ToolTip = _active.Loading ? "Остановить загрузку" : "Обновить";
        AutomationProperties.SetName(RefreshButton, RefreshButton.ToolTip.ToString());
        ModeText.Text = _manual is not null ? "Ручной режим" : _operation is not null ? "MCP работает" : "MCP готов";
        ModeText.Foreground = ModeDot.Fill = (Brush)FindResource(_manual is null ? "Mint" : "Warning");
        ManualButton.IsEnabled = _manual is null;
        ManualBanner.Visibility = _manual is null ? Visibility.Collapsed : Visibility.Visible;
        if (_manual is { } manual)
        {
            ManualText.Text = DescribeManual(manual);
            OpenCheckButton.Content = manual.Reason == "captcha" ? "К вкладке проверки" : "Вернуться во вкладку";
            OpenCheckButton.Visibility = _tabs.Contains(manual.Tab) && manual.Tab != _active
                ? Visibility.Visible : Visibility.Collapsed;
            ResumeButton.IsEnabled = CanResume(manual);
        }
        UpdatePreviewUi();
        TabCount.Text = $"Вкладок {_tabs.Count}";
        StatusText.Text = _active.Loading ? "Загрузка страницы…" : _active.Error ?? _status;
    }

    private Task EnsureViewAsync(BrowserTab tab) => tab.Starting ??= CreateViewAsync(tab);

    private async Task CreateViewAsync(BrowserTab tab)
    {
        try
        {
            _environment = await (_environmentStart ??= CoreWebView2Environment.CreateAsync(userDataFolder: _profile));
            if (!_tabs.Contains(tab)) throw new BrowserIssue("tab_closed", "Вкладка закрыта.");
            var view = new WebView2 { Visibility = tab == _active ? Visibility.Visible : Visibility.Hidden };
            tab.View = view;
            Viewport.Children.Insert(0, view);
            await view.EnsureCoreWebView2Async(_environment);
            var core = view.CoreWebView2;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.IsWebMessageEnabled = false;
            if (_fixtures is not null)
                foreach (var shop in Stores)
                    core.SetVirtualHostNameToFolderMapping(shop.FixtureHost, _fixtures, CoreWebView2HostResourceAccessKind.DenyCors);
            core.NavigationStarting += (_, e) =>
            {
                if (!Uri.TryCreate(e.Uri, UriKind.Absolute, out var uri) || !WebAddress(uri))
                {
                    e.Cancel = true;
                    tab.Error = "Поддерживаются адреса HTTP и HTTPS.";
                    tab.Loading = false;
                    UpdateUi();
                    return;
                }
                tab.Loading = true;
                tab.NavigationId = e.NavigationId;
                tab.Error = null;
                tab.Revision++;
                InvalidatePreview(tab);
                if (tab == _active && ProtectedUrl(uri) is { } reason) BeginManual(tab, reason);
                UpdateUi();
            };
            core.SourceChanged += (_, _) =>
            {
                tab.Revision++;
                InvalidatePreview(tab);
                if (tab == _active) Address.Text = core.Source;
                UpdateUi();
            };
            core.NavigationCompleted += (_, e) =>
            {
                if (e.NavigationId != tab.NavigationId) return;
                tab.Loading = false;
                tab.Error = e.IsSuccess ? null : $"Страница не загрузилась ({e.WebErrorStatus}).";
                UpdateUi();
            };
            core.HistoryChanged += (_, _) => UpdateUi();
            core.DocumentTitleChanged += (_, _) => UpdateUi();
            core.NewWindowRequested += (_, e) =>
            {
                e.Handled = true;
                if (Uri.TryCreate(e.Uri, UriKind.Absolute, out var uri) && WebAddress(uri))
                    _ = UiAsync(() => GoAsync(AddTab(), uri));
            };
        }
        catch
        {
            if (tab.View is { } view)
            {
                Viewport.Children.Remove(view);
                view.Dispose();
                tab.View = null;
            }
            if (_environmentStart?.IsFaulted == true) _environmentStart = null;
            tab.Starting = null;
            throw;
        }
    }

    private static bool WebAddress(Uri uri) => uri.Scheme is "http" or "https" && string.IsNullOrEmpty(uri.UserInfo);

    private static Uri ParseAddress(string input, bool addScheme = false)
    {
        string text = input.Trim();
        if (addScheme && text.Length > 0 && !text.Contains("://", StringComparison.Ordinal))
            text = "https://" + text;
        if (!Uri.TryCreate(text, UriKind.Absolute, out var uri) || !WebAddress(uri))
            throw new BrowserIssue("invalid_url", "Укажите адрес HTTP или HTTPS.");
        return uri;
    }

    private async Task GoAsync(BrowserTab tab, Uri uri, bool fromMcp = false)
    {
        await EnsureViewAsync(tab);
        if (fromMcp)
        {
            EnsureActive(tab);
            EnsureMcp();
        }
        tab.Loading = true;
        tab.Error = null;
        try { tab.Core!.Navigate(uri.AbsoluteUri); }
        catch { tab.Loading = false; throw; }
        UpdateUi();
    }

    private void EnsureActive(BrowserTab tab)
    {
        if (_active != tab || !_tabs.Contains(tab))
            throw new BrowserIssue("tab_changed", "Пользователь переключил или закрыл вкладку. Проверьте состояние браузера.");
    }

    private async Task WaitReadyAsync(BrowserTab tab)
    {
        var until = Environment.TickCount64 + 18_000;
        while (true)
        {
            EnsureActive(tab);
            EnsureMcp();
            if (!tab.Loading) break;
            if (Environment.TickCount64 >= until)
                throw new BrowserIssue("loading", "Страница ещё загружается. Проверьте browser_info или остановите загрузку.");
            await Task.Delay(100);
        }
        if (tab.Error is { } error) throw new BrowserIssue("navigation_failed", error);
    }

    private void BeginManual(BrowserTab tab, string reason)
    {
        if (_manual is not null) return;
        _manual = new ManualMode(tab, reason);
        ClearPreview();
        if (reason == "captcha") SelectTab(tab);
        else UpdateUi();
        ShowBrowser();
    }

    private static string ManualMessage(string reason) => reason switch
    {
        "captcha" => "Пройдите проверку на сайте и вернитесь в каталог или корзину.",
        "account" => "Завершите вход в браузере и вернитесь в каталог или корзину.",
        "checkout" => "Оформление и оплата выполняются в браузере. Для возврата к закупкам откройте каталог или корзину.",
        _ => "Управление передано человеку. Нажмите «Продолжить MCP», когда закончите."
    };

    private BrowserTab ManualTab(ManualMode manual) => _tabs.Contains(manual.Tab) ? manual.Tab : _active;

    private bool CanResume(ManualMode manual) => _operation is null && manual.Tab == _active &&
        manual.ReadyRevision == _active.Revision && !_active.Loading && _active.Error is null;

    private string DescribeManual(ManualMode manual) => CanResume(manual)
        ? "Нажмите «Продолжить MCP», чтобы вернуться к закупке."
        : ManualMessage(manual.Reason);

    private void EnsureMcp()
    {
        if (_manual is { } manual) throw new BrowserIssue("manual_required", DescribeManual(manual));
    }

    private async void InspectActive(object? sender, EventArgs e)
    {
        if (_operation is not null || _inspecting || _active.Loading || _active.Error is not null) return;
        var tab = _active;
        var manual = _manual;
        if (manual is null ? tab.Empty : ManualTab(manual) != tab) return;
        _inspecting = true;
        try
        {
            if (manual is null) await DetectManualAsync(tab);
            else await CheckManualAsync(tab, manual);
        }
        catch (Exception error) when (error is BrowserIssue or InvalidOperationException or System.Runtime.InteropServices.COMException) { }
        finally { _inspecting = false; }
    }

    private async Task CheckManualAsync(BrowserTab tab, ManualMode manual)
    {
        long revision = tab.Revision;
        string? reason = await ProtectedPageAsync(tab);
        if (_manual != manual || _active != tab || tab.Revision != revision || tab.Loading) return;
        var current = new ManualMode(tab, reason ?? manual.Reason, reason is null ? revision : null);
        if (current == manual) return;
        _manual = current;
        UpdateUi();
    }

    private async Task ResumeAsync()
    {
        if (_manual is not { } manual || !CanResume(manual)) return;
        var tab = manual.Tab;
        string? reason = await ProtectedPageAsync(tab);
        if (_manual != manual || !CanResume(manual)) return;
        if (reason is not null)
        {
            _manual = new ManualMode(tab, reason);
            throw new BrowserIssue("manual_required", ManualMessage(reason));
        }
        _manual = null;
        _status = "Управление MCP возобновлено.";
        UpdateUi();
    }

    private void ShowBrowser()
    {
        if (!IsVisible) Show();
        if (WindowState == WindowState.Minimized) WindowState = WindowState.Normal;
        Activate();
    }

    private void ShowManualTab()
    {
        ShowBrowser();
        if (_manual is not { } manual) return;
        var tab = ManualTab(manual);
        SelectTab(tab);
        tab.View?.Focus();
    }

    internal void ReportConnectionError()
    {
        _status = "Не удалось запустить локальный канал MCP.";
        UpdateUi();
    }

    protected override void OnClosed(EventArgs e)
    {
        _closed = true;
        _inspectTimer.Stop();
        foreach (var tab in _tabs) tab.View?.Dispose();
        base.OnClosed(e);
    }

    private async Task UiAsync(Func<Task> action)
    {
        try { await action(); }
        catch (Exception error) { _status = error.Message; }
        finally { UpdateUi(); }
    }

    private void NewTabClick(object sender, RoutedEventArgs e) { AddTab(); Address.Focus(); }
    private void BackClick(object sender, RoutedEventArgs e) => History(_active, "back");
    private void ForwardClick(object sender, RoutedEventArgs e) => History(_active, "forward");
    private void RefreshClick(object sender, RoutedEventArgs e) => History(_active, _active.Loading ? "stop" : "reload");
    private void ManualClick(object sender, RoutedEventArgs e) => BeginManual(_active, "requested");
    private void OpenCheckClick(object sender, RoutedEventArgs e) => ShowManualTab();
    private async void ResumeClick(object sender, RoutedEventArgs e) => await UiAsync(ResumeAsync);
    private async void AddressClick(object sender, RoutedEventArgs e) => await OpenAddressAsync();
    private async void AddressKey(object sender, KeyEventArgs e)
    {
        if (e.Key != Key.Enter) return;
        e.Handled = true;
        await OpenAddressAsync();
    }
    private Task OpenAddressAsync() => UiAsync(() => GoAsync(_active, ParseAddress(Address.Text, true)));

    private async void StoreClick(object sender, RoutedEventArgs e)
    {
        var store = StoreById((string)((Button)sender).Tag);
        await UiAsync(() => GoAsync(FocusStore(store), ShopUri(store, "/")));
    }
    private async void PromelecClick(object sender, RoutedEventArgs e) => await UiAsync(async () =>
    {
        var tab = _tabs.FirstOrDefault(tab => tab.Uri?.IdnHost is "www.promelec.ru" or "promelec.ru");
        if (tab is not null)
            SelectTab(tab);
        else
            await GoAsync(_active.Empty ? _active : AddTab(), new Uri("https://www.promelec.ru/"));
    });

    private async void CartClick(object sender, RoutedEventArgs e)
    {
        var store = StoreById((string)((Button)sender).Tag);
        await UiAsync(() => GoAsync(CartTab(store), CartUri(store)));
    }
    private async void SearchClick(object sender, RoutedEventArgs e) => await SearchUiAsync((string)((Button)sender).Tag);
    private async void SearchKey(object sender, KeyEventArgs e)
    {
        if (e.Key != Key.Enter) return;
        e.Handled = true;
        await SearchUiAsync("chipdip");
    }
    private Task SearchUiAsync(string id) => UiAsync(() =>
    {
        var store = StoreById(id);
        return GoAsync(FocusStore(store), SearchUri(store, PartQuery.Text.Trim()));
    });

    private void BrowserKeys(object sender, KeyEventArgs e)
    {
        if (Keyboard.Modifiers != ModifierKeys.Control) return;
        switch (e.Key)
        {
            case Key.L: Address.Focus(); Address.SelectAll(); break;
            case Key.T: AddTab(); Address.Focus(); break;
            case Key.W: CloseTab(_active); break;
            default: return;
        }
        e.Handled = true;
    }

    private void History(BrowserTab tab, string direction)
    {
        var core = tab.Core;
        if (core is null) return;
        switch (direction)
        {
            case "back" when core.CanGoBack: core.GoBack(); break;
            case "forward" when core.CanGoForward: core.GoForward(); break;
            case "reload": core.Reload(); break;
            case "stop": core.Stop(); break;
        }
    }
}
