import assert from 'node:assert/strict';
import { execFile, spawn } from 'node:child_process';
import { mkdir, mkdtemp, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';

const testDir = path.dirname(fileURLToPath(import.meta.url));
const root = path.resolve(testDir, '..', '..');
const scratch = path.join(root, '.runtime', 'qa');
await mkdir(scratch, { recursive: true });
const profile = await mkdtemp(path.join(scratch, 'brawser-'));
const server = spawn(process.execPath, [path.resolve(testDir, '..', 'browser-mcp.mjs')], {
  env: { ...process.env, BRAWSERGPT_DATA_DIR: profile, BRAWSERGPT_FIXTURES_DIR: path.join(testDir, 'shops') },
  stdio: ['pipe', 'pipe', 'inherit'], windowsHide: true,
});

let sequence = 0;
const pending = new Map();
createInterface({ input: server.stdout }).on('line', line => {
  const payload = JSON.parse(line);
  const callback = pending.get(payload.id);
  if (callback) callback(payload);
});

function rpc(method, params) {
  return new Promise((resolve, reject) => {
    const id = ++sequence;
    const timer = setTimeout(() => { pending.delete(id); reject(Error('Timed out: ' + method)); }, 65_000);
    pending.set(id, payload => {
      clearTimeout(timer);
      pending.delete(id);
      if (payload.error) reject(Error(JSON.stringify(payload.error)));
      else resolve(payload.result);
    });
    server.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n');
  });
}

const call = (name, args = {}) => rpc('tools/call', { name, arguments: args });
async function tool(name, args) {
  const result = await call(name, args);
  assert.equal(result.isError, false, JSON.stringify(result.structuredContent));
  return result.structuredContent;
}

async function waitFor(predicate) {
  for (let step = 0; step < 40; step++) {
    const { state } = await tool('browser_info');
    if (predicate(state)) return state;
    await delay(150);
  }
  throw Error('Browser state did not reach the expected condition.');
}

async function png(filename) {
  const shot = await call('browser_screenshot');
  const image = shot.content[0];
  assert.equal(image.mimeType, 'image/png', JSON.stringify(shot.structuredContent));
  const data = Buffer.from(image.data, 'base64');
  assert.equal(data.subarray(1, 4).toString(), 'PNG');
  assert.ok(data.readUInt32BE(16) > 300);
  await writeFile(path.join(profile, filename), data);
}

const run = promisify(execFile);
let windowPid;
async function ui(elementId, value) {
  const args = ['-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', path.join(testDir, 'invoke-ui.ps1'), windowPid, elementId];
  if (value !== undefined) args.push(value);
  await run('powershell.exe', args, { windowsHide: true, timeout: 8000 });
}

try {
  await rpc('initialize', { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'brawser-smoke', version: '1' } });
  const { tools } = await rpc('tools/list');
  assert.ok(tools.some(candidate => candidate.name === 'shop_cart_add'));
  assert.equal((await tool('browser_info')).state.running, false);
  const started = await tool('browser_start');
  windowPid = started.state.window_pid;
  assert.equal(started.state.window_visible, true);
  await png('home.png');

  const productTabs = {};
  for (const store of ['chipdip', 'aliexpress']) {
    const found = await tool('shop_search', { store, query: 'NE555P' });
    const offer = found.data.results.offers[0];
    assert.match(offer.title, /NE555P/);
    const opened = await tool('shop_product', { url: offer.url });
    assert.equal(opened.data.tab_id, found.data.tab_id);
    productTabs[store] = opened.data.tab_id;
    const quantity = store === 'chipdip' ? 3 : 2;
    const choice = store === 'aliexpress' ? { variants: ['DIP-8'] } : {};
    const selected = await tool('shop_select', { quantity, ...choice });
    assert.equal(selected.data.product.lots, quantity);
    const prepared = await tool('shop_cart_add');
    assert.equal(prepared.data.status, 'preview');
    assert.equal(prepared.state.preview_id, prepared.data.preview_id);
    if (store === 'aliexpress') {
      await ui('CommitPurchase');
      await waitFor(state => state.operation === null && state.preview_id === null);
    } else {
      const added = await tool('shop_cart_add', { preview_id: prepared.data.preview_id });
      assert.equal(added.data.status, 'added', JSON.stringify(added.data));
    }
    const saved = await tool('shop_cart', { store });
    assert.equal(saved.data.cart.items.length, 1);
    assert.equal(saved.data.cart.items[0].lots, quantity);
    assert.ok(saved.data.revision);
    if (store === 'aliexpress') assert.ok(saved.data.cart.items[0].options.includes('DIP-8'));
    else assert.equal(saved.data.cart.items[0].delivery, '19 декабря');
    const stale = await call('shop_cart_add', { preview_id: prepared.data.preview_id });
    assert.equal(stale.structuredContent.code, 'preview_expired');
  }
  assert.notEqual(productTabs.chipdip, productTabs.aliexpress);
  await png('cart.png');
  await ui('Tab-' + productTabs.chipdip);
  await waitFor(state => state.active_tab_id === productTabs.chipdip);
  await tool('shop_product', { url: 'https://chipdip.brawser.test/product/ne555p.html?refresh=1' });
  await tool('shop_select', { quantity: 3 });
  assert.equal((await tool('shop_cart_add')).data.status, 'already_in_cart');

  await tool('browser_navigate', { url: 'https://chipdip.brawser.test/verification.html' });
  const challenged = await waitFor(state => state.manual?.reason === 'captcha');
  const challengedTab = challenged.tabs.find(tab => tab.tab_id === challenged.active_tab_id);
  assert.equal(challenged.manual.ready_to_resume, false);
  assert.equal((await call('browser_screenshot')).structuredContent.code, 'manual_required');
  assert.equal((await call('shop_cart', { store: 'chipdip' })).structuredContent.code, 'manual_required');
  await assert.rejects(ui('ResumeMcp'), /Unavailable test control ResumeMcp/);
  await ui('Tab-' + productTabs.aliexpress);
  await waitFor(state => state.active_tab_id === productTabs.aliexpress);
  await ui('OpenCheck');
  await waitFor(state => state.active_tab_id === challengedTab.tab_id);
  await ui('Tab-' + productTabs.aliexpress);
  await waitFor(state => state.active_tab_id === productTabs.aliexpress);
  const focused = await tool('browser_show', { manual_tab: true });
  assert.equal(focused.state.active_tab_id, challengedTab.tab_id);
  assert.equal(focused.state.manual.ready_to_resume, false);
  await ui('Address', 'https://chipdip.brawser.test/search.html');
  await ui('GoToAddress');
  await waitFor(state => state.tabs.some(tab => tab.tab_id === challengedTab.tab_id &&
    tab.revision > challengedTab.revision && !tab.loading));
  await waitFor(state => state.manual?.ready_to_resume === true);
  assert.equal((await call('browser_page')).structuredContent.code, 'manual_required');
  await ui('ResumeMcp');
  await waitFor(state => state.mode === 'mcp');
  assert.match((await tool('browser_page')).data.text, /Результаты поиска/);
  assert.ok((await tool('browser_scroll', { pixels: 380 })).data.y > 0);
  assert.equal((await tool('browser_zoom', { percent: 125 })).data.zoom, 1.25);
  const newTab = (await tool('browser_tab', { action: 'open' })).state.active_tab_id;
  assert.equal((await tool('browser_page')).data.home, true);
  await tool('browser_navigate', { tab_id: newTab, url: 'https://chipdip.brawser.test/search.html' });
  assert.match((await tool('browser_page')).data.title, /Поиск/);
  await tool('browser_navigate', { tab_id: newTab, url: 'https://chipdip.brawser.test/product/ne555p.html' });
  assert.match((await tool('browser_page')).data.title, /NE555P/);
  await tool('browser_history', { action: 'back', tab_id: newTab });
  await waitFor(state => state.tabs.some(tab => tab.tab_id === newTab && tab.url?.endsWith('/search.html') && !tab.loading));
  await tool('browser_tab', { action: 'close', tab_id: newTab });
  await tool('browser_handoff');
  assert.equal((await call('browser_zoom', { percent: 125 })).structuredContent.code, 'manual_required');
  await waitFor(state => state.manual?.ready_to_resume === true);
  await ui('ResumeMcp');
  await waitFor(state => state.mode === 'mcp');
  console.log('MCP: поиск, варианты, корзины, PNG и передача управления проверены.');
  console.log(profile);
} finally {
  try {
    const info = await call('browser_info');
    if (info.structuredContent?.state?.mode === 'manual') process.kill(windowPid);
    else await call('browser_close');
  } finally { server.stdin.end(); }
}
