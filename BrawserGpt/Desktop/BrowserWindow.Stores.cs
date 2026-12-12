using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Windows;

namespace BrawserGpt;

public partial class BrowserWindow
{
    private sealed record Store(string Id, string Label, string Host, string SearchPath, string SearchParameter)
    {
        public string FixtureHost => Id + ".brawser.test";
    }

    private static readonly Store[] Stores =
    [
        new("chipdip", "ЧИП и ДИП", "www.chipdip.ru", "/search", "searchtext"),
        new("aliexpress", "AliExpress", "aliexpress.ru", "/wholesale", "SearchText"),
    ];

    private sealed record Product(string Url, string Title, string[] Prices, string[] Shipping, int? Lots,
        string[] Selected, string[] Variants, bool CanAdd);
    private sealed record CartRow(string Url, string Title, int? Lots, string[] Options, string[] Lines,
        string[] PriceLines, string? Delivery = null);
    private sealed record Cart(CartRow[] Items, string[] Summary, bool Empty, string[]? UnparsedUrls);
    private sealed record Preview(string Id, BrowserTab Tab, long Revision, Store Store, Product Product,
        string CartRevision, long Expires);

    private readonly Dictionary<Store, BrowserTab> _cartTabs = [];
    private Preview? _preview;

    private static Store StoreById(string? id) => Stores.FirstOrDefault(store => store.Id == id) ??
        throw new BrowserIssue("invalid_store", "Выберите chipdip или aliexpress.");

    private Store? StoreFor(Uri? uri) => uri is { Scheme: "https", IsDefaultPort: true } && WebAddress(uri)
        ? Stores.FirstOrDefault(store => _fixtures is not null ? uri.IdnHost == store.FixtureHost
            : uri.IdnHost == store.Host || uri.IdnHost == "chipdip.ru" && store.Id == "chipdip"
                || uri.IdnHost == "www.aliexpress.ru" && store.Id == "aliexpress")
        : null;

    private Uri ShopUri(Store store, string path) => new("https://" + (_fixtures is null ? store.Host : store.FixtureHost) + path);
    private Uri CartUri(Store store) => ShopUri(store, _fixtures is null ? "/cart" : "/cart.html");

    private Uri SearchUri(Store store, string query)
    {
        if (query.Length is < 1 or > 160) throw new BrowserIssue("invalid_query", "Введите артикул или название до 160 символов.");
        string path = _fixtures is null ? store.SearchPath : "/search.html";
        return ShopUri(store, path + "?" + store.SearchParameter + "=" + Uri.EscapeDataString(query));
    }

    private BrowserTab FocusStore(Store store)
    {
        bool HasStorePage(BrowserTab tab) => StoreFor(tab.Uri) == store && tab.Uri!.AbsolutePath != CartUri(store).AbsolutePath;
        var tab = _active.Empty || HasStorePage(_active) ? _active : _tabs.FirstOrDefault(HasStorePage) ?? AddTab();
        SelectTab(tab);
        return tab;
    }

    private BrowserTab CartTab(Store store)
    {
        if (!_cartTabs.TryGetValue(store, out var tab) || !_tabs.Contains(tab) || !tab.Empty &&
            (StoreFor(tab.Uri) != store || tab.Uri!.AbsolutePath != CartUri(store).AbsolutePath))
        {
            tab = _tabs.FirstOrDefault(item => StoreFor(item.Uri) == store && item.Uri!.AbsolutePath == CartUri(store).AbsolutePath)
                ?? (_active.Empty ? _active : AddTab());
            _cartTabs[store] = tab;
        }
        SelectTab(tab);
        return tab;
    }

    private bool IsProduct(Store store, Uri uri) => StoreFor(uri) == store && (store.Id == "aliexpress"
        ? Regex.IsMatch(uri.AbsolutePath, @"^/item/(?:1_)?\d+\.html$")
        : Regex.IsMatch(uri.AbsolutePath, @"^/product/[^/]+/?$"));

    private Store ProductStore(BrowserTab tab) => StoreFor(tab.Uri) is { } store && IsProduct(store, tab.Uri!) ? store :
        throw new BrowserIssue("not_product", "Откройте карточку товара ЧИП и ДИП или AliExpress.");

    private async Task<object> SearchAsync(Store store, string query, int limit)
    {
        var url = SearchUri(store, query.Trim());
        var tab = FocusStore(store);
        await BeforeActionAsync(tab);
        await GoAsync(tab, url, fromMcp: true);
        var data = await ReadDomAsync(tab, "search", store, new { limit });
        for (int attempt = 0; data.GetProperty("offers").GetArrayLength() == 0 && attempt < 4; attempt++)
        {
            await Task.Delay(300);
            data = await ReadDomAsync(tab, "search", store, new { limit });
        }
        if (!tab.Uri!.AbsolutePath.TrimEnd('/').Equals(url.AbsolutePath, StringComparison.Ordinal) &&
            !IsProduct(store, tab.Uri))
            throw new BrowserIssue("search_redirect", "Магазин перенаправил на другую страницу. Проверьте вкладку.");
        return new { store = store.Id, query, tab_id = tab.Id, results = data };
    }

    private async Task<Product> ProductAsync(BrowserTab tab, Store store)
    {
        if (ProductStore(tab) != store)
            throw new BrowserIssue("store_changed", "Открылась карточка другого магазина.");
        var raw = await ReadDomAsync(tab, "product", store);
        var product = raw.Deserialize<Product>(Wire);
        return product is { Title.Length: > 0 } ? product :
            throw new BrowserIssue("product_unrecognized", "На странице пока не найдена карточка товара.");
    }

    private async Task<object> OpenProductAsync(string? url)
    {
        var tab = _active;
        if (url is not null)
        {
            var uri = ParseAddress(url);
            if (StoreFor(uri) is not { } store || !IsProduct(store, uri))
                throw new BrowserIssue("not_product", "Укажите ссылку на карточку ЧИП и ДИП или AliExpress.ru.");
            tab = FocusStore(store);
            await BeforeActionAsync(tab);
            if (tab.Uri != uri)
                await GoAsync(tab, uri, fromMcp: true);
        }
        await WaitReadyAsync(tab);
        await BeforeActionAsync(tab);
        var productStore = ProductStore(tab);
        return new { store = productStore.Id, tab_id = tab.Id, product = await ProductAsync(tab, productStore) };
    }

    private async Task<object> SelectProductOptionsAsync(JsonElement args)
    {
        var tab = _active;
        await WaitReadyAsync(tab);
        var store = ProductStore(tab);
        var product = await ProductAsync(tab, store);
        string[] variants = args.TryGetProperty("variants", out var values) ? values.Deserialize<string[]>()! : [];
        int quantity = IntArg(args, "quantity", 0);
        if (variants.Length == 0 && quantity == 0)
            throw new BrowserIssue("missing_selection", "Укажите варианты или количество.");
        if (quantity < 0 || quantity > (store.Id == "aliexpress" ? 40 : 9999))
            throw new BrowserIssue("quantity_limit", "Допустимо до 40 лотов AliExpress или 9999 штук ЧИП и ДИП.");
        foreach (string variant in variants)
        {
            if (product.Selected.Contains(variant, StringComparer.Ordinal)) continue;
            if (!product.Variants.Contains(variant, StringComparer.Ordinal) ||
                (await ReadDomAsync(tab, "variant", store, new { variant })).ValueKind != JsonValueKind.True)
                throw new BrowserIssue("variant_unavailable", "Выбранный вариант недоступен. Сверьте точное название в карточке.");
            product = await WaitForProductAsync(tab, store, product.Url, current => current.Selected.Contains(variant, StringComparer.Ordinal));
            if (!product.Selected.Contains(variant, StringComparer.Ordinal))
                throw new BrowserIssue("variant_unconfirmed", "Магазин не подтвердил вариант. Проверьте карточку.");
        }
        for (int step = 0; quantity > 0 && quantity != product.Lots && step < 40; step++)
        {
            if (product.Lots is not { } old ||
                (await ReadDomAsync(tab, "quantity", store, new { quantity, direction = old < quantity ? "plus" : "minus" })).ValueKind != JsonValueKind.True)
                break;
            product = await WaitForProductAsync(tab, store, product.Url, current => current.Lots != old);
            if (old == product.Lots || store.Id == "chipdip") break;
        }
        if ((quantity > 0 && product.Lots != quantity) || !variants.All(label => product.Selected.Contains(label, StringComparer.Ordinal)))
            throw new BrowserIssue("selection_unconfirmed", "Магазин не подтвердил всё количество или сочетание вариантов. Сверьте карточку.");
        ClearPreview();
        _status = $"{store.Label} — выбраны параметры товара.";
        return new { store = store.Id, tab_id = tab.Id, product };
    }

    private async Task<Product> WaitForProductAsync(BrowserTab tab, Store store, string url, Func<Product, bool> ready)
    {
        Product product;
        int attempt = 0;
        do
        {
            await Task.Delay(180);
            product = await ProductAsync(tab, store);
            if (product.Url != url)
                throw new BrowserIssue("product_changed", "Карточка товара изменилась. Проверьте выбранную вкладку.");
        }
        while (!ready(product) && ++attempt < 5);
        return product;
    }

    private async Task<Cart> LoadCartAsync(BrowserTab tab, Store store)
    {
        await BeforeActionAsync(tab);
        await GoAsync(tab, CartUri(store), fromMcp: true);
        for (int attempt = 0; attempt < 6; attempt++)
        {
            var raw = await ReadDomAsync(tab, "cart", store);
            if (tab.Uri!.AbsolutePath.TrimEnd('/') != CartUri(store).AbsolutePath)
                throw new BrowserIssue("cart_redirect", "Магазин открыл другую страницу. Проверьте вкладку корзины.");
            var cart = raw.Deserialize<Cart>(Wire);
            if (cart is { Items.Length: > 0 } or { Empty: true }) return cart;
            await Task.Delay(300);
        }
        throw new BrowserIssue("cart_unrecognized", "Строки корзины не распознаны. Посмотрите содержимое в браузере.");
    }

    private static string CartRevision(Cart cart)
    {
        var rowKeys = cart.Items.Select(row => JsonSerializer.Serialize(new { row.Url, row.Title, row.Lots, row.Options, row.PriceLines, row.Delivery }))
            .Order(StringComparer.Ordinal);
        string snapshot = JsonSerializer.Serialize(new { rowKeys, cart.Summary, cart.Empty, cart.UnparsedUrls });
        return Convert.ToHexStringLower(SHA256.HashData(Encoding.UTF8.GetBytes(snapshot)))[..24];
    }

    private async Task<object> ReadCartAsync(Store store)
    {
        var tab = CartTab(store);
        var cart = await LoadCartAsync(tab, store);
        _status = $"{store.Label} — корзина прочитана.";
        return new { store = store.Id, tab_id = tab.Id, revision = CartRevision(cart), cart };
    }

    private async Task<Cart> CartForPreviewAsync(BrowserTab productTab, Store store)
    {
        var tab = CartTab(store);
        long selection = _selection;
        try { return await LoadCartAsync(tab, store); }
        finally
        {
            if (_manual is null && _selection == selection && _active == tab && _tabs.Contains(productTab))
                SelectTab(productTab);
        }
    }

    private static string PathOf(string address) => Uri.TryCreate(address, UriKind.Absolute, out var uri)
        ? uri.AbsolutePath.TrimEnd('/') : "";

    private static CartRow[] Matches(Cart cart, Product product) => cart.Items.Where(row => PathOf(row.Url) == PathOf(product.Url) &&
        product.Selected.All(label => row.Options.Concat(row.Lines).Contains(label, StringComparer.OrdinalIgnoreCase))).ToArray();

    private static CartRow? ExistingRow(Cart cart, Product product)
    {
        var rows = Matches(cart, product);
        if (rows.Length == 1 && rows[0].Lots == product.Lots) return rows[0];
        if (rows.Length > 0 || cart.UnparsedUrls?.Any(url => PathOf(url) == PathOf(product.Url)) == true)
            throw new BrowserIssue("cart_conflict", "Этот товар уже виден в корзине. Сверьте вариант и количество в браузере.");
        if (cart.Items.Any(row => PathOf(row.Url) == PathOf(product.Url) && row.Options.Length == 0))
            throw new BrowserIssue("cart_conflict", "В корзине есть этот товар без распознанного варианта. Сверьте строку в браузере.");
        return null;
    }

    private async Task<object> PreviewAsync()
    {
        var tab = _active;
        await WaitReadyAsync(tab);
        var store = ProductStore(tab);
        ClearPreview();
        var product = await ProductAsync(tab, store);
        if (!product.CanAdd || product.Lots is not > 0 || product.Prices.Length == 0)
            throw new BrowserIssue("product_unconfirmed", "Магазин должен показать доступность, количество и цену товара.");
        if (product.Variants.Length > 0 && product.Selected.Length == 0)
            throw new BrowserIssue("choose_variant", "Выберите точный вариант товара.");

        long revision = tab.Revision;
        var cart = await CartForPreviewAsync(tab, store);
        EnsureActive(tab);
        if (revision != tab.Revision || !SameProduct(product, await ProductAsync(tab, store)))
            throw new BrowserIssue("product_changed", "Товар изменился во время сверки. Откройте новый предпросмотр.");
        if (ExistingRow(cart, product) is { } row)
            return new { status = "already_in_cart", store = store.Id, item = row, cart };

        _preview = new Preview(Guid.NewGuid().ToString("N"), tab, tab.Revision, store, product,
            CartRevision(cart), Environment.TickCount64 + 180_000);
        UpdatePreviewUi();
        return new { status = "preview", preview_id = _preview.Id, store = store.Id, product, cart_revision = _preview.CartRevision };
    }

    private static bool SameProduct(Product a, Product b) => a.Url == b.Url && a.Title == b.Title && a.Lots == b.Lots &&
        a.Selected.SequenceEqual(b.Selected) && a.Prices.SequenceEqual(b.Prices) && a.CanAdd == b.CanAdd;

    private async Task<object> CommitAsync(string id)
    {
        if (_preview is not { } preview || preview.Id != id || preview.Expires <= Environment.TickCount64 ||
            preview.Tab != _active || preview.Tab.Revision != preview.Revision)
            throw new BrowserIssue("preview_expired", "Откройте актуальный предпросмотр в карточке товара.");
        ClearPreview();
        var before = await CartForPreviewAsync(preview.Tab, preview.Store);
        if (ExistingRow(before, preview.Product) is { } old)
            return new { status = "already_in_cart", store = preview.Store.Id, item = old, cart = before };
        if (CartRevision(before) != preview.CartRevision)
            throw new BrowserIssue("cart_changed", "Корзина изменилась. Откройте новый предпросмотр.");
        EnsureActive(preview.Tab);
        if (preview.Tab.Revision != preview.Revision ||
            !SameProduct(preview.Product, await ProductAsync(preview.Tab, preview.Store)))
            throw new BrowserIssue("product_changed", "Вариант, цена или количество изменились. Откройте новый предпросмотр.");

        try
        {
            var clicked = await ReadDomAsync(preview.Tab, "add", preview.Store, new { preview.Product });
            if (clicked.ValueKind != JsonValueKind.True)
                throw new BrowserIssue("add_unavailable", "Кнопка добавления недоступна. Сверьте карточку и корзину.");
            await Task.Delay(650);
            EnsureActive(preview.Tab);
            EnsureMcp();
            await BeforeActionAsync(preview.Tab);
            var tab = CartTab(preview.Store);
            var after = await LoadCartAsync(tab, preview.Store);
            var rows = Matches(after, preview.Product);
            if (rows.Length == 1 && rows[0].Lots == preview.Product.Lots)
            {
                _status = $"{preview.Store.Label} — добавление подтверждено в корзине.";
                return new { status = "added", store = preview.Store.Id, item = rows[0], cart = after, revision = CartRevision(after) };
            }
            _status = "Добавление требует сверки корзины.";
            return new { status = "unconfirmed", store = preview.Store.Id, cart = after, message = "Сверьте корзину перед повтором." };
        }
        catch (Exception error)
        {
            _status = "Сверьте корзину перед повтором добавления.";
            return new { status = "unconfirmed", store = preview.Store.Id, message = error.Message };
        }
    }

    private void ClearPreview()
    {
        _preview = null;
        UpdatePreviewUi();
    }

    private void InvalidatePreview(BrowserTab tab)
    {
        if (_preview?.Tab == tab) ClearPreview();
    }

    private void UpdatePreviewUi()
    {
        var preview = _preview;
        bool show = _manual is null && preview is not null && preview.Tab == _active &&
            preview.Expires > Environment.TickCount64;
        PreviewBanner.Visibility = show ? Visibility.Visible : Visibility.Collapsed;
        if (!show || preview is null) return;
        var product = preview.Product;
        string quantity = preview.Store.Id == "aliexpress" ? $"{product.Lots} лот." : $"{product.Lots} шт.";
        PreviewText.Text = string.Join(" · ", new[] { preview.Store.Label, product.Title, quantity, string.Join(" / ", product.Prices) }
            .Concat(product.Selected));
    }

    private async void CommitClick(object sender, RoutedEventArgs e)
    {
        if (_preview is { } preview)
            await UiAsync(async () => { await RunOperationAsync("shop_cart_add", () => CommitAsync(preview.Id)!); });
    }

    private void CancelPreviewClick(object sender, RoutedEventArgs e) => ClearPreview();
}
