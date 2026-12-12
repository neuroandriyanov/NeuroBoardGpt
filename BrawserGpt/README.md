# BrawserGpt

Браузер закупок для Windows открывает ЧИП и ДИП и AliExpress.ru в одном окне. Оператор и сервер `brawser-gpt` работают с теми же вкладками, профилем и предпросмотром корзины.

## Запуск

Из корня NeuroBoardGpt запустите `BrawserGpt\start-browser.cmd`. Для первой сборки нужны .NET SDK 10, Node.js 22 или новее и WebView2 Runtime. Сборка использует пакет `Microsoft.Web.WebView2` или уже установленные библиотеки WebView2 из Visual Studio. Если окно закрыто, `browser_start` открывает собранное приложение. [Документация WebView2 для WPF](https://learn.microsoft.com/en-us/microsoft-edge/webview2/get-started/wpf)

Для пересборки выполните `powershell -NoProfile -ExecutionPolicy Bypass -File BrawserGpt\build.ps1`. Команда `setup.cmd` из корня проекта подключает MCP. После переноса папки обновите пути через `setup.cmd -ConfigureOnly`. Откройте новый чат и вызовите `browser_info`.

Профиль браузера хранится в `.runtime/brawsergpt/profile`. Один профиль обслуживает обе витрины, а содержимое корзин хранится на стороне соответствующих магазинов.

## Сценарий закупки

1. `shop_read_order` читает ведомость `.order.xlsx` из SchemGpt. Для поиска по известному артикулу сразу вызывайте `shop_search` с `store` (`chipdip` или `aliexpress`) и `query`.
2. `shop_product` открывает найденный URL или читает активную карточку. Сверьте артикул, корпус, цену и фасовку. Для цены, остатка и сроков, которые видны только на странице, используйте `browser_page` или `browser_screenshot`. `shop_select` принимает точные названия `variants` и `quantity`. В ЧИП и ДИП количество указывается в штуках, в AliExpress — в лотах.
3. `shop_cart_add` без аргументов открывает предпросмотр текущей карточки и возвращает `preview_id`. Подтвердите его в баннере окна или вызовите `shop_cart_add` с этим идентификатором. Браузер перед добавлением сверяет актуальную карточку и ревизию корзины. `added` означает, что нужная строка появилась в корзине. После `unconfirmed` сначала прочитайте корзину через `shop_cart`. `shop_cart_cancel` закрывает предпросмотр.
4. Вход, CAPTCHA, оформление заказа и оплата выполняются в окне. При CAPTCHA браузер показывает вкладку с проверкой. Если вы переключились, кнопка **К вкладке проверки** вернёт её. Из MCP тот же переход выполняет `browser_show` с `manual_tab: true`. После проверки вернитесь в каталог или корзину и нажмите **Продолжить MCP**. Поле `manual.ready_to_resume` в `browser_info` показывает, доступна ли эта кнопка.

Кнопка **Промэлектроника** открывает каталог для ручного просмотра. Для корзины ЧИП и ДИП `shop_cart` возвращает дату доставки в поле `delivery`, когда дата показана в строке товара.

| Инструменты браузера | Действие |
| --- | --- |
| `browser_info`, `browser_start`, `browser_show`, `browser_close` | Состояние окна, открытие, показ и закрытие. |
| `browser_tab`, `browser_navigate`, `browser_history`, `browser_stop` | Вкладки с общими идентификаторами, адресная строка, история и остановка загрузки. |
| `browser_page`, `browser_scroll`, `browser_zoom`, `browser_screenshot` | Текст и ссылки, прокрутка, масштаб и PNG видимой области. |
| `browser_handoff` | Передача управления пользователю. |

### Проверка

После сборки выполните `node BrawserGpt/test/smoke.mjs` из корня. Тест использует отдельное окно, профиль из `.runtime/qa` и локальные макеты двух магазинов. Он проходит через MCP и реальные кнопки окна, проверяя выбор вкладки, подтверждение корзины, PNG и паузу для ручной проверки.

## AliExpress в Edge и Min

Ранее созданные средства закупки AliExpress поддерживают расчёт доставки, сравнение предложений по ведомости и изменение строк корзины.

### Edge

Вызовите `setup.cmd -ConfigureOnly -AliExpressEdge` из корня NeuroBoardGpt после основной установки. В Microsoft Edge откройте `edge://extensions`, включите режим разработчика и загрузите распакованную папку `BrawserGpt\AliExpress-Edge\build`. В меню расширения закрепите открытую вкладку AliExpress или попросите агента открыть рабочую вкладку через `ali_browser_bind`.

MCP проверяет состояние браузера и вкладки через `ali_browser_status`. Используйте `ali_read_order` для `.order.xlsx`, `ali_search` и `ali_quote` для выбора точных вариантов, `ali_plan` и `ali_cart_compare` для сверки итогов. [Все операции Edge](AliExpress-Edge/README.md)

### Min

После основной установки выполните `setup.cmd -ConfigureOnly -AliExpressMin` из корня NeuroBoardGpt. `AliExpress-Min\start-min.cmd` из папки BrawserGpt открывает портативный Min с отдельным профилем. MCP `aliexpress-min` поддерживает также отдельные профили Chrome и Edge. [Инструкция Min](AliExpress-Min/README.md)
