import { spawn } from 'node:child_process';
import { access, mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { setTimeout as pause } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

export const root = path.dirname(fileURLToPath(import.meta.url));
const data = path.resolve(process.env.ALI_MIN_DATA_DIR || path.join(root, 'data'));
const selection = path.join(data, 'browser.json');
const cartUrl = 'https://aliexpress.ru/cart';

async function resolveBrowser(name) {
  if (name === 'min') {
    const executable = path.join(root, 'runtime', 'Min-v1.35.8', 'Min.exe');
    try { await access(executable); } catch { throw Error('Портативный Min не найден. Запустите setup.cmd.'); }
    return { name, executable, profile: path.join(data, 'min-profile') };
  }
  const packages = { chrome: ['Google', 'Chrome', 'Application', 'chrome.exe'],
    edge: ['Microsoft', 'Edge', 'Application', 'msedge.exe'] };
  if (!Object.hasOwn(packages, name)) throw Error('Доступны min, chrome и edge.');
  const folders = [process.env.LOCALAPPDATA, process.env.ProgramFiles, process.env['ProgramFiles(x86)']].filter(Boolean);
  for (const folder of folders) {
    const executable = path.join(folder, ...packages[name]);
    try {
      await access(executable);
      return { name, executable, profile: path.join(data, name + '-profile') };
    } catch { /* try the next standard location */ }
  }
  throw Error(`Браузер ${name} не найден в стандартных папках Windows.`);
}

async function preference() {
  try { return JSON.parse(await readFile(selection, 'utf8')).browser; }
  catch (error) { if (error.code === 'ENOENT') return 'min'; throw error; }
}

export async function selectBrowser(name) {
  const browser = await resolveBrowser(name);
  await mkdir(data, { recursive: true });
  await writeFile(selection, JSON.stringify({ browser: name }) + '\n', 'utf8');
  controlledTab = null;
  return { browser: name, profile: browser.profile };
}

function marketTab(tab) {
  try {
    const url = new URL(tab.url);
    return tab.type === 'page' && url.origin === 'https://aliexpress.ru' &&
      (/^\/(?:$|item\/|wholesale(?:$|\/)|cart$|\/.*_____tmd_____)/.test(url.pathname));
  } catch { return false; }
}

async function getJson(base, route) {
  const response = await fetch(base + route, { signal: AbortSignal.timeout(3500), redirect: 'error' });
  if (!response.ok) throw Error(`DevTools HTTP ${response.status}`);
  return response.json();
}

async function activeBrowser({ profile }) {
  try {
    const [port, browserPath] = (await readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).trim().split(/\r?\n/);
    if (!/^\d{1,5}$/.test(port) || !/^\/devtools\/browser\/[a-f0-9-]+$/i.test(browserPath)) return null;
    const base = `http://127.0.0.1:${port}`;
    const version = await getJson(base, '/json/version');
    if (new URL(version.webSocketDebuggerUrl).pathname !== browserPath) return null;
    return { base, version: version.Browser };
  } catch { return null; }
}

function launch({ executable, profile }, url) {
  const child = spawn(executable, [
    `--user-data-dir=${profile}`, '--remote-debugging-port=0',
    '--remote-debugging-address=127.0.0.1', url,
  ], { detached: true, stdio: 'ignore' });
  return new Promise((resolve, reject) => {
    child.once('error', reject);
    child.once('spawn', () => { child.unref(); resolve(); });
  });
}

let opening;
export function start() {
  if (!opening) opening = preference().then(resolveBrowser).then(startBrowser).finally(() => { opening = null; });
  return opening;
}

async function startBrowser(browser) {
  const live = await activeBrowser(browser);
  if (live) return { running: true, browser: browser.name, profile: browser.profile, runtime: live.version };
  await mkdir(browser.profile, { recursive: true });
  await launch(browser, cartUrl);
  for (let attempt = 0; attempt < 50; attempt++) {
    await pause(300);
    const ready = await activeBrowser(browser);
    if (ready) return { running: true, browser: browser.name, profile: browser.profile, runtime: ready.version };
  }
  throw Error('Браузер не открыл локальный интерфейс управления. Закройте окно этого профиля и запустите start-min.cmd.');
}

export async function status() {
  const name = await preference();
  const profile = path.join(data, name + '-profile');
  const live = await activeBrowser({ profile });
  const tabs = live ? await getJson(live.base, '/json/list').catch(() => []) : [];
  return { running: Boolean(live), browser: name, profile, runtime: live?.version,
    captcha: tabs.some(tab => tab.type === 'page' && isChallenge(tab)) };
}

let controlledTab;
async function getTab({ renewTab = false } = {}) {
  await start();
  const browser = await resolveBrowser(await preference());
  const live = await activeBrowser(browser);
  if (!live) throw Error('Браузер был закрыт. Повторите операцию.');
  const tabs = await getJson(live.base, '/json/list');
  const existing = tabs.find(tab => tab.id === controlledTab && marketTab(tab));
  if (existing && !renewTab) return existing;
  const marketTabs = tabs.filter(marketTab);
  const initial = marketTabs.find(isChallenge) ??
    marketTabs.find(tab => new URL(tab.url).pathname === '/cart') ?? marketTabs[0];
  if (initial && !controlledTab && !renewTab) {
    controlledTab = initial.id;
    return initial;
  }
  const previous = new Set(tabs.map(tab => tab.id));
  await launch(browser, cartUrl);
  for (let attempt = 0; attempt < 25; attempt++) {
    const next = (await getJson(live.base, '/json/list')).find(tab => marketTab(tab) && !previous.has(tab.id));
    if (next) { controlledTab = next.id; return next; }
    await pause(300);
  }
  throw Error('Не удалось открыть рабочую вкладку AliExpress. Откройте корзину в выбранном браузере и повторите.');
}

class Page {
  constructor(url) {
    this.ws = new WebSocket(url);
    this.pending = new Map();
    this.sequence = 0;
    this.ready = new Promise((resolve, reject) => {
      this.ws.addEventListener('open', resolve, { once: true });
      this.ws.addEventListener('error', () => reject(Error('Вкладка Min недоступна.')), { once: true });
    });
    this.ws.addEventListener('message', ({ data }) => {
      const message = JSON.parse(data);
      const waiter = this.pending.get(message.id);
      if (waiter) {
        if (message.error) waiter.reject(Error(message.error.message));
        else waiter.resolve(message.result);
      }
    });
    this.ws.addEventListener('close', () => {
      for (const waiter of this.pending.values()) waiter.reject(Error('Соединение с вкладкой закрыто.'));
    });
  }

  async call(method, params = {}) {
    await Promise.race([this.ready, pause(5000, null, { ref: false }).then(() => {
      throw Error('Не удалось подключиться к вкладке.');
    })]);
    const id = ++this.sequence;
    let timer;
    try {
      return await new Promise((resolve, reject) => {
        timer = setTimeout(() => reject(Error(`Вкладка не ответила на ${method}.`)), 15000);
        this.pending.set(id, { resolve, reject });
        this.ws.send(JSON.stringify({ id, method, params }));
      });
    } finally {
      clearTimeout(timer);
      this.pending.delete(id);
    }
  }

  async eval(fn, ...args) {
    const expression = `(${fn.toString()})(${args.map(arg => JSON.stringify(arg)).join(',')})`;
    const response = await this.call('Runtime.evaluate', { expression, returnByValue: true });
    if (response.exceptionDetails) throw Error(response.exceptionDetails.exception?.description || 'Не удалось прочитать страницу.');
    return response.result.value;
  }

  async go(url) {
    const previous = await this.eval(() => ({ url: location.href, title: document.title }));
    if (isChallenge(previous) || (previous.url === url && new URL(url).pathname.startsWith('/item/'))) {
      await this.validateMarketPage(previous);
      return;
    }
    const result = await this.call('Page.navigate', { url });
    if (result.errorText) throw Error(`Min не открыл страницу: ${result.errorText}`);
    await pause(1100);
    let state;
    for (let i = 0; i < 16; i++) {
      try { state = await this.eval(() => ({ url: location.href, state: document.readyState, title: document.title })); }
      catch (error) { if (!/context/i.test(error.message)) throw error; }
      if (state?.state !== 'loading' && state?.title) break;
      await pause(300);
    }
    if (!state) throw Error('Не удалось дождаться страницы AliExpress.');
    await this.validateMarketPage(state);
  }

  async validateMarketPage(state) {
    if (isChallenge(state)) await this.call('Page.bringToFront').catch(() => {});
    assertPage(state);
  }
}

function isChallenge(state) {
  return /_____tmd_____|captcha/i.test(state.url) || /пройдите проверку|verify you are human/i.test(state.title);
}

export function assertPage(state) {
  if (isChallenge(state)) {
    throw Error('AliExpress показал CAPTCHA. Ожидается ручная проверка в открытом профиле. Запросы к магазину приостановлены.');
  }
  const url = new URL(state.url);
  if (url.origin !== 'https://aliexpress.ru' || /^\/(?:login|account)(?:\/|$)/i.test(url.pathname)) {
    throw Error('Требуется вход в AliExpress. Войдите вручную в отдельном профиле браузера.');
  }
}

export async function usePage(action) {
  const tab = await getTab();
  const endpoint = new URL(tab.webSocketDebuggerUrl);
  if (endpoint.protocol !== 'ws:' || endpoint.hostname !== '127.0.0.1' ||
      !/^\/devtools\/page\/[a-f0-9]+$/i.test(endpoint.pathname)) throw Error('Недопустимый локальный адрес вкладки.');
  const page = new Page(endpoint.href);
  try { return await action(page); } finally { page.ws.close(); }
}
