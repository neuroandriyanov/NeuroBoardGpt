import { bridgeUrl, pairingToken } from './bridge-config.mjs';
import { cartDom, pageState, productDom, searchDom } from './page-dom.mjs';
import { assertUsable, isSamePage, navigationTarget, pageKind } from './tab-policy.mjs';

const alarm = 'aliexpress-bridge';
const readOrAct = new Map([['state', pageState], ['product', productDom], ['search', searchDom], ['cart', cartDom]]);
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
let running, client, lastContact = 0, linkError = '';

class DocumentLoadingError extends Error {
  constructor() { super('Дождитесь загрузки вкладки AliExpress.'); }
}

function pendingNavigation(tab) {
  return Boolean(tab.pendingUrl && tab.pendingUrl !== tab.url);
}

async function currentBinding() {
  const { binding } = await chrome.storage.session.get('binding');
  return binding;
}

async function bindTab(tabId) {
  await chrome.storage.session.set({ binding: { id: crypto.randomUUID(), tabId } });
}

async function localClient() {
  if (!client) {
    const { bridgeClient } = await chrome.storage.session.get('bridgeClient');
    client = bridgeClient ?? crypto.randomUUID();
    if (!bridgeClient) await chrome.storage.session.set({ bridgeClient: client });
  }
  return client;
}

async function showStatus() {
  const binding = await currentBinding();
  return { connected: Date.now() - lastContact < 28_000, pinned: Boolean(binding), error: linkError };
}

async function tabFor(bindingId) {
  const binding = await currentBinding();
  if (!binding) throw Error('Закрепите вкладку AliExpress в меню расширения Edge.');
  if (bindingId && bindingId !== binding.id) throw Error('Рабочая вкладка изменилась. Сверьте корзину и повторите.');
  let tab;
  try { tab = await chrome.tabs.get(binding.tabId); }
  catch { throw Error('Закреплённая вкладка закрыта. Закрепите вкладку AliExpress заново.'); }
  return { binding, tab };
}

async function documentContext(bindingId) {
  const { binding, tab } = await tabFor(bindingId);
  assertUsable(pageKind(tab.pendingUrl || tab.url, tab.title));
  if (pendingNavigation(tab)) throw new DocumentLoadingError();
  let result;
  try {
    [result] = await chrome.scripting.executeScript({
      target: { tabId: tab.id }, func: pageState, injectImmediately: true,
    });
  } catch {
    throw Error('Страница сменилась или недоступна для расширения. Проверьте открытую вкладку.');
  }
  const state = result?.result;
  if (!state || !result.documentId) throw Error('Edge не подтвердил текущую страницу.');
  assertUsable(pageKind(state.url, state.title));
  const committed = new URL(tab.url);
  if (!['interactive', 'complete'].includes(state.readyState) || state.url !== committed.origin + committed.pathname) {
    throw new DocumentLoadingError();
  }
  return { binding, tab, state, documentId: result.documentId };
}

async function follow(binding, url) {
  const target = navigationTarget(url);
  const before = await documentContext(binding);
  if (isSamePage(before.tab.url, target)) return before.state;
  await chrome.tabs.update(before.tab.id, { url: target });
  for (let attempt = 0; attempt < 42; attempt++) {
    await pause(400);
    const { tab } = await tabFor(binding);
    assertUsable(pageKind(tab.pendingUrl || tab.url, tab.title));
    if (tab.url && !pendingNavigation(tab) && !isSamePage(tab.url, before.tab.url)) {
      try {
        const updated = await documentContext(binding);
        if (!isSamePage(updated.tab.url, target)) throw Error('AliExpress открыл другую страницу. Проверьте вкладку.');
        return updated.state;
      } catch (error) {
        if (!(error instanceof DocumentLoadingError)) throw error;
      }
    }
  }
  throw Error('AliExpress не завершил переход. Проверьте открытую страницу.');
}

async function perform(command) {
  const args = command.args ?? {};
  if (command.action === 'open_tab') {
    if (await currentBinding()) throw Error('Сначала открепите текущую рабочую вкладку.');
    const tab = await chrome.tabs.create({ url: 'https://aliexpress.ru/', active: true });
    if (await currentBinding()) throw Error('Рабочая вкладка была выбрана в интерфейсе.');
    await bindTab(tab.id);
    return showStatus();
  }
  if (command.action === 'release_tab') {
    await chrome.storage.session.remove('binding');
    return showStatus();
  }
  if (command.action === 'page') {
    const info = await documentContext();
    return { binding: info.binding.id };
  }
  if (command.action === 'focus') {
    const { tab } = await tabFor();
    await chrome.windows.update(tab.windowId, { focused: true });
    await chrome.tabs.update(tab.id, { active: true });
    return { browser: 'edge', connected: true, pinned: true };
  }
  if (typeof args.binding !== 'string' || !args.binding) throw Error('Рабочая вкладка не подтверждена.');
  if (command.action === 'navigate') return follow(args.binding, args.url);
  if (command.action === 'read_or_act') {
    const func = readOrAct.get(args.name);
    if (!func || !Array.isArray(args.args)) throw Error('Операция страницы не поддерживается.');
    const info = await documentContext(args.binding);
    try {
      const [result] = await chrome.scripting.executeScript({
        target: { tabId: info.tab.id, documentIds: [info.documentId] }, func, args: args.args, injectImmediately: true,
      });
      if (!result || !Object.hasOwn(result, 'result')) throw Error('Операция страницы не завершилась.');
      return result.result;
    } catch {
      throw Error('Edge не подтвердил операцию страницы. Сверьте открытую вкладку и корзину.');
    }
  }
  throw Error('Неизвестная команда расширения.');
}

async function exchange(route, payload) {
  const reply = await fetch(bridgeUrl + '/v1/' + route, {
    method: 'POST', headers: { Authorization: 'Bearer ' + pairingToken, 'Content-Type': 'application/json' },
    body: JSON.stringify(payload), cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(18_000),
  });
  const data = await reply.json();
  if (!reply.ok) throw Error(data.error || 'Связь с MCP прервана.');
  lastContact = Date.now();
  linkError = '';
  return data;
}

async function loop() {
  const client = await localClient();
  while (true) {
    const { command } = await exchange('poll', { client, pinned: Boolean(await currentBinding()) });
    if (!command) continue;
    const reply = { client, id: command.id };
    try {
      reply.result = await perform(command);
      reply.ok = true;
    } catch (error) {
      reply.ok = false;
      reply.error = error.message;
    }
    // A command with an unconfirmed result must never be delivered a second time.
    await exchange('result', reply);
  }
}

function connect() {
  if (!running) {
    running = loop().catch(error => {
      lastContact = 0;
      linkError = error instanceof TypeError ? '' : error.message;
    }).finally(() => { running = null; });
  }
}

async function initialize() {
  if (!(await chrome.alarms.get(alarm))) await chrome.alarms.create(alarm, { periodInMinutes: 0.5 });
  connect();
}

chrome.runtime.onInstalled.addListener(() => { initialize().catch(() => {}); });
chrome.runtime.onStartup.addListener(() => { initialize().catch(() => {}); });
chrome.alarms.onAlarm.addListener(event => { if (event.name === alarm) connect(); });

chrome.tabs.onRemoved.addListener(tabId => {
  currentBinding().then(binding => {
    if (binding?.tabId === tabId) return chrome.storage.session.remove('binding');
  }).catch(() => {});
});

chrome.runtime.onMessage.addListener((msg, sender, respond) => {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL('popup.html')) return false;
  (async () => {
    if (msg?.action === 'pin') {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      if (!tab || pageKind(tab.url, tab.title) === 'external') throw Error('Откройте AliExpress.ru в этой вкладке.');
      await bindTab(tab.id);
    } else if (msg?.action === 'unpin') {
      await chrome.storage.session.remove('binding');
    } else if (msg?.action !== 'status') {
      throw Error('Неизвестное действие.');
    }
    connect();
    return showStatus();
  })().then(respond, error => respond({ error: error.message }));
  return true;
});

initialize().catch(() => {});
