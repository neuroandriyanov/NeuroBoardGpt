import { execFile, spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { access } from 'node:fs/promises';
import { createConnection } from 'node:net';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const root = path.dirname(fileURLToPath(import.meta.url));
const dataDir = path.resolve(process.env.BRAWSERGPT_DATA_DIR || path.join(root, '..', '.runtime', 'brawsergpt'));
const digest = createHash('sha256').update(dataDir.toLowerCase()).digest('hex').slice(0, 24);
const pipeName = '\\\\.\\pipe\\NeuroBoardGpt.Brawser.' + digest;
const desktop = path.join(root, 'Desktop', 'bin', 'Release', 'net10.0-windows', 'BrawserGpt.exe');
const run = promisify(execFile);

function requestBrowser(method, args = {}, timeout = 60_000) {
  return new Promise((resolve, reject) => {
    const socket = createConnection(pipeName, () => socket.write(JSON.stringify({ method, args }) + '\n'));
    let response = '';
    const timer = setTimeout(() => socket.destroy(Error('Браузер не ответил. Проверьте вкладку и состояние операции.')), timeout);
    socket.setEncoding('utf8');
    socket.on('data', chunk => {
      response += chunk;
      const end = response.indexOf('\n');
      if (end === -1) return;
      try { resolve(JSON.parse(response.slice(0, end))); }
      catch (error) { reject(error); }
      socket.destroy();
    });
    socket.on('error', reject);
    socket.on('close', () => {
      clearTimeout(timer);
      if (!response.includes('\n')) reject(Error('Связь с окном браузера прервана.'));
    });
  });
}

const absent = error => ['ENOENT', 'ECONNREFUSED'].includes(error.code);
let opening;

async function launchBrowser() {
  try { await access(desktop); }
  catch { throw Error('Соберите приложение через BrawserGpt\\build.ps1 или запустите start-browser.cmd.'); }
  const args = ['--data', dataDir];
  if (process.env.BRAWSERGPT_FIXTURES_DIR)
    args.push('--fixtures', path.resolve(process.env.BRAWSERGPT_FIXTURES_DIR));
  await new Promise((resolve, reject) => {
    const child = spawn(desktop, args, { detached: true, stdio: 'ignore' });
    child.once('error', reject);
    child.once('spawn', () => { child.unref(); resolve(); });
  });
  for (let attempt = 0; attempt < 50; attempt++) {
    try { return await requestBrowser('browser_show', {}, 2000); }
    catch (error) { if (!absent(error)) throw error; }
    await delay(200);
  }
  throw Error('Окно браузера не подключилось к локальному каналу.');
}

async function startBrowser(args = {}) {
  try { return await requestBrowser('browser_show', args); }
  catch (error) { if (!absent(error)) throw error; }
  opening ??= launchBrowser().finally(() => { opening = undefined; });
  const started = await opening;
  return args.manual_tab ? requestBrowser('browser_show', args) : started;
}

async function readOrder(filename) {
  if (!path.isAbsolute(filename) || !filename.toLowerCase().endsWith('.order.xlsx'))
    throw Error('Укажите абсолютный путь к ведомости SchemGpt с расширением .order.xlsx.');
  const { stdout } = await run('powershell.exe', ['-NoProfile', '-ExecutionPolicy', 'Bypass',
    '-File', path.join(root, 'AliExpress-Min', 'read-order.ps1'), filename],
  { timeout: 15_000, windowsHide: true, maxBuffer: 2 * 1024 * 1024 });
  const parts = JSON.parse(stdout.trim());
  return { ok: true, data: { parts, count: parts.length, total_pieces: parts.reduce((sum, part) => sum + part.pieces, 0) } };
}

const string = maxLength => ({ type: 'string', minLength: 1, maxLength });
const integer = (minimum, maximum) => ({ type: 'integer', minimum, maximum });
const store = { type: 'string', enum: ['chipdip', 'aliexpress'] };
const tab = string(64);
const url = { ...string(3500), format: 'uri' };
const tools = new Map();

function register(name, description, properties = {}, required = [], { write = false, external = false, idempotent = true } = {}) {
  tools.set(name, { name, description, inputSchema: { type: 'object', properties, required, additionalProperties: false },
    annotations: { readOnlyHint: !write, destructiveHint: false, idempotentHint: idempotent, openWorldHint: external } });
}

register('browser_info', 'Состояние окна, активная вкладка, список вкладок, загрузка, предпросмотр корзины и ручной режим.');
register('browser_start', 'Запустить браузер закупок или показать уже открытое окно.', {}, [], { write: true });
register('browser_show', 'Показать окно. manual_tab=true переводит фокус на вкладку, ожидающую ручной проверки.',
  { manual_tab: { type: 'boolean' } }, [], { write: true });
register('browser_close', 'Закрыть окно браузера с сохранением профиля.', {}, [], { write: true });
register('browser_tab', 'Открыть пустую вкладку, выбрать или закрыть вкладку по tab_id.',
  { action: { type: 'string', enum: ['open', 'select', 'close'] }, tab_id: tab }, ['action'], { write: true, idempotent: false });
register('browser_navigate', 'Открыть HTTP или HTTPS в выбранной вкладке. Состояние загрузки доступно в browser_info.',
  { url, tab_id: tab }, ['url'], { write: true, external: true });
register('browser_history', 'Назад, вперёд или обновление в выбранной вкладке.',
  { action: { type: 'string', enum: ['back', 'forward', 'reload'] }, tab_id: tab }, ['action'],
  { write: true, external: true, idempotent: false });
register('browser_stop', 'Остановить загрузку активной вкладки.', {}, [], { write: true });
register('browser_page', 'Прочитать заголовок, видимый текст и ссылки активной вкладки.');
register('browser_scroll', 'Прокрутить активную страницу на заданное число пикселей.',
  { pixels: integer(-10000, 10000) }, ['pixels'], { write: true, idempotent: false });
register('browser_zoom', 'Установить масштаб активной вкладки в процентах.',
  { percent: integer(25, 300) }, ['percent'], { write: true });
register('browser_screenshot', 'Получить PNG видимой области активной вкладки как изображение MCP.');
register('browser_handoff', 'Передать управление человеку в окне браузера. Возобновление подтверждается кнопкой в окне.',
  {}, [], { write: true });
register('shop_read_order', 'Прочитать ведомость SchemGpt .order.xlsx по абсолютному пути.',
  { filename: string(3500) }, ['filename']);
register('shop_search', 'Найти предложения по артикулу или названию. Выдача содержит ссылки и видимые подсказки о цене.',
  { store, query: string(160), limit: integer(1, 50) }, ['store', 'query'], { write: true, external: true });
register('shop_product', 'Прочитать текущую карточку или открыть карточку по URL. Вернуть цены, варианты и выбранное количество.',
  { url }, [], { write: true, external: true });
register('shop_select', 'Выбрать варианты по точным надписям и количество. Количество означает штуки для ЧИП и ДИП и лоты для AliExpress.',
  { variants: { type: 'array', items: string(150), maxItems: 8, uniqueItems: true }, quantity: integer(1, 9999) },
  [], { write: true, external: true });
register('shop_cart', 'Открыть корзину магазина и получить видимые строки и ревизию.',
  { store }, ['store'], { write: true, external: true });
register('shop_cart_add', 'Без preview_id сверить карточку и корзину и показать предпросмотр. С preview_id подтвердить добавление проверенного варианта и перечитать магазин.',
  { preview_id: string(64) }, [], { write: true, external: true });
register('shop_cart_cancel', 'Отменить предпросмотр добавления.', {}, [], { write: true });

function validate(schema, value, key) {
  const invalid = () => { throw Error('Недопустимый параметр ' + key + '.'); };
  if (schema.enum && !schema.enum.includes(value)) invalid();
  if (schema.type === 'object') {
    if (!value || typeof value !== 'object' || Array.isArray(value)) invalid();
    for (const name of schema.required)
      if (!Object.hasOwn(value, name)) throw Error('Укажите параметр ' + name + '.');
    for (const [name, item] of Object.entries(value)) {
      if (!Object.hasOwn(schema.properties, name)) throw Error('Неизвестный параметр ' + name + '.');
      validate(schema.properties[name], item, name);
    }
  } else if (schema.type === 'string') {
    if (typeof value !== 'string' || !value.trim() || value.length > (schema.maxLength ?? Infinity)) invalid();
  } else if (schema.type === 'integer') {
    if (!Number.isInteger(value) || value < schema.minimum || value > schema.maximum) invalid();
  } else if (schema.type === 'boolean') {
    if (typeof value !== 'boolean') invalid();
  } else if (schema.type === 'array') {
    if (!Array.isArray(value) || value.length > schema.maxItems || new Set(value).size !== value.length) invalid();
    for (const item of value) validate(schema.items, item, key);
  }
}

async function invoke(name, args) {
  const spec = tools.get(name);
  if (!spec) throw Error('Инструмент отсутствует.');
  validate(spec.inputSchema, args, 'arguments');
  if (name === 'shop_read_order') return readOrder(args.filename);
  if (name === 'browser_start' || name === 'browser_show') return startBrowser(args);
  try { return await requestBrowser(name, args); }
  catch (error) {
    if (!absent(error)) throw error;
    if (name === 'browser_info' || name === 'browser_close')
      return { ok: true, state: { running: false, tabs: [] } };
    await startBrowser();
    return requestBrowser(name, args);
  }
}

function toolResult(result) {
  if (result.data?.base64 && result.data?.mime_type === 'image/png') {
    const { base64, ...metadata } = result.data;
    return { content: [{ type: 'image', mimeType: metadata.mime_type, data: base64 }],
      structuredContent: { ...result, data: metadata } };
  }
  return { isError: !result.ok, content: [{ type: 'text', text: JSON.stringify(result) }], structuredContent: result };
}

async function handle(request, send) {
  if (!request || !Object.hasOwn(request, 'id')) return;
  const { id, method, params } = request;
  switch (method) {
    case 'initialize': {
      const versions = ['2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25'];
      send({ id, result: {
        protocolVersion: versions.includes(params?.protocolVersion) ? params.protocolVersion : versions.at(-1),
        serverInfo: { name: 'brawser-gpt', version: '1.0.0' }, capabilities: { tools: {} },
        instructions: 'Начните с browser_info. Для закупок используйте shop_search, shop_product, shop_select и shop_cart_add. В режиме manual дождитесь подтверждения пользователя в окне.',
      } });
      break;
    }
    case 'ping': send({ id, result: {} }); break;
    case 'tools/list': send({ id, result: { tools: [...tools.values()] } }); break;
    case 'tools/call':
      try { send({ id, result: toolResult(await invoke(params?.name, params?.arguments ?? {})) }); }
      catch (error) { send({ id, result: toolResult({ ok: false, code: 'tool_error', message: error.message }) }); }
      break;
    default: send({ id, error: { code: -32601, message: 'Method not found' } });
  }
}

async function main() {
  if (process.argv[2] === '--start') {
    const result = await startBrowser();
    if (!result.ok) throw Error(result.message);
    return;
  }
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  const pending = new Set();
  const send = body => process.stdout.write(JSON.stringify({ jsonrpc: '2.0', ...body }) + '\n');
  for await (const line of input) {
    let request;
    try { request = JSON.parse(line); }
    catch { send({ id: null, error: { code: -32700, message: 'Parse error' } }); continue; }
    const task = handle(request, send).finally(() => pending.delete(task));
    pending.add(task);
  }
  await Promise.allSettled(pending);
}

main().catch(error => { console.error(error.message); process.exitCode = 1; });
