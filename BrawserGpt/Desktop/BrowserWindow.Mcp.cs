using System.IO;
using System.Reflection;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Microsoft.Web.WebView2.Core;

namespace BrawserGpt;

public partial class BrowserWindow
{
    private static readonly Lazy<string> Script = new(() =>
        "(() => {\n" + Resource("AliExpressDom").Replace("export function ", "function ", StringComparison.Ordinal) +
        "\n" + Resource("PageTools") + "\nreturn dispatch(");

    private static string Resource(string name)
    {
        using var reader = new StreamReader(Assembly.GetExecutingAssembly().GetManifestResourceStream(name)!);
        return reader.ReadToEnd();
    }

    private static string? ProtectedUrl(Uri uri)
    {
        if (Regex.IsMatch(uri.AbsolutePath, @"_____tmd_____|/(?:captcha|challenge|verify-human)(?:[/.]|$)", RegexOptions.IgnoreCase) ||
            uri.IdnHost.StartsWith("captcha.", StringComparison.Ordinal))
            return "captcha";
        if (Regex.IsMatch(uri.AbsolutePath, @"/(?:checkout|payment|pay|order|orders|billing)(?:[/.]|$)", RegexOptions.IgnoreCase) ||
            Regex.IsMatch(uri.IdnHost, @"^(?:pay|payment|checkout)\."))
            return "checkout";
        if (Regex.IsMatch(uri.AbsolutePath, @"/(?:login|sign-in|signin|logon|account|passport|oauth|auth)(?:[/.]|$)", RegexOptions.IgnoreCase) ||
            Regex.IsMatch(uri.IdnHost, @"^(?:login|passport|auth|accounts)\."))
            return "account";
        return null;
    }

    private async Task<JsonElement> ExecuteAsync(BrowserTab tab, string operation, Store? store = null,
        object? fields = null, bool requiresMcp = true)
    {
        var uri = tab.Uri ?? throw new BrowserIssue("no_page", "Откройте страницу во вкладке.");
        if (requiresMcp) EnsureMcp();
        EnsureActive(tab);
        long revision = tab.Revision;
        long selection = _selection;
        var args = new Dictionary<string, object?>
        {
            ["expected_url"] = uri.AbsoluteUri,
            ["operation"] = operation,
            ["store"] = store?.Id,
            ["origin"] = store is null ? null : uri.GetLeftPart(UriPartial.Authority),
            ["cart_path"] = store is null ? null : CartUri(store).AbsolutePath
        };
        if (fields is not null)
            foreach (var field in JsonSerializer.SerializeToElement(fields, Wire).EnumerateObject())
                args[field.Name] = field.Value;
        string script = Script.Value + JsonSerializer.Serialize(args, Wire) + ");\n})()";
        using var result = JsonDocument.Parse(await tab.Core!.ExecuteScriptAsync(script));
        EnsureActive(tab);
        if (tab.Revision != revision || selection != _selection)
            throw new BrowserIssue("page_changed", "Страница изменилась во время операции. Прочтите её заново.");
        return result.RootElement.Clone();
    }

    private async Task<string?> ProtectedPageAsync(BrowserTab tab)
    {
        if (tab.Empty || tab.Core is null) return null;
        if (ProtectedUrl(tab.Uri!) is { } reason) return reason;
        if (tab.Error is not null) return null;
        var result = await ExecuteAsync(tab, "guard", requiresMcp: false);
        if (result.ValueKind == JsonValueKind.Object)
        {
            if (result.TryGetProperty("manual", out var manual)) return manual.GetString();
            if (result.TryGetProperty("data", out var data) && data.ValueKind == JsonValueKind.True) return null;
        }
        throw new BrowserIssue("page_changed", "Страница изменилась во время проверки. Дождитесь загрузки.");
    }

    private async Task DetectManualAsync(BrowserTab tab)
    {
        if (await ProtectedPageAsync(tab) is { } reason) BeginManual(tab, reason);
    }

    private async Task BeforeActionAsync(BrowserTab tab)
    {
        EnsureMcp();
        if (!tab.Empty && !tab.Loading)
            await DetectManualAsync(tab);
        EnsureMcp();
    }

    private async Task<JsonElement> ReadDomAsync(BrowserTab tab, string operation, Store? store = null, object? input = null)
    {
        await WaitReadyAsync(tab);
        if (tab.Empty) throw new BrowserIssue("no_page", "Откройте страницу во вкладке.");
        if (ProtectedUrl(tab.Uri!) is { } reason) BeginManual(tab, reason);
        EnsureMcp();
        if (store is not null && StoreFor(tab.Uri) != store)
            throw new BrowserIssue("store_changed", $"Открытая страница не принадлежит магазину {store.Label}.");
        var root = await ExecuteAsync(tab, operation, store, input);
        if (root.ValueKind == JsonValueKind.Object && root.TryGetProperty("manual", out var manual))
            BeginManual(tab, manual.GetString() ?? "requested");
        EnsureMcp();
        if (root.ValueKind != JsonValueKind.Object || !root.TryGetProperty("data", out var data))
            throw new BrowserIssue("page_unavailable", "Страница изменилась или пока недоступна. Прочтите её заново.");
        return data;
    }

    private static string? TextArg(JsonElement args, string name) => args.TryGetProperty(name, out var item) ? item.GetString() : null;
    private static int IntArg(JsonElement args, string name, int fallback) =>
        args.TryGetProperty(name, out var item) ? item.GetInt32() : fallback;

    private BrowserTab TabArg(JsonElement args)
    {
        string? id = TextArg(args, "tab_id");
        if (id is null) return _active;
        return _tabs.FirstOrDefault(tab => tab.Id == id) ??
            throw new BrowserIssue("tab_not_found", "Вкладка уже закрыта. Получите актуальные идентификаторы через browser_info.");
    }

    private object BrowserState() => new
    {
        running = true,
        window_pid = Environment.ProcessId,
        window_visible = IsVisible && WindowState != WindowState.Minimized,
        mode = _manual is null ? "mcp" : "manual",
        manual = _manual is not { } manual ? null : new
        {
            tab_id = ManualTab(manual).Id,
            reason = manual.Reason,
            ready_to_resume = CanResume(manual),
            message = DescribeManual(manual)
        },
        operation = _operation,
        active_tab_id = _active.Id,
        tabs = _tabs.Select(tab =>
        {
            bool restricted = tab.Uri is { } uri && (ProtectedUrl(uri) is not null || _manual?.Tab == tab);
            return new
            {
                tab_id = tab.Id,
                revision = tab.Revision,
                title = restricted ? null : tab.Title,
                url = tab.Empty ? null : tab.Uri!.GetLeftPart(restricted ? UriPartial.Authority : UriPartial.Path),
                store = StoreFor(tab.Uri)?.Id,
                loading = tab.Loading,
                error = tab.Error,
                can_go_back = tab.Core?.CanGoBack == true,
                can_go_forward = tab.Core?.CanGoForward == true,
                zoom = tab.View?.ZoomFactor ?? 1
            };
        }).ToArray(),
        preview_id = _preview?.Id
    };

    private object Success(object? data = null) => new { ok = true, data, state = BrowserState() };
    private object Failed(string code, string message) => new { ok = false, code, message, state = BrowserState() };

    internal async Task<object> InvokeAsync(string method, JsonElement args)
    {
        try
        {
            switch (method)
            {
                case "browser_info":
                    if (_operation is null && _manual is null && !_active.Loading)
                    {
                        try { await DetectManualAsync(_active); }
                        catch (BrowserIssue error) when (error.Code is "page_changed" or "tab_changed") { }
                    }
                    return Success();
                case "browser_show":
                    if (args.TryGetProperty("manual_tab", out var manualTab) && manualTab.ValueKind == JsonValueKind.True)
                        ShowManualTab();
                    else
                        ShowBrowser();
                    return Success();
                case "browser_close":
                    EnsureMcp();
                    if (_operation is not null) throw new BrowserIssue("busy", "Дождитесь завершения операции в браузере.");
                    return Success(new { closing = true });
                case "browser_handoff":
                    BeginManual(_active, "requested");
                    return Success();
                case "browser_stop":
                    EnsureMcp();
                    History(_active, "stop");
                    return Success();
            }
            return await RunOperationAsync(method, () => DispatchAsync(method, args));
        }
        catch (BrowserIssue issue) { return Failed(issue.Code, issue.Message); }
        catch (Exception error) { return Failed("browser_error", error.Message); }
    }

    private async Task<object> RunOperationAsync(string method, Func<Task<object?>> run)
    {
        EnsureMcp();
        if (_operation is not null) throw new BrowserIssue("busy", "Браузер выполняет другую операцию. Проверьте browser_info.");
        _operation = method;
        UpdateUi();
        object? result;
        try
        {
            await BeforeActionAsync(_active);
            result = await run();
        }
        finally
        {
            _operation = null;
            UpdateUi();
        }
        return Success(result);
    }

    private async Task<object?> DispatchAsync(string method, JsonElement args)
    {
        switch (method)
        {
            case "browser_tab":
                switch (TextArg(args, "action"))
                {
                    case "open": AddTab(); break;
                    case "select": SelectTab(TabArg(args)); await BeforeActionAsync(_active); break;
                    case "close": CloseTab(TabArg(args)); break;
                    default: throw new BrowserIssue("invalid_action", "Укажите open, select или close.");
                }
                return null;
            case "browser_navigate":
                var target = ParseAddress(TextArg(args, "url") ?? "");
                if (ProtectedUrl(target) is not null)
                    throw new BrowserIssue("manual_navigation", "Откройте эту страницу вручную через адресную строку.");
                var tab = await FocusAsync(args);
                await GoAsync(tab, target, fromMcp: true);
                return null;
            case "browser_history":
                History(await FocusAsync(args), TextArg(args, "action") ?? "");
                return null;
            case "browser_page":
                var current = _active;
                await WaitReadyAsync(current);
                return current.Empty ? new { home = true } : await ReadDomAsync(current, "page");
            case "browser_scroll":
                return await ReadDomAsync(_active, "scroll", input: new { pixels = IntArg(args, "pixels", 600) });
            case "browser_zoom":
                if (_active.View is not { } view) throw new BrowserIssue("no_page", "Откройте страницу во вкладке.");
                view.ZoomFactor = IntArg(args, "percent", 100) / 100d;
                return new { zoom = view.ZoomFactor };
            case "browser_screenshot":
                return await ScreenshotAsync();
            case "shop_search":
                return await SearchAsync(StoreById(TextArg(args, "store")), TextArg(args, "query") ?? "", IntArg(args, "limit", 16));
            case "shop_product":
                return await OpenProductAsync(TextArg(args, "url"));
            case "shop_select":
                return await SelectProductOptionsAsync(args);
            case "shop_cart":
                return await ReadCartAsync(StoreById(TextArg(args, "store")));
            case "shop_cart_add":
                if (TextArg(args, "preview_id") is { } id) return await CommitAsync(id);
                return await PreviewAsync();
            case "shop_cart_cancel":
                ClearPreview();
                return null;
            default:
                throw new BrowserIssue("unknown_tool", "Инструмент не найден.");
        }
    }

    private async Task<BrowserTab> FocusAsync(JsonElement args)
    {
        var tab = TabArg(args);
        SelectTab(tab);
        await BeforeActionAsync(tab);
        return tab;
    }

    private async Task<object> ScreenshotAsync()
    {
        if (!IsVisible || WindowState == WindowState.Minimized)
            throw new BrowserIssue("window_hidden", "Покажите окно через browser_show.");
        var tab = _active;
        await WaitReadyAsync(tab);
        using var buffer = new MemoryStream();
        if (tab.Empty)
        {
            var scale = VisualTreeHelper.GetDpi(Viewport);
            var bitmap = new RenderTargetBitmap((int)Math.Ceiling(Viewport.ActualWidth * scale.DpiScaleX),
                (int)Math.Ceiling(Viewport.ActualHeight * scale.DpiScaleY), scale.PixelsPerInchX, scale.PixelsPerInchY,
                PixelFormats.Pbgra32);
            var preview = new DrawingVisual();
            using (var context = preview.RenderOpen())
            {
                var size = new Size(Viewport.ActualWidth, Viewport.ActualHeight);
                context.DrawRectangle(new VisualBrush(Viewport), null, new Rect(size));
            }
            bitmap.Render(preview);
            var encoder = new PngBitmapEncoder();
            encoder.Frames.Add(BitmapFrame.Create(bitmap));
            encoder.Save(buffer);
        }
        else
        {
            await ReadDomAsync(tab, "guard");
            long revision = tab.Revision;
            await tab.Core!.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, buffer);
            await ReadDomAsync(tab, "guard");
            if (tab.Revision != revision)
                throw new BrowserIssue("page_changed", "Страница изменилась во время снимка. Сделайте снимок повторно.");
        }
        return new { tab_id = tab.Id, mime_type = "image/png", base64 = Convert.ToBase64String(buffer.ToArray()) };
    }
}
