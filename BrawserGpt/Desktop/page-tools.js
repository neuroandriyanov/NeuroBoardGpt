const text = element => (element?.innerText || element?.textContent || '').replace(/\s+/g, ' ').trim();
const unique = values => [...new Set(values)];
const visible = element => Boolean(element?.getClientRects().length) &&
  getComputedStyle(element).visibility === 'visible' && getComputedStyle(element).opacity !== '0';
const enabled = element => !element.matches(':disabled,[aria-disabled="true"]');
const labelOf = element => text(element) || element.value || element.getAttribute('aria-label') || element.title || '';
const addressOf = link => link.origin + link.pathname;
const url = location.origin + location.pathname;
const currency = /(?:\d[\d \u00a0\u202f]*(?:[,.]\d{1,2})?)\s*(?:₽|руб\.?)(?!\p{L})/iu;
const challengeText = /captcha|капча|пройдите проверку|провер[кьи].{0,30}(?:робот|безопасност)|подтвердите.{0,24}(?:вы человек|что вы не робот)|verify (?:that )?you are (?:a )?human|security verification|just a moment/i;

const rendered = element => visible(element) &&
  element.checkVisibility?.({ opacityProperty: true, visibilityProperty: true }) !== false;

function captchaFrame(frame) {
  const rect = frame.getBoundingClientRect();
  if (!rendered(frame) || rect.width < 100 || rect.height < 55) return false;
  if (!/captcha|challenges\.cloudflare\.com|verify.?human/i.test([frame.src, frame.title].join(' '))) return false;
  if (!frame.closest('.grecaptcha-badge')) return true;

  // The invisible badge anchor is not the challenge frame displayed to the user.
  try {
    const url = new URL(frame.src);
    return !(url.protocol === 'https:' && ['www.google.com', 'www.recaptcha.net'].includes(url.hostname) &&
      /^\/recaptcha\/(api2|enterprise)\/anchor$/.test(url.pathname) && url.searchParams.get('size') === 'invisible');
  } catch {
    return true;
  }
}

function protectedPage() {
  const headings = Array.from(document.querySelectorAll('h1,h2,[role=dialog],[aria-modal=true]'));
  if (challengeText.test(document.title) ||
      headings.some(element => rendered(element) && challengeText.test(text(element).slice(0, 260))) ||
      Array.from(document.querySelectorAll('iframe')).some(captchaFrame) ||
      Array.from(document.querySelectorAll('input[name*=captcha i],[id*=captcha i],[data-sitekey]')).some(element => {
        const rect = element.getBoundingClientRect();
        return rendered(element) && rect.height >= 25 && rect.width >= 60 &&
          !element.closest('.grecaptcha-badge') && !element.matches('button,input[type=button],input[type=submit]');
      })) return 'captcha';
  if (Array.from(document.querySelectorAll('input[type=password],input[autocomplete=one-time-code]')).some(rendered))
    return 'account';
  if (Array.from(document.querySelectorAll('input[autocomplete^=cc-]')).some(rendered))
    return 'checkout';
  return null;
}

function chipLinks(root = document) {
  return Array.from(root.querySelectorAll('a[href*="/product/"]')).filter(link =>
    visible(link) && link.origin === location.origin && /^\/product\/[^/]+\/?$/.test(link.pathname));
}

function chipSearch(limit) {
  const offers = new Map();
  for (const link of chipLinks()) {
    const title = text(link) || link.querySelector('img[alt]')?.alt || link.title;
    const href = addressOf(link);
    if (!title || offers.has(href)) continue;
    let hints = [];
    for (let region = link.parentElement, depth = 0; region && depth < 5; region = region.parentElement, depth++) {
      if (chipLinks(region).some(other => addressOf(other) !== href)) break;
      hints = unique([...(region.innerText || '').matchAll(new RegExp(currency.source, 'giu'))].map(match => match[0].trim()));
      if (hints.length) break;
    }
    offers.set(href, { url: href, title: title.slice(0, 300), hints });
    if (offers.size >= limit) break;
  }
  return { title: document.title, offers: [...offers.values()] };
}

const quantities = 'input[type=number],input[inputmode=numeric],input[name*="quantity" i],input[name*="count" i],input.qty,input.count,input[id^="qty_"]';

function quantityField(root) {
  const fields = [...root.querySelectorAll(quantities)].filter(visible);
  return fields.length === 1 ? fields[0] : null;
}

function positiveNumber(value) {
  return /^[1-9]\d{0,5}$/.test(value || '') ? Number(value) : null;
}

function chipProduct(action, expected) {
  const root = document.querySelector('main,[role=main]') || document.body;
  const head = [...root.querySelectorAll('h1')].find(visible);
  const buttons = [...root.querySelectorAll('button,a,[role=button],input[type=button],input[type=submit]')].filter(visible);
  const addControls = buttons.filter(button => /^в корзину$|^добавить в корзину$/i.test(labelOf(button).trim()) &&
    !button.closest('a[href*="/product/"]') &&
    !chipLinks(button.closest('tr,article,[class*="catalog-item" i],[class*="product-item" i]') || button)
      .some(link => addressOf(link) !== url));
  const add = addControls.length === 1 ? addControls[0] : null;
  let field = null;
  for (let region = add?.parentElement, depth = 0; region && depth < 6; region = region.parentElement, depth++) {
    if (chipLinks(region).some(link => addressOf(link) !== url)) break;
    field = quantityField(region);
    if (field) break;
  }
  const priceElements = [...root.querySelectorAll('[itemprop=price],[data-price],[class*="price" i]')].filter(visible);
  const prices = unique(priceElements
    .filter(node => !node.closest('s,del,[class*="old" i]') && getComputedStyle(node).textDecorationLine !== 'line-through' &&
      !chipLinks(node.closest('tr,article,[class*="catalog-item" i],[class*="product-item" i]') || node)
        .some(link => addressOf(link) !== url))
    .map(text).filter(value => value.length < 90 && currency.test(value))).slice(0, 12);
  const product = {
    url, title: text(head), can_add: Boolean(head && add && enabled(add)),
    prices, shipping: [], lots: field ? positiveNumber(field.value) : positiveNumber(add?.dataset.quantity),
    selected: [], variants: [],
  };
  if (action === 'quantity') {
    if (!field || !enabled(field) || field.readOnly || !Number.isInteger(expected)) return false;
    if ((field.min && expected < Number(field.min)) || (field.max && expected > Number(field.max))) return false;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(field, String(expected));
    field.dispatchEvent(new Event('input', { bubbles: true }));
    field.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  }
  if (action === 'add') {
    if (!product.can_add || !sameProduct(product, expected)) return false;
    add.click();
    return true;
  }
  return product;
}

function chipCart() {
  const root = document.querySelector('main,[role=main]') || document.body;
  const rows = new Map();
  const linksOnPage = chipLinks(root.querySelector('#cart') || root);
  for (const link of linksOnPage) {
    const href = addressOf(link);
    for (let region = link.parentElement, depth = 0; region && depth < 8; region = region.parentElement, depth++) {
      const links = chipLinks(region);
      if (links.some(other => addressOf(other) !== href)) break;
      const field = quantityField(region);
      const quantity = field && positiveNumber(field.value);
      if (!quantity || rows.has(field)) continue;
      const lines = (region.innerText || '').split('\n').map(line => line.trim()).filter(Boolean).slice(0, 20);
      const delivery = text(region).match(/(?<!\d)\d{1,2}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)(?:\s+20\d{2})?(?=$|\s|[.,])/iu)?.[0] ?? null;
      rows.set(field, {
        url: href, title: text(link) || link.title || links.map(text).find(Boolean) || '',
        lots: quantity, options: [], lines, price_lines: lines.filter(line => currency.test(line)), delivery,
      });
      break;
    }
  }
  const lines = (root.innerText || '').split('\n').map(line => line.trim());
  const parsedUrls = new Set([...rows.values()].map(row => row.url));
  return {
    items: [...rows.values()],
    unparsed_urls: unique(linksOnPage.map(addressOf).filter(href => !parsedUrls.has(href))),
    summary: lines.filter(line => line.length < 180 && /итого|доставка|к оплате/i.test(line) && currency.test(line)).slice(0, 12),
    empty: /корзина пуст[ао]|в корзине (?:ничего нет|нет товаров)|вы ещё ничего не добавили/i.test(root.innerText || ''),
  };
}

function sameProduct(live, expected) {
  return live && live.url === expected.url && live.title === expected.title && live.lots === expected.lots &&
    JSON.stringify(live.selected) === JSON.stringify(expected.selected) &&
    JSON.stringify(live.prices) === JSON.stringify(expected.prices);
}

function browserPage() {
  const root = document.querySelector('main,[role=main]') || document.body;
  const links = new Map();
  for (const link of root.querySelectorAll('a[href]')) {
    if (!visible(link) || !['http:', 'https:'].includes(link.protocol) || link.username || link.password) continue;
    const title = text(link) || link.title || link.getAttribute('aria-label') || link.querySelector('img[alt]')?.alt;
    if (!title) continue;
    links.set(link.href, { url: link.href, title: title.slice(0, 240) });
    if (links.size >= 35) break;
  }
  return { url, title: document.title, text: (root.innerText || '').trim().slice(0, 5000), links: [...links.values()] };
}

function dispatch(input) {
  if (new URL(input.expected_url).href !== location.href) return { stale: true };
  const manual = protectedPage();
  if (manual) return { manual };
  if (input.operation === 'guard') return { data: true };
  if (input.operation === 'page') return { data: browserPage() };
  if (input.operation === 'scroll') {
    window.scrollBy({ top: input.pixels, behavior: 'instant' });
    return { data: { y: Math.round(window.scrollY), viewport: window.innerHeight, height: document.documentElement.scrollHeight } };
  }

  if (!input.origin || location.origin !== input.origin) return { stale: true };
  const ali = input.store === 'aliexpress';
  if (input.operation === 'search')
    return { data: ali ? searchDom(input.limit) : chipSearch(input.limit) };
  if (input.operation === 'cart')
    return { data: ali ? cartDom('inspect', null, input.origin, input.cart_path) : chipCart() };
  if (input.operation === 'product')
    return { data: ali ? productDom('inspect', null, input.origin) : chipProduct('inspect') };
  if (input.operation === 'variant')
    return { data: ali ? productDom('variant', input.variant, input.origin) : false };
  if (input.operation === 'quantity')
    return { data: ali ? productDom(input.direction, null, input.origin) : chipProduct('quantity', input.quantity) };
  if (input.operation === 'add') {
    const clicked = ali
      ? sameProduct(productDom('inspect', null, input.origin), input.product) && productDom('add', {
        url: input.product.url, variant: input.product.selected, lots: input.product.lots,
      }, input.origin)
      : chipProduct('add', input.product);
    return { data: Boolean(clicked) };
  }
  return { data: null };
}
