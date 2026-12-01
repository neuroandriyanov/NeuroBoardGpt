import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { access, copyFile, cp, mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:net';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as wait } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { extensionOrigin } from '../bridge.mjs';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const data = await realpath(path.join(root, 'data'));
const scratch = await mkdtemp(path.join(data, 'e2e-edge-'));
const profile = path.join(scratch, 'profile');
const edgeFiles = path.join(scratch, 'AliExpress-Edge');
const shared = path.join(scratch, 'AliExpress-Min');
const bundle = path.join(edgeFiles, 'build');
const manifest = JSON.parse(await readFile(path.join(root, 'build', 'manifest.json'), 'utf8'));
const product = 'https://aliexpress.ru/item/1005000000001.html';
const blocked = 'https://aliexpress.ru/item/1005000000002.html';
const variant = '10pcs FOD814A DIP';
const label = 'Оптопара FOD814A DIP, 10 шт.';
const fixtures = `<!doctype html><meta charset="utf-8"><title>Локальный макет AliExpress</title><main></main>
<img src="/fixture-slow-image" alt="">
<script>
const product = ${JSON.stringify(product)}, variant = ${JSON.stringify(variant)}, label = ${JSON.stringify(label)};
const main = document.querySelector('main');
let qty = 1;
const basket = () => Number(localStorage.getItem('edge-demo-basket') || 0);
function setBasket(q) { localStorage.setItem('edge-demo-basket', q); render(); }
function setQty(q) { qty = q; render(); }
function render() {
  const route = location.pathname;
  if (route === '/wholesale') {
    main.innerHTML = '<a href="' + product + '">120 ₽<br>' + label + '</a>';
  } else if (route === '/cart') {
    const n = basket();
    main.innerHTML = n === 0 ? '<p>В корзине ничего нет</p>' :
      '<article><a href="' + product + '">' + label + '</a><p class="SkuName">' + variant + '</p>' +
      '<div><button data-testid="productDecrementButton" onclick="setBasket(basket()-1)">-</button>' +
      '<span>' + n + '</span><button data-testid="productIncrementButton" onclick="setBasket(basket()+1)">+</button></div>' +
      '<span>120 ₽</span><button data-testid="productRemoveButton" onclick="setBasket(0)">Удалить</button></article>' +
      '<p class="CartSummary">Доставка 110 ₽</p><button data-testid="goToCheckout">К оформлению ' + (n * 120 + 110) + ' ₽</button>';
  } else if (route === new URL(product).pathname) {
    main.innerHTML = '<h1>' + label + '</h1><section class="Sku"><button aria-pressed="true">' + variant +
      '</button></section><div class="Product_Price">120 ₽</div>' +
      '<div class="Delivery_Rate">Доставка 110 ₽, до 10 дней</div>' +
      '<div class="Quantity"><button onclick="setQty(qty-1)">-</button><span>' + qty +
      '</span><button onclick="setQty(qty+1)">+</button></div><button onclick="setBasket(qty)">В корзину</button>';
  } else { main.innerHTML = '<a href="' + product + '">' + label + '</a>'; }
}
render();
</script>`;

async function until(read, reason, attempts = 50) {
  for (let i = 0; i < attempts; i++) {
    try {
      const value = await read();
      if (value) return value;
    } catch { /* Browser state may still be loading. */ }
    await wait(250);
  }
  throw Error(reason);
}

function rpc(send, register) {
  const pending = new Map();
  let id = 0;
  register(message => {
    const found = pending.get(message.id);
    if (found) found(message);
  });
  return async (method, params) => {
    const request = ++id;
    let timer;
    try {
      const reply = await new Promise((resolve, reject) => {
        pending.set(request, resolve);
        timer = setTimeout(() => reject(Error(method + ' did not respond')), 35_000).unref();
        send({ id: request, method, params });
      });
      if (reply.error) throw Error(reply.error.message);
      return reply.result;
    } finally {
      clearTimeout(timer);
      pending.delete(request);
    }
  };
}

async function connect(url, events = () => {}) {
  const socket = new WebSocket(url);
  const read = await new Promise((resolve, reject) => {
    socket.onopen = () => resolve(rpc(
      message => socket.send(JSON.stringify(message)),
      callback => { socket.onmessage = ({ data }) => {
        const message = JSON.parse(data);
        if (message.id) callback(message);
        else events(message);
      }; },
    ));
    socket.onerror = reject;
  });
  return { socket, read };
}

async function edgeBinary() {
  for (const directory of [process.env['ProgramFiles(x86)'], process.env.ProgramFiles, process.env.LOCALAPPDATA].filter(Boolean)) {
    const binary = path.join(directory, 'Microsoft', 'Edge', 'Application', 'msedge.exe');
    try { await access(binary); return binary; } catch { /* try another install location */ }
  }
  throw Error('Microsoft Edge was not found.');
}

let mcp, edge, edgeClosed, browser, page, popup;
try {
  const socket = createServer();
  await new Promise((resolve, reject) => {
    socket.once('error', reject);
    socket.listen(0, '127.0.0.1', resolve);
  });
  const port = socket.address().port;
  await new Promise(resolve => socket.close(resolve));
  const token = randomBytes(32).toString('base64url');
  await Promise.all([
    mkdir(path.join(edgeFiles, 'data'), { recursive: true }),
    mkdir(path.join(edgeFiles, 'extension'), { recursive: true }),
    mkdir(shared, { recursive: true }),
  ]);
  await Promise.all([
    cp(path.join(root, 'build'), bundle, { recursive: true }),
    copyFile(path.join(root, 'bridge.mjs'), path.join(edgeFiles, 'bridge.mjs')),
    writeFile(path.join(edgeFiles, 'bridge-settings.json'), JSON.stringify({ port })),
    writeFile(path.join(edgeFiles, 'extension', 'manifest.json'), JSON.stringify(manifest)),
    writeFile(path.join(edgeFiles, 'data', 'bridge-key.txt'), token),
    ...['server.mjs', 'browser.mjs', 'marketplace.mjs', 'procurement.mjs', 'page-dom.mjs'].map(file =>
      copyFile(path.join(root, '..', 'AliExpress-Min', file), path.join(shared, file))),
  ]);
  await writeFile(path.join(bundle, 'bridge-config.mjs'),
    `export const bridgeUrl = 'http://127.0.0.1:${port}';\nexport const pairingToken = '${token}';\n`);
  mcp = spawn(process.execPath, [path.join(shared, 'server.mjs'), '--edge'], { stdio: ['pipe', 'pipe', 'inherit'] });
  const lines = createInterface({ input: mcp.stdout });
  const call = rpc(message => mcp.stdin.write(JSON.stringify({ jsonrpc: '2.0', ...message }) + '\n'),
    callback => lines.on('line', line => callback(JSON.parse(line))));
  const info = await call('initialize', { protocolVersion: '2025-11-25' });
  assert.equal(info.serverInfo.name, 'aliexpress-edge');
  const invoke = async (name, arguments_ = {}) => {
    const result = await call('tools/call', { name, arguments: arguments_ });
    if (result.isError) throw Error(result.content[0].text);
    return JSON.parse(result.content[0].text);
  };
  const tools = await call('tools/list');
  assert(tools.tools.some(tool => tool.name === 'ali_current_page'));
  assert(tools.tools.some(tool => tool.name === 'ali_browser_bind'));
  assert(!tools.tools.some(tool => tool.name === 'ali_browser_select'));

  edge = spawn(await edgeBinary(), [
    `--user-data-dir=${profile}`, `--load-extension=${bundle}`,
    '--host-resolver-rules=MAP aliexpress.ru ~NOTFOUND',
    '--disable-background-networking', '--no-proxy-server',
    '--remote-debugging-port=0', '--remote-debugging-address=127.0.0.1',
    '--no-first-run', '--no-default-browser-check', 'about:blank',
  ], { stdio: 'ignore', windowsHide: true });
  edgeClosed = new Promise(resolve => edge.once('exit', resolve));
  const devtools = await until(async () => {
    const [port] = (await readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).split(/\r?\n/);
    const base = 'http://127.0.0.1:' + port;
    const tabs = () => fetch(base + '/json/list').then(response => response.json());
    const blank = (await tabs()).find(item => item.url === 'about:blank' && item.type === 'page');
    return blank && { base, tabs, blank };
  }, 'Edge test tab did not start');
  const version = await fetch(devtools.base + '/json/version').then(response => response.json());
  browser = await connect(version.webSocketDebuggerUrl);
  await until(async () => (await invoke('ali_browser_status')).connected, 'Extension did not connect to MCP');
  const errors = [];
  page = await connect(devtools.blank.webSocketDebuggerUrl, event => {
    if (event.method !== 'Fetch.requestPaused') return;
    const request = event.params;
    if (request.request.url === 'https://aliexpress.ru/fixture-slow-image') return;
    const isBlocked = request.request.url === blocked;
    const html = isBlocked ? '<title>Пройдите проверку</title><h1>Локальная проверка остановки</h1>' : fixtures;
    page.read('Fetch.fulfillRequest', {
      requestId: request.requestId, responseCode: isBlocked ? 429 : 200,
      responseHeaders: [{ name: 'Content-Type', value: 'text/html; charset=utf-8' }],
      body: Buffer.from(html, 'utf8').toString('base64'),
    }).catch(error => errors.push(error));
  });
  await page.read('Fetch.enable', { patterns: [{ urlPattern: 'https://aliexpress.ru/*', requestStage: 'Request' }] });
  await page.read('Page.navigate', { url: 'https://aliexpress.ru/' });
  await until(async () => (await page.read('Runtime.evaluate', { expression: 'document.title' })).result.value
    === 'Локальный макет AliExpress', 'Local fixture failed to load');
  assert.equal((await page.read('Runtime.evaluate', { expression: 'document.readyState' })).result.value, 'interactive');
  const popupUrl = extensionOrigin(manifest.key) + '/popup.html';
  const popupId = (await browser.read('Target.createTarget', { url: popupUrl, background: true })).targetId;
  const popupTab = await until(async () => (await devtools.tabs()).find(item => item.id === popupId && item.url === popupUrl),
    'Extension popup did not start');
  popup = await connect(popupTab.webSocketDebuggerUrl);
  await until(async () => (await popup.read('Runtime.evaluate', { expression: 'document.querySelector("#action")?.disabled === false' })).result.value,
    'Pin button did not initialize');
  const shellColor = await popup.read('Runtime.evaluate', { expression: 'getComputedStyle(document.body).backgroundColor' });
  assert.equal(shellColor.result.value, 'rgb(14, 24, 34)');
  await popup.read('Runtime.evaluate', { expression: 'document.querySelector("#action").click()' });
  await until(async () => (await popup.read('Runtime.evaluate', { expression: 'document.querySelector("#tab")?.textContent?.includes("закреплена")' })).result.value,
    'Popup did not pin the test tab');

  assert.equal((await invoke('ali_current_page')).kind, 'home');
  assert.equal((await invoke('ali_search', { query: 'FOD814A' })).offers[0].url, product);
  assert.deepEqual((await invoke('ali_product', { url: product })).selected, [variant]);
  const part = { id: '58', mpn: 'FOD814A', package: 'PDIP-4', value: 'FOD814A', pieces: 30 };
  const quote = await invoke('ali_quote', { url: product, variant: [variant], lot_pieces: 10, pieces: 30,
    part_id: part.id, match: 'exact', exact_checks: ['FOD814A', 'PDIP-4'] });
  const plan = await invoke('ali_plan', { parts: [part], offers: [quote] });
  assert.equal(plan.planned_total_kopecks, 47000);
  const added = await invoke('ali_cart_add', { quote_id: quote.quote_id, part });
  assert.equal(added.added.lots, 3);
  assert.equal(added.cart.total_kopecks, 47000);
  assert.equal((await invoke('ali_cart_compare', { plan })).complete, true);
  const changed = await invoke('ali_cart_set_lots', {
    item_key: added.added.item_key, revision: added.cart.revision, lots: 4,
  });
  assert.equal(changed.updated.lots, 4);
  await assert.rejects(invoke('ali_cart_remove', { item_key: added.added.item_key, revision: added.cart.revision }), /Корзина изменилась/);
  const removed = await invoke('ali_cart_remove', { item_key: changed.updated.item_key, revision: changed.cart.revision });
  assert.equal(removed.cart.empty, true);

  await assert.rejects(invoke('ali_product', { url: blocked }), /CAPTCHA/);
  await assert.rejects(invoke('ali_cart'), /CAPTCHA/);
  await assert.rejects(invoke('ali_browser_bind', { action: 'open_new' }), /Сначала открепите/);
  assert.equal((await invoke('ali_browser_bind', { action: 'release' })).pinned, false);
  await assert.rejects(invoke('ali_browser_start'), /Закрепите вкладку/);
  assert.equal((await invoke('ali_browser_bind', { action: 'open_new' })).pinned, true);
  assert.equal((await invoke('ali_browser_start')).pinned, true);
  assert.equal((await invoke('ali_browser_bind', { action: 'release' })).pinned, false);
  assert.equal(errors.length, 0);
  console.log('Edge offline integration passed: popup and MCP binding, search, quote, plan, cart, stale revision and CAPTCHA stop.');
} finally {
  popup?.socket.close();
  page?.socket.close();
  if (browser) {
    await Promise.race([browser.read('Browser.close').catch(() => {}), wait(2500)]);
    browser.socket.close();
  }
  if (edge && edge.exitCode === null && edge.signalCode === null) edge.kill();
  mcp?.stdin.end();
  if (edgeClosed) await Promise.race([edgeClosed, wait(2500)]);
  const checked = await realpath(scratch);
  if (path.dirname(checked) === data && path.basename(checked).startsWith('e2e-edge-')) {
    await rm(checked, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 });
  }
}
