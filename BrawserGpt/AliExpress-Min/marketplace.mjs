import { createHash, randomUUID } from 'node:crypto';
import { setTimeout as sleep } from 'node:timers/promises';
import { assertPage, usePage as useMinPage } from './browser.mjs';
import { canonical, checkLiveIdentity, checkPurchase, itemUrl, lotsFor, money, positive, totalsFor, withMpn } from './procurement.mjs';

import { searchDom, productDom, cartDom, pageState } from './page-dom.mjs';

let usePage = useMinPage;
export function configureMarketplaceBrowser(browser) {
  usePage = browser.usePage;
}

const cartUrl = 'https://aliexpress.ru/cart';
const quotes = new Map();
const quoteLifetime = 20 * 60 * 1000;

export async function search({ query, limit = 16 }) {
  const text = String(query ?? '').trim();
  if (!text || text.length > 160) throw Error('Введите поисковый запрос до 160 символов.');
  positive(limit, 'число результатов', 50);
  return usePage(async page => {
    await page.go('https://aliexpress.ru/wholesale?SearchText=' + encodeURIComponent(text));
    let result = await page.eval(searchDom, limit);
    for (let attempt = 0; !result.offers.length && attempt < 5; attempt++) {
      await sleep(400);
      assertPage(await page.eval(pageState));
      result = await page.eval(searchDom, limit);
    }
    return { query: text, ...result, prices: 'Подсказки из выдачи. Сверьте вариант, фасовку и доставку в карточке.' };
  });
}

function shippingQuotes(lines, lots) {
  const rates = new Map();
  for (const line of lines) {
    if (/от\s+\d[\d\s,.]*\s*₽|заказ[ае]?\s+от|при покупке|для новых/i.test(line)) continue;
    const amounts = [...new Set(line.match(/\d[\d \u00a0\u202f]*(?:[,.]\d{1,2})?\s*₽/gu) || [])];
    const free = /бесплатн(?:ая доставка|о)/i.test(line);
    const rate = free && !amounts.length ? 0 : amounts.length === 1 && !free ? money(amounts[0]) : null;
    if (rate == null) continue;
    const days = line.match(/(?:до\s+)?(\d{1,3})\s*(?:дней|дня|день)(?=$|[^\p{L}])/iu)?.[1];
    const entry = { label: line, cost_kopecks: rate, quoted_lots: lots, max_days: days ? Number(days) : null };
    const old = rates.get(rate);
    if (!old || (entry.max_days ?? Infinity) < (old.max_days ?? Infinity)) rates.set(rate, entry);
  }
  return [...rates.values()].sort((a, b) => a.cost_kopecks - b.cost_kopecks);
}

async function readProduct(page) {
  const result = await page.eval(productDom, 'inspect');
  if (!result) {
    assertPage(await page.eval(pageState));
    throw Error('Карточка товара недоступна.');
  }
  return result;
}

async function prepareProduct(page, { url, variant = [], lots = 1 }) {
  await page.go(itemUrl(url));
  const labels = Array.isArray(variant) ? variant : [variant];
  let data = await readProduct(page);
  for (let attempt = 0; (!data.shipping.length || !data.can_add && !data.in_cart) && attempt < 4; attempt++) {
    await sleep(350);
    data = await readProduct(page);
  }
  for (const label of labels) {
    const exact = data.variants.find(value => canonical(value) === canonical(label));
    if (!exact || !(await page.eval(productDom, 'variant', exact))) {
      throw Error(`Вариант «${label}» недоступен. Открытые варианты: ${data.variants.slice(0, 12).join(', ')}`);
    }
    for (let attempt = 0; attempt < 4; attempt++) {
      await sleep(350);
      data = await readProduct(page);
      if (data.shipping.length && data.selected.some(value => canonical(value) === canonical(label))) break;
    }
  }
  if (data.lots != null) {
    for (let step = 0; data.lots !== lots && step < 40; step++) {
      const old = data.lots;
      if (!(await page.eval(productDom, old < lots ? 'plus' : 'minus'))) break;
      await sleep(320);
      data = await readProduct(page);
      if (old === data.lots || data.lots == null) break;
    }
  }
  return data;
}

export async function inspectOffer({ url }) {
  return usePage(async page => prepareProduct(page, { url: itemUrl(url) }));
}

async function liveQuote(page, input) {
  const pack = positive(input.lot_pieces, 'размер фасовки');
  const lots = lotsFor(input.pieces, pack);
  if (lots > 40) throw Error('В карточке можно проверить до 40 лотов за один запрос.');
  const labels = (input.variant || []).map(String);
  const data = await prepareProduct(page, { url: itemUrl(input.url), lots, variant: labels });
  if (data.url !== itemUrl(input.url)) throw Error('AliExpress перенаправил на другую карточку.');
  if (data.variants.length && !data.selected.length) throw Error('Не удалось подтвердить выбранный вариант карточки.');
  for (const label of labels) checkLiveIdentity(data, label, pack);
  checkLiveIdentity(data, null, pack);
  const unitPrice = data.prices.length === 1 ? money(data.prices[0]) : null;
  const quantityConfirmed = data.lots === lots;
  return {
    ...data, variant: data.selected, lots, lot_pieces: pack,
    part_id: input.part_id, match: input.match, exact_checks: input.exact_checks, equivalence: input.equivalence,
    quoted_lots: quantityConfirmed ? lots : null,
    goods_kopecks: quantityConfirmed && unitPrice != null ? unitPrice * lots : null,
    shipping_options: quantityConfirmed ? shippingQuotes(data.shipping, lots) : [],
  };
}

export async function quoteOffer(input) {
  return usePage(async page => {
    const quote = await liveQuote(page, input);
    const id = randomUUID();
    for (const [key, saved] of quotes) if (saved.expires <= Date.now()) quotes.delete(key);
    quotes.set(id, { input, quote, expires: Date.now() + quoteLifetime });
    return { ...quote, quote_id: id };
  });
}

function revision(items) {
  return createHash('sha256').update(JSON.stringify(items)).digest('hex').slice(0, 24);
}

async function readCart(page, open = true) {
  if (open) await page.go(cartUrl);
  let data = await page.eval(cartDom);
  if (!data || (!data.items.length && !data.empty)) {
    await sleep(850);
    data = await page.eval(cartDom);
  }
  if (!data || (!data.items.length && !data.empty)) {
    assertPage(await page.eval(pageState));
    throw Error('Min не распознал строки корзины. Проверьте открытую корзину вручную.');
  }
  const keyed = data.items.map(row => ({
    ...row, item_key: revision([row.url, row.title, row.options]),
  }));
  const exactCosts = (pattern) => {
    const amounts = data.summary.map(line => line.match(pattern)?.[1]).map(money).filter(value => value != null);
    return new Set(amounts).size === 1 ? amounts[0] : null;
  };
  return { ...data, items: keyed,
    total_kopecks: exactCosts(/^(?:итого|к оформлению)\s*:?\s*(\d[\d\s,.]*\s*₽)$/i),
    shipping_kopecks: exactCosts(/^доставка(?: до .*?\s)?\s*:?\s*(\d[\d\s,.]*\s*₽)$/i),
    revision: revision(keyed.map(row => [row.item_key, row.lots, row.price_lines]).sort()),
  };
}

function findMatchingRows(cart, url, variants) {
  return cart.items.filter(row => row.url === url &&
    (variants || []).every(label => [...row.options, ...row.lines].some(line => canonical(line) === canonical(label))));
}

export const getCart = () => usePage(page => readCart(page));

export function inspectCurrentPage() {
  return usePage(async page => {
    const state = await page.eval(pageState);
    assertPage(state);
    const { pathname } = new URL(state.url);
    if (pathname.startsWith('/item/')) return { kind: 'product', ...await readProduct(page) };
    if (pathname === '/cart') return { kind: 'cart', ...await readCart(page, false) };
    if (pathname === '/wholesale') return { kind: 'search', ...await page.eval(searchDom, 20) };
    return { kind: 'home', ...state };
  });
}

export async function addToCart({ quote_id, part, preview = false, max_total_kopecks, policy = {} }) {
  const saved = quotes.get(quote_id);
  if (!saved || saved.expires <= Date.now()) throw Error('Оценка устарела. Повторите ali_quote.');
  if (!part.id || saved.input.part_id !== part.id || saved.input.pieces !== part.pieces) {
    throw Error('Оценка относится к другой позиции или партии.');
  }
  const problem = checkPurchase(part, saved.quote);
  if (problem) throw Error(problem);
  if (saved.quote.match === 'analog' && !policy.allow_analogs) throw Error('Для добавления проверенного аналога задайте allow_analogs.');
  const original = totalsFor(saved.quote, part.pieces, policy);
  if (original.reason) throw Error(original.reason);
  const max = max_total_kopecks ?? original.total_kopecks;
  return usePage(async page => {
    const before = await readCart(page);
    const present = findMatchingRows(before, saved.quote.url, saved.quote.variant);
    if (present.length) {
      if (present.length === 1 && present[0].lots === original.lots) return { already_in_cart: true, cart: before };
      throw Error('Такой вариант уже в корзине. Установите требуемое число лотов через ali_cart_set_lots.');
    }
    const fresh = await liveQuote(page, saved.input);
    const mpn = fresh.match === 'analog' ? fresh.equivalence.mpn : part.mpn;
    const selection = fresh.selected.join(' ');
    const anotherModel = fresh.variants.some(label => withMpn(label, mpn)) && !withMpn(selection, mpn);
    const normalizeValue = value => canonical(value).replace(/,/g, '.').replace(/К/g, 'K').replace(/М/g, 'M');
    const expectedValue = normalizeValue(part.value).match(/^\d+(?:\.\d+)?\s*[KM]?(?=\s|$)/)?.[0]?.replace(/\s/g, '');
    const genericMatch = fresh.match === 'exact' && expectedValue && part.package &&
      withMpn(normalizeValue(selection), expectedValue) && canonical(fresh.title).includes(canonical(part.package));
    if (anotherModel || (!withMpn([selection, fresh.title].join(' '), mpn) && !genericMatch)) {
      throw Error('Артикул или номинал и корпус не подтвердились в выбранном варианте.');
    }
    const result = totalsFor(fresh, part.pieces, { ...policy, max_total_kopecks: Math.min(max, policy.max_total_kopecks ?? max) });
    if (result.reason) throw Error(result.reason);
    if (!fresh.can_add) throw Error('Выбранный вариант сейчас нельзя добавить из карточки.');
    if (preview) return { preview, quote: fresh, totals: result };
    if (!await page.eval(productDom, 'add', { url: fresh.url, variant: fresh.variant, lots: result.lots })) {
      throw Error('Карточка изменилась перед добавлением. Прочтите её и корзину заново.');
    }
    await sleep(750);
    const after = await readCart(page);
    const added = findMatchingRows(after, fresh.url, fresh.variant);
    if (added.length !== 1 || added[0].lots !== result.lots) {
      throw Error('После добавления нужный вариант или число лотов не подтвердились. Прочтите корзину перед повтором.');
    }
    return { added: added[0], totals: result, cart: after };
  });
}

export async function changeCart(action, { item_key, revision: expected, lots, preview = false }) {
  if (action === 'quantity') positive(lots, 'количество лотов', 40);
  return usePage(async page => {
    let cart = await readCart(page);
    if (cart.revision !== expected) throw Error('Корзина изменилась. Получите её заново через ali_cart.');
    const matching = cart.items.filter(row => row.item_key === item_key);
    if (matching.length !== 1) throw Error('Нужна одна однозначно распознанная строка корзины.');
    let [row] = matching;
    if (preview) return { preview, action, target: row, lots };
    if (action === 'remove') {
      if (!await page.eval(cartDom, 'remove', row)) throw Error('В этой строке не найдена кнопка удаления.');
      await sleep(400);
      await page.eval(cartDom, 'confirm');
      await sleep(600);
      cart = await readCart(page);
      if (cart.items.some(item => item.item_key === item_key)) throw Error('Удаление строки не подтвердилось.');
      return { removed: row, cart };
    }
    if (row.lots == null) throw Error('На странице не распознано число лотов.');
    if (Math.abs(row.lots - lots) > 40) throw Error('За один вызов можно изменить количество не более чем на 40 лотов.');
    while (row.lots !== lots) {
      const direction = lots > row.lots ? 1 : -1;
      if (!await page.eval(cartDom, direction > 0 ? 'plus' : 'minus', row)) throw Error('Достигнут предел количества лотов.');
      await sleep(350);
      cart = await readCart(page, false);
      const current = cart.items.find(item => item.item_key === item_key);
      if (current?.lots !== row.lots + direction) {
        throw Error('Количество изменилось неожиданно. Прочтите корзину перед продолжением.');
      }
      row = current;
    }
    await sleep(800);
    cart = await readCart(page);
    for (let attempt = 0; !cart.items.some(item => item.item_key === item_key && item.lots === lots) && attempt < 3; attempt++) {
      await sleep(500);
      cart = await readCart(page, false);
    }
    if (!cart.items.some(item => item.item_key === item_key && item.lots === lots)) {
      throw Error('Новое количество не сохранилось. Прочтите корзину повторно.');
    }
    return { updated: row, cart };
  });
}

export async function compareCart({ plan }) {
  if (!Array.isArray(plan.lines)) throw Error('Передайте результат ali_plan.');
  const cart = await getCart();
  const matched = new Set();
  const lines = plan.lines.map(({ part, best }) => {
    if (!best) return { part, status: 'unresolved' };
    const [found, duplicate] = findMatchingRows(cart, best.url, best.variant);
    if (!found || duplicate || matched.has(found.item_key)) return { part, expected: best.lots, status: 'missing_or_ambiguous' };
    matched.add(found.item_key);
    return { part, item_key: found.item_key, expected: best.lots, actual: found.lots,
      status: best.lots === found.lots ? 'ok' : 'quantity_mismatch' };
  });
  const extra = cart.items.filter(row => !matched.has(row.item_key));
  return { lines, extra, complete: !extra.length && lines.every(line => line.status === 'ok'),
    planned_total_kopecks: plan.planned_total_kopecks, actual_summary: cart.summary,
    actual_total_kopecks: cart.total_kopecks, actual_shipping_kopecks: cart.shipping_kopecks,
    cart_revision: cart.revision };
}
