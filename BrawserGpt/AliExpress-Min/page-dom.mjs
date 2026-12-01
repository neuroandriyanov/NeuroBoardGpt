export function pageState() {
  return { url: location.origin + location.pathname, title: document.title, readyState: document.readyState };
}

export function searchDom(limit) {
  const entries = new Map();
  const rubles = /\d[\d \u00a0\u202f]*(?:[,\.]\d{1,2})?\s*₽/u;
  for (const anchor of document.querySelectorAll('a[href*="/item/"]')) {
    if (anchor.origin !== location.origin || entries.has(anchor.pathname) || !anchor.getClientRects().length) continue;
    const lines = anchor.innerText.split('\n').map(line => line.trim()).filter(Boolean);
    const title = lines.find(line => line.length > 12 && !rubles.test(line) &&
      !/^(?:доставка|бесплатно|до\s+\d|\d+\s+купили|рекомендуем)/i.test(line))
      || anchor.querySelector('img[alt]')?.alt;
    if (!title || !lines.length) continue;
    entries.set(anchor.pathname, {
      url: anchor.origin + anchor.pathname, title,
      hints: lines.filter(line => line !== title).slice(0, 12),
    });
    if (entries.size >= limit) break;
  }
  return { title: document.title, offers: [...entries.values()] };
}

export function productDom(action, label, origin = 'https://aliexpress.ru') {
  if (location.origin !== origin || !location.pathname.startsWith('/item/')) return null;
  const clean = el => el?.innerText?.replace(/\s+/g, ' ').trim() || '';
  const visible = el => el.getClientRects().length > 0;
  const enabled = el => !el.disabled && el.getAttribute('aria-disabled') !== 'true';
  const buttons = [...document.querySelectorAll('button,[role="button"]')].filter(visible);
  const add = buttons.filter(btn => /^в корзину$/i.test(clean(btn))).at(-1);
  const head = [...document.querySelectorAll('h1')].filter(visible)[0];
  const items = [...document.querySelectorAll('[class*="Sku"],[class*="SKU"],[class*="sku"]')].filter(visible);
  const variantButtons = buttons.filter(btn => items.some(el => el === btn || el.contains(btn)) &&
    clean(btn) && !/достав|корзин|купить/i.test(clean(btn)));
  const activeVariants = variantButtons.filter(btn =>
    btn.getAttribute('aria-pressed') === 'true' || btn.getAttribute('aria-selected') === 'true' ||
    /--selected|__selected|_selected|--active|__active|_active|__optionActive__/i.test(btn.className) ||
    /--selected|__selected|_selected|--active|__active|_active/i.test(btn.parentElement.className)
  );
  const qtyAction = el => {
    const label = [el.getAttribute('aria-label'), el.title, el.className, el.querySelector('svg title')?.textContent].join(' ');
    if (clean(el) === '+' || /увеличить|increment|increase|plus/i.test(label)) return '+';
    if (/^[−–-]$/.test(clean(el)) || /уменьшить|decrement|decrease|minus/i.test(label)) return '-';
    return '';
  };
  const qtyRoot = [...document.querySelectorAll('[class*="Quantity"],[class*="quantity"],[class*="Count"],[data-testid*="quantity"]')].filter(visible)
    .find(el => {
      const controls = [...el.querySelectorAll('button')];
      return controls.length === 2 && controls.some(btn => qtyAction(btn) === '+') && controls.some(btn => qtyAction(btn) === '-');
    });
  const qtyButtons = qtyRoot ? [...qtyRoot.querySelectorAll('button')] : [];
  const minus = qtyButtons.find(el => qtyAction(el) === '-');
  const plus = qtyButtons.find(el => qtyAction(el) === '+');
  const unitLabel = [...document.querySelectorAll('[class*="ProductPrice"]')].some(el =>
    visible(el) && /^цена за 1 (?:штуку|товар|лот)$/i.test(clean(el)));
  const qty = qtyRoot?.querySelector('input')?.value || clean(qtyRoot).match(/^[−–-]?\s*(\d+)\s*\+?$/)?.[1] ||
    (!qtyRoot && add && unitLabel ? '1' : null);
  const shippingNodes = [...document.querySelectorAll('[class*="Delivery"],[class*="Shipping"]')]
    .filter(el => visible(el) && !/address|recipient/i.test(el.className));
  const directRates = shippingNodes.filter(el => /DeliveryMethodItem__datePrice/.test(el.className)).map(clean).filter(Boolean);
  const shipping = [...new Set(directRates.length ? directRates : shippingNodes.filter(el => el.childElementCount <= 6)
    .map(clean).filter(value => value.length > 3 && value.length < 200 &&
      /достав|бесплатн|получ|самовывоз|курьер/i.test(value)))].slice(0, 24);
  const pricePattern = /^\d[\d\s,.]*\s*₽$/;
  const isCurrent = el => visible(el) && !el.closest('s,del,[class*="OldPrice"],[class*="oldPrice"],[class*="Strike"]') &&
    getComputedStyle(el).textDecorationLine !== 'line-through' && pricePattern.test(clean(el));
  let price = [...document.querySelectorAll('[class*="Product_Price"],[class*="ProductPrice_SnowPrice__main"],[class*="Price__current"],[class*="Price_Price"],[class*="CurrentPrice"],[data-testid*="price"]')]
    .filter(isCurrent).map(clean);
  for (let region = add?.parentElement, depth = 0; !price.length && region && depth < 6; region = region.parentElement, depth++) {
    const candidates = [...region.querySelectorAll('span,div,strong')].filter(isCurrent);
    const largest = Math.max(...candidates.map(el => parseFloat(getComputedStyle(el).fontSize)));
    if (largest >= 20) price = candidates.filter(el => parseFloat(getComputedStyle(el).fontSize) === largest).map(clean);
  }
  const shownOptions = variantButtons.map(clean).filter(v => v && v.length < 150);
  const variantLabels = items.filter(el => /(?:SkuValues|SkuProperty|SkuItem).*?(?:__title|__name|__selected|__label)/i.test(el.className))
    .map(clean).filter(v => shownOptions.includes(v));
  const seller = [...document.querySelectorAll('[class*="Shop"][class*="Name"],[class*="Seller"][class*="Name"]')]
    .filter(visible).map(clean).find(s => s && s.length < 100);
  const promoOnly = [...document.querySelectorAll('[class*="Price"],[class*="Promo"]')].filter(visible)
    .map(clean).some(s => s.length < 140 && /цена (?:для новых|при первом заказе)|только (?:для новых|на первый заказ)/i.test(s));
  const selected = [...new Set([...activeVariants.map(clean), ...variantLabels])];

  if (action === 'variant') {
    const matches = variantButtons.filter(btn => enabled(btn) && clean(btn) === label);
    if (matches.length !== 1) return false;
    matches[0].click();
    return true;
  }
  if (action === 'plus' || action === 'minus' || action === 'add') {
    if (action === 'add' && (label.url !== location.origin + location.pathname || label.lots !== Number(qty) ||
        JSON.stringify(label.variant) !== JSON.stringify(selected))) return false;
    const button = action === 'add' ? add : action === 'plus' ? plus : minus;
    if (!button || !enabled(button)) return false;
    button.click();
    return true;
  }
  return {
    url: location.origin + location.pathname, title: clean(head) || document.title,
    currency: 'RUB', prices: [...new Set(price)], shipping, seller, promo_only: promoOnly,
    can_add: Boolean(add && enabled(add)),
    in_cart: buttons.some(btn => /^в корзине$/i.test(clean(btn))),
    lots: qty && /^\d+$/.test(qty) ? Number(qty) : null,
    selected,
    variants: [...new Set(shownOptions)],
  };
}

export function cartDom(action = 'inspect', locator = null, origin = 'https://aliexpress.ru', cartPath = '/cart') {
  if (location.origin !== origin || location.pathname !== cartPath) return null;
  const clean = el => el?.innerText?.replace(/\s+/g, ' ').trim() || '';
  const shown = el => el?.getClientRects().length > 0;
  const productPath = /^\/item\/(?:1_)?\d+\.html$/;
  const buttonKind = element => {
    const siteControl = {
      productIncrementButton: 'plus',
      productDecrementButton: 'minus',
      productRemoveButton: 'remove',
    }[element.getAttribute('data-testid')];
    if (siteControl) return siteControl;
    const symbol = clean(element);
    const feature = [element.getAttribute('aria-label'), element.title,
      element.getAttribute('data-testid'), element.className].join(' ');
    if (symbol === '+' || /увеличить|increase|increment|quantity.?plus/i.test(feature)) return 'plus';
    if (/^[−–-]$/.test(symbol) || /уменьшить|decrease|decrement|quantity.?minus/i.test(feature)) return 'minus';
    if (/^удалить$/i.test(symbol) || /удалить|\b(?:trash|delete|remove)\b|__remove|__delete|RemoveButton|DeleteButton/i.test(feature)) return 'remove';
    return '';
  };
  const found = new Map();
  for (const anchor of document.querySelectorAll('a[href*="/item/"]')) {
    if (!shown(anchor) || anchor.origin !== location.origin || !productPath.test(anchor.pathname)) continue;
    let region = anchor.parentElement;
    const url = anchor.origin + anchor.pathname;
    let detected;
    for (let depth = 0; region && depth < 11; depth++, region = region.parentElement) {
      const links = [...region.querySelectorAll('a[href*="/item/"]')].filter(el =>
        el.origin === location.origin && productPath.test(el.pathname));
      if (links.some(el => el.pathname !== anchor.pathname)) break;
      const candidates = [...region.querySelectorAll('button,[role="button"]')].filter(shown);
      if (candidates.filter(el => buttonKind(el) === 'plus').length > 1) break;
      const buttons = Object.fromEntries(candidates.map(el => [buttonKind(el), el]).filter(([kind]) => kind));
      if (!buttons.plus || !buttons.minus && !buttons.remove) continue;
      if (detected) {
        detected.buttons.remove ||= buttons.remove;
        if (detected.buttons.remove) break;
        continue;
      }
      const qtyContainer = buttons.plus.closest('[class*="ProductNumAction__block"]') || buttons.plus.parentElement;
      const quantity = qtyContainer.querySelector('input')?.value ||
        clean(qtyContainer).match(/^\d+$/)?.[0] ||
        clean(qtyContainer).match(/[−–-]\s*(\d+)\s*\+/)?.[1] ||
        [...qtyContainer.querySelectorAll('span,div,p')].find(el => /^\d+$/.test(clean(el)))?.innerText?.trim();
      const title = clean(region.querySelector('[class*="ProductDescription__title"]')) ||
        links.map(clean).sort((a,b) => b.length - a.length)[0] || anchor.title;
      const lines = region.innerText.split('\n').map(line => line.trim()).filter(Boolean);
      const options = [...region.querySelectorAll('[class*="ProductDescription__subtitle"],[class*="Option"],[class*="Sku"],[class*="Variant"]')]
        .filter(shown).map(clean).filter(value => value && value !== title && value.length < 140);
      const priceLines = lines.filter(line => /^\d[\d\s,.]*\s*₽$/.test(line));
      const lots = /^\d+$/.test(quantity || '') ? Number(quantity) : null;
      detected = { row: { url, title, lots, options: [...new Set(options)], lines, price_lines: priceLines }, buttons };
      found.set(buttons.plus, detected);
      if (buttons.remove) break;
    }
  }
  const items = [...found.values()];
  if (action === 'confirm') {
    const dialog = [...document.querySelectorAll('[role="dialog"],[aria-modal="true"],[class*="Modal"]')]
      .find(el => shown(el) && /удалить (?:товар|из корзины)|удаление товара/i.test(clean(el)));
    const button = dialog && [...dialog.querySelectorAll('button')].find(el => /^удалить$/i.test(clean(el)));
    if (!button || button.disabled) return false;
    button.click();
    return true;
  }
  if (action !== 'inspect') {
    const matching = items.filter(({row}) => row.url === locator.url && row.title === locator.title &&
      JSON.stringify(row.options) === JSON.stringify(locator.options) && row.lots === locator.lots);
    const button = matching.length === 1 ? matching[0].buttons[action] : null;
    if (!button || button.disabled) return false;
    button.click();
    return true;
  }
  const summary = [...document.querySelectorAll('[class*="Summary"],[class*="Total"],[data-testid="goToCheckout"]')].filter(shown)
    .map(clean).filter(value => value.length < 220 && /\d\s*₽/.test(value) && /достав|итого|товар|к оформлению/i.test(value));
  return {
    items: items.map(({ row }) => row), summary: [...new Set(summary)].slice(0, 20),
    empty: /в корзине ничего нет|корзина пуста/i.test(document.body.innerText),
  };
}
