import assert from 'node:assert/strict';
import test from 'node:test';
import { checkLiveIdentity, discoverQueries, itemUrl, money, planBasket, withMpn } from './procurement.mjs';

const part = { id: '58', mpn: 'FOD814A', package: 'PDIP-4', value: 'FOD814A', pieces: 30,
  critical_parameters: ['CTR'] };
const exact = {
  part_id: part.id, match: 'exact', exact_checks: ['FOD814A', 'PDIP-4'], lot_pieces: 10,
  url: 'https://aliexpress.ru/item/1005010531167920.html', quoted_lots: 3,
  currency: 'RUB', goods_kopecks: 10000,
  shipping_options: [{ label: 'Доставка', cost_kopecks: 500000, quoted_lots: 3, max_days: 8 }],
};

test('uses all lots and the full delivered price', () => {
  const cheap = { ...exact, goods_kopecks: 30000, url: 'https://aliexpress.ru/item/1005008085155254.html',
    shipping_options: [
      { label: 'Курьер', cost_kopecks: 90000, quoted_lots: 3, max_days: 3 },
      { label: 'ПВЗ', cost_kopecks: 10000, quoted_lots: 3, max_days: 9 },
    ] };
  const plan = planBasket([part], [exact, cheap]);
  assert.equal(plan.lines[0].best.url, cheap.url);
  assert.equal(plan.lines[0].best.lots, 3);
  assert.equal(plan.planned_total_kopecks, 40000);
  assert.equal(planBasket([part], [exact, cheap], { max_delivery_days: 4 }).planned_total_kopecks, 120000);
});

test('does not assume a one-lot shipping quote or a welcome discount works for a whole order', () => {
  const wrongShipping = { ...exact, shipping_options: [{ cost_kopecks: 0, quoted_lots: 1 }] };
  const promo = { ...exact, promo_only: true };
  const plan = planBasket([part], [wrongShipping, promo]);
  assert.equal(plan.complete, false);
  assert.equal(plan.lines[0].rejected.length, 2);
});

test('ranks a documented analog only when there is no suitable exact part', () => {
  const analog = { ...exact, match: 'analog', goods_kopecks: 5000, equivalence: {
    mpn: 'EXAMPLE-A', search_reason: 'нет товара',
    source_original: 'https://example.com/original.pdf', source_candidate: 'https://example.org/analog.pdf',
    checks: ['package', 'pinout', 'CTR'].map(parameter => ({
      parameter, original: 'value', candidate: 'value', result: 'compatible',
    })),
  } };
  assert.equal(planBasket([part], [analog]).lines[0].status, 'analog_available');
  assert.equal(planBasket([part], [analog], { allow_analogs: true }).lines[0].best.match, 'analog');
  assert.equal(planBasket([part], [analog, exact], { allow_analogs: true }).lines[0].best.match, 'exact');
  analog.equivalence.checks[2].result = 'incompatible';
  assert.equal(planBasket([part], [analog], { allow_analogs: true }).complete, false);
});

test('requires observed selection and checks the pack', () => {
  const card = { selected: ['10pcs FOD814A DIP'], title: 'FOD814A DIP/SOP' };
  assert.doesNotThrow(() => checkLiveIdentity(card, '10pcs FOD814A DIP', 10));
  assert.throws(() => checkLiveIdentity(card, '10pcs FOD814A SOP', 10));
  assert.throws(() => checkLiveIdentity(card, '10pcs FOD814A DIP', 5));
  assert.equal(withMpn('FOD814A/FOD814ASD', 'FOD814A'), true);
  assert.equal(withMpn('10pcs FOD814ASD', 'FOD814A'), false);
  assert.equal(withMpn('TPA-10+ (DIP)', 'TPA-10+'), true);
});

test('validates currency, canonical product URLs and builds exact and analog queries', () => {
  assert.equal(money('5\u00a0123,40 ₽'), 512340);
  assert.equal(money('от 12 ₽'), null);
  assert.equal(money('12 USD'), null);
  assert.throws(() => itemUrl('https://aliexpress.ru/account'));
  assert.equal(itemUrl(exact.url + '?tracking=1'), exact.url);
  assert.equal(discoverQueries({ ...part, function: 'оптопара', candidate_mpns: ['EXAMPLE-A'] }).length, 4);
});
