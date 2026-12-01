export const canonical = value => String(value ?? '').normalize('NFKC').trim()
  .replace(/\s+/g, ' ').toUpperCase();

export function positive(value, name, max = 1000000) {
  if (!Number.isSafeInteger(value) || value < 1 || value > max) {
    throw Error(`Укажите ${name} целым числом от 1 до ${max}.`);
  }
  return value;
}

export function money(text) {
  const match = String(text ?? '').trim().match(/^(?:[≈~]\s*)?(\d+(?:[ \u00a0\u202f]\d{3})*)(?:[,.](\d{1,2}))?\s*(?:₽|руб\.?|RUB)$/iu);
  if (!match) return null;
  const amount = Number(match[1].replace(/\s/g, '')) * 100 + Number((match[2] || '').padEnd(2, '0'));
  return Number.isSafeInteger(amount) ? amount : null;
}

export function lotsFor(pieces, pack) {
  return Math.ceil(positive(pieces, 'количество деталей') / positive(pack, 'деталей в лоте'));
}

export function itemUrl(value) {
  const url = new URL(value);
  if (url.origin !== 'https://aliexpress.ru' || !/^\/item\/(?:1_)?\d+\.html$/.test(url.pathname) || url.username || url.password) {
    throw Error('Нужна ссылка на карточку товара aliexpress.ru.');
  }
  return url.origin + url.pathname;
}

export function withMpn(label, mpn) {
  const token = canonical(mpn).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return Boolean(token) && new RegExp(`(?<![\\p{L}\\p{N}-])${token}(?![\\p{L}\\p{N}-])`, 'u').test(canonical(label));
}

export function checkPurchase(part, offer) {
  if (offer.match === 'exact') {
    const required = [part.mpn, part.package, part.value].filter(Boolean);
    const observed = (offer.exact_checks || []).map(canonical);
    if (required.some(field => !observed.includes(canonical(field)))) {
      return 'нужно сверить артикул, корпус и номинал';
    }
    return null;
  }
  if (offer.match !== 'analog') return 'не указан вид соответствия';
  const equivalent = offer.equivalence;
  const required = ['package', 'pinout', ...(part.critical_parameters || [])].map(canonical);
  if (!equivalent?.mpn || !equivalent.search_reason || !equivalent.source_original || !equivalent.source_candidate) {
    return 'для аналога нужны артикул, причина замены и два первичных источника';
  }
  try {
    for (const src of [equivalent.source_original, equivalent.source_candidate]) {
      if (new URL(src).protocol !== 'https:') return 'нужны HTTPS-ссылки на документацию';
    }
  } catch {
    return 'проверьте ссылки на документацию';
  }
  const verified = new Set((equivalent.checks || []).filter(check =>
    check.result === 'compatible' && String(check.original || '').trim() && String(check.candidate || '').trim()
  ).map(check => canonical(check.parameter)));
  const incompatible = (equivalent.checks || []).some(check => check.result === 'incompatible');
  if (incompatible || required.some(field => !verified.has(field)) || new Set(required).size < 3) {
    return 'для аналога нужно сверить корпус, распиновку и критические параметры схемы';
  }
  return null;
}

export function checkLiveIdentity(quote, label, pack) {
  const values = quote.selected?.length ? quote.selected : [quote.title];
  const text = values.join(' ');
  if (label && !values.map(canonical).includes(canonical(label))) {
    throw Error('Выбранный вариант в карточке отличается от запрошенного.');
  }
  const lots = [...text.matchAll(/(\d+)\s*(?:pcs\b|pieces?\b|шт\.?)/giu)].map(hit => Number(hit[1]));
  if (lots.length && !lots.includes(pack)) {
    throw Error('Размер фасовки в выбранном варианте изменился.');
  }
}

function integerCost(value) {
  return Number.isSafeInteger(value) && value >= 0;
}

export function totalsFor(offer, pieces, policy = {}) {
  const lots = lotsFor(pieces, offer.lot_pieces);
  const available = offer.available_lots;
  if (available != null && (!Number.isSafeInteger(available) || available < lots)) {
    return { reason: 'недостаточно лотов' };
  }
  if (offer.quoted_lots !== lots || !integerCost(offer.goods_kopecks) || offer.currency !== 'RUB') {
    return { reason: 'нужна цена товара в RUB для требуемого числа лотов' };
  }
  if (offer.promo_only) return { reason: 'цена зависит от неподтверждённой акции' };
  const options = (offer.shipping_options || []).filter(option =>
    integerCost(option.cost_kopecks) && option.quoted_lots === lots &&
    (policy.max_shipping_kopecks == null || option.cost_kopecks <= policy.max_shipping_kopecks) &&
    (policy.max_delivery_days == null ||
      (integerCost(option.max_days) && option.max_days <= policy.max_delivery_days))
  ).sort((a, b) => a.cost_kopecks - b.cost_kopecks || (a.max_days ?? Infinity) - (b.max_days ?? Infinity));
  if (!options.length) return { reason: 'нет подтверждённой доставки для количества и заданных ограничений' };
  const shipping = options[0];
  const total = offer.goods_kopecks + shipping.cost_kopecks;
  if (!integerCost(total) || (policy.max_total_kopecks != null && total > policy.max_total_kopecks)) {
    return { reason: 'полная стоимость превышает лимит' };
  }
  return {
    lots, supplied_pieces: lots * offer.lot_pieces, surplus_pieces: lots * offer.lot_pieces - pieces,
    goods_kopecks: offer.goods_kopecks, shipping, total_kopecks: total,
    effective_kopecks_per_required_piece: Math.round(total / pieces),
  };
}

export function planBasket(parts, offers, policy = {}) {
  if (!Array.isArray(parts) || !parts.length || !Array.isArray(offers)) throw Error('Нужны parts и offers.');
  const ids = new Set();
  const lines = parts.map(part => {
    if (!part.id || !part.mpn || ids.has(part.id)) throw Error('Позиции ведомости должны иметь разные id и артикулы.');
    ids.add(part.id);
    positive(part.pieces, `количество для ${part.mpn}`);
    const accepted = [], rejected = [];
    for (const offer of offers.filter(candidate => candidate.part_id === part.id)) {
      const url = itemUrl(offer.url);
      const identityError = checkPurchase(part, offer);
      const totals = identityError ? { reason: identityError } : totalsFor(offer, part.pieces, policy);
      if (totals.reason) {
        rejected.push({ url, match: offer.match, reason: totals.reason });
      } else {
        accepted.push({
          ...totals, url, match: offer.match, variant: offer.variant, seller: offer.seller, quote_id: offer.quote_id,
          lot_pieces: offer.lot_pieces, equivalence: offer.equivalence,
        });
      }
    }
    accepted.sort((a, b) => a.total_kopecks - b.total_kopecks ||
      (a.shipping.max_days ?? Infinity) - (b.shipping.max_days ?? Infinity) ||
      a.surplus_pieces - b.surplus_pieces);
    const exact = accepted.find(candidate => candidate.match === 'exact');
    const analogs = accepted.filter(candidate => candidate.match === 'analog');
    const best = exact ?? (policy.allow_analogs ? analogs[0] : null) ?? null;
    return { part, best, alternatives: accepted.filter(candidate => candidate !== best), rejected,
      status: best ? 'planned' : analogs.length ? 'analog_available' : 'unresolved' };
  });
  const plannedTotal = lines.reduce((sum, line) => sum + (line.best?.total_kopecks ?? 0), 0);
  return { currency: 'RUB', planned_total_kopecks: plannedTotal,
    complete: lines.every(line => line.best), lines,
    shipping_basis: 'По подтверждённым предложениям для каждой позиции. Скидки и объединение доставки проверяются по фактической корзине.' };
}

export function discoverQueries(part, limit = 6) {
  if (!part || !part.mpn) throw Error('Укажите артикул детали.');
  const needed = [part.value, part.package, ...(part.critical_parameters || [])].filter(Boolean);
  const exact = [...new Set([
    [part.mpn, part.package].filter(Boolean).join(' '),
    part.mpn,
  ])].map(query => ({ query, kind: 'exact' }));
  const analog = (part.candidate_mpns || []).map(mpn => ({
    query: [mpn, part.package].filter(Boolean).join(' '), kind: 'analog',
  }));
  if (part.function) analog.push({ query: [part.function, ...needed].join(' '), kind: 'analog' });
  return [...exact, ...analog].slice(0, positive(limit, 'число запросов', 12));
}
