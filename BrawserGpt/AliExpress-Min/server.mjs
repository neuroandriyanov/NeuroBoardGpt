import { execFile } from 'node:child_process';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { promisify } from 'node:util';
import { root, selectBrowser, start, status } from './browser.mjs';
import {
  search, inspectOffer, inspectCurrentPage, quoteOffer, getCart, addToCart, changeCart, compareCart,
  configureMarketplaceBrowser,
} from './marketplace.mjs';
import { discoverQueries, planBasket } from './procurement.mjs';

const run = promisify(execFile);
const edgeMode = process.argv[2] === '--edge';
const [commandLine, cliName, cliFile] = process.argv.slice(edgeMode ? 3 : 2);
let browser = { start, status };
const protocols = new Set(['2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25']);
const string = { type: 'string', minLength: 1 };
const integer = { type: 'integer', minimum: 1 };
const cost = { type: 'integer', minimum: 0 };
const boolean = { type: 'boolean' };
const array = items => ({ type: 'array', items });
const object = (properties, required = [], extras = false) => ({
  type: 'object', properties, required, additionalProperties: extras,
});
const url = { ...string, format: 'uri' };
const part = object({ id: string, mpn: string, manufacturer: string, value: string, package: string,
  mount: string, pieces: integer, function: string, critical_parameters: array(string), candidate_mpns: array(string),
}, ['mpn']);
const check = object({ parameter: string, original: string, candidate: string,
  result: { enum: ['compatible', 'incompatible'] },
}, ['parameter', 'original', 'candidate', 'result']);
const equivalent = object({ mpn: string, search_reason: string, source_original: url, source_candidate: url,
  checks: array(check),
}, ['mpn', 'search_reason', 'source_original', 'source_candidate', 'checks']);
const costPolicy = object({ max_shipping_kopecks: cost, max_delivery_days: cost,
  max_total_kopecks: cost, allow_analogs: boolean,
});
const match = { enum: ['exact', 'analog'] };
const offerFields = { url, part_id: string, match, exact_checks: array(string),
  equivalence: equivalent, variant: array(string), lot_pieces: integer };

async function readOrder({ filename }) {
  if (!path.isAbsolute(filename)) throw Error('Укажите абсолютный путь к ведомости .order.xlsx.');
  const { stdout } = await run('powershell.exe', ['-NoProfile', '-ExecutionPolicy', 'Bypass',
    '-File', path.join(root, 'read-order.ps1'), filename], { timeout: 15000, windowsHide: true, maxBuffer: 2 * 1024 * 1024 });
  const parts = JSON.parse(stdout.trim());
  return { parts, count: parts.length, total_pieces: parts.reduce((sum, line) => sum + line.pieces, 0) };
}

const registry = new Map();
function add(name, description, inputSchema, handler, { readOnly = true, destructive = false, external = false } = {}) {
  registry.set(name, {
    spec: { name, description, inputSchema, annotations: {
      readOnlyHint: readOnly, destructiveHint: destructive, idempotentHint: !destructive, openWorldHint: external,
    } },
    handler,
  });
}

add('ali_browser_status', edgeMode ? 'Проверить подключение расширения и закреплённую вкладку Edge.' : 'Проверить Min и путь отдельного профиля.',
  object({}), () => browser.status());
add('ali_browser_start', edgeMode ? 'Показать закреплённую вкладку AliExpress в Edge.' : 'Открыть выбранный браузер с отдельным профилем AliExpress.',
  object({}), () => browser.start(), { readOnly: false, external: true });
if (!edgeMode) {
  add('ali_browser_select', 'Выбрать браузер min, chrome или edge. У каждого отдельный профиль AliExpress.',
    object({ browser: { enum: ['min', 'chrome', 'edge'] } }, ['browser']),
    ({ browser }) => selectBrowser(browser), { readOnly: false });
}
add('ali_read_order', 'Прочитать ведомость заказа .order.xlsx нашего редактора схем.',
  object({ filename: string }, ['filename']), readOrder);
add('ali_search_queries', 'Подготовить точные запросы и запросы аналогов по известным артикулам или функции и параметрам.',
  object({ part, limit: integer }, ['part']), ({ part: entry, limit }) => discoverQueries(entry, limit));
add('ali_search', 'Найти карточки AliExpress.ru. Цены в выдаче ориентировочные.',
  object({ query: string, limit: integer }, ['query']), search, { external: true });
add('ali_product', 'Получить варианты в карточке AliExpress.ru, текущую цену и условия доставки.',
  object({ url }, ['url']), inspectOffer, { external: true });
if (edgeMode) {
  add('ali_browser_bind', 'Открыть и закрепить новую вкладку AliExpress либо открепить текущую рабочую вкладку Edge.',
    object({ action: { enum: ['open_new', 'release'] } }, ['action']),
    ({ action }) => browser.bind(action), { readOnly: false, external: true });
  add('ali_current_page', 'Прочитать уже открытую карточку, выдачу или корзину без перехода и кликов.',
    object({}), inspectCurrentPage);
}
add('ali_quote', 'Выбрать точные варианты по надписи, выставить число лотов и прочитать текущую цену с доставкой. Возвращает quote_id.',
  object({ ...offerFields, pieces: integer }, ['url', 'lot_pieces', 'pieces']), quoteOffer, { external: true });
add('ali_plan', 'Сравнить полные цены для всего количества. Цены в целых копейках RUB. Нужна сумма за все лоты и цена доставки для той же партии.',
  object({ parts: array(part), offers: array(object(offerFields, [], true)), policy: costPolicy }, ['parts', 'offers']),
  ({ parts, offers, policy }) => planBasket(parts, offers, policy));
add('ali_cart', 'Прочитать корзину, варианты, количество лотов и доступные суммы. item_key и revision нужны для изменений.',
  object({}), getCart, { external: true });
add('ali_cart_add', 'Повторно проверить цену и доставку по quote_id и добавить лоты в корзину. preview=true только сверяет.',
  object({ quote_id: string, part, preview: boolean, max_total_kopecks: cost, policy: costPolicy }, ['quote_id', 'part']),
  addToCart, { readOnly: false, external: true });
add('ali_cart_set_lots', 'Установить число лотов строки корзины по item_key и актуальной revision. preview=true только сверяет.',
  object({ item_key: string, revision: string, lots: integer, preview: boolean }, ['item_key', 'revision', 'lots']),
  args => changeCart('quantity', args), { readOnly: false, external: true });
add('ali_cart_remove', 'Удалить одну конкретную строку по item_key и актуальной revision. preview=true показывает строку.',
  object({ item_key: string, revision: string, preview: boolean }, ['item_key', 'revision']),
  args => changeCart('remove', args), { readOnly: false, destructive: true, external: true });
add('ali_cart_compare', 'Сверить варианты и количество лотов в корзине с планом, показать расхождения и видимые суммы.',
  object({ plan: object({}, [], true) }, ['plan']), compareCart, { external: true });

function valid(schema, value, key) {
  if (schema.enum && !schema.enum.includes(value)) throw Error(`Недопустимое значение ${key}.`);
  if (schema.type === 'object') {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw Error(`Укажите объект ${key}.`);
    for (const name of schema.required || []) if (!(name in value)) throw Error(`Укажите ${key}.${name}.`);
    for (const [name, field] of Object.entries(value)) {
      if (Object.hasOwn(schema.properties, name)) valid(schema.properties[name], field, `${key}.${name}`);
      else if (schema.additionalProperties === false) throw Error(`Неизвестный параметр ${key}.${name}.`);
    }
  } else if (schema.type === 'array') {
    if (!Array.isArray(value)) throw Error(`Укажите массив ${key}.`);
    for (const item of value) valid(schema.items, item, key);
  } else if (schema.type === 'integer') {
    if (!Number.isSafeInteger(value) || value < schema.minimum) throw Error(`Укажите целое число ${key} ≥ ${schema.minimum}.`);
  } else if (schema.type === 'string') {
    if (typeof value !== 'string' || !value.trim()) throw Error(`Укажите текст ${key}.`);
  } else if (schema.type === 'boolean' && typeof value !== 'boolean') throw Error(`Укажите true или false в ${key}.`);
}

async function invoke(name, args) {
  const tool = registry.get(name);
  if (!tool) throw Error(`Инструмент ${name} отсутствует.`);
  valid(tool.spec.inputSchema, args, 'arguments');
  return tool.handler(args);
}

async function serve() {
  if (commandLine === '--start') {
    if (cliName && !edgeMode) await selectBrowser(cliName);
    console.log(JSON.stringify(await browser.start(), null, 2));
    return;
  }
  if (commandLine === '--call') {
    const input = cliFile ? JSON.parse((await readFile(cliFile, 'utf8')).replace(/^\uFEFF/, '')) : {};
    console.log(JSON.stringify(await invoke(cliName, input), null, 2));
    return;
  }

  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  const send = body => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...body }) + '\n');
  for await (const line of input) {
    let request;
    try { request = JSON.parse(line); } catch { send({ id: null, error: { code: -32700, message: 'Parse error' } }); continue; }
    if (!Object.hasOwn(request, 'id')) continue;
    const { id, method, params } = request;
    let result;
    if (method === 'initialize') {
      result = { protocolVersion: protocols.has(params?.protocolVersion) ? params.protocolVersion : '2025-11-25',
        serverInfo: { name: edgeMode ? 'aliexpress-edge' : 'aliexpress-min', version: '1.0.0' }, capabilities: { tools: {} } };
    } else if (method === 'tools/list') result = { tools: [...registry.values()].map(tool => tool.spec) };
    else if (method === 'ping') result = {};
    else if (method === 'tools/call') {
      try {
        const data = await invoke(params?.name, params?.arguments ?? {});
        result = { content: [{ type: 'text', text: JSON.stringify(data) }] };
      } catch (error) {
        result = { isError: true, content: [{ type: 'text', text: error.message }] };
      }
    } else { send({ id, error: { code: -32601, message: 'Method not found' } }); continue; }
    send({ id, result });
  }
}

async function main() {
  if (edgeMode) {
    const { createEdgeBrowser } = await import('../AliExpress-Edge/bridge.mjs');
    browser = await createEdgeBrowser();
    configureMarketplaceBrowser(browser);
  }
  try { await serve(); }
  finally { if (edgeMode) await browser.close(); }
}

main().catch(error => { console.error(error.message); process.exitCode = 1; });
