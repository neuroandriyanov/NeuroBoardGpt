const connection = document.querySelector('#connection');
const tab = document.querySelector('#tab');
const action = document.querySelector('#action');
const errorText = document.querySelector('#error');
let pinned = false, busy = false, actionError = '';

function render(state) {
  connection.textContent = state.connected ? 'MCP подключён' : 'Ожидаю MCP';
  connection.dataset.online = String(Boolean(state.connected));
  pinned = Boolean(state.pinned);
  action.dataset.pinned = String(pinned);
  tab.textContent = pinned ? 'Вкладка AliExpress закреплена' : 'Рабочая вкладка не выбрана';
  action.textContent = pinned ? 'Открепить вкладку' : 'Закрепить вкладку';
  action.disabled = busy;
  errorText.textContent = actionError || state.error || '';
  errorText.hidden = !errorText.textContent;
}

async function refresh() {
  if (busy) return;
  try { render(await chrome.runtime.sendMessage({ action: 'status' })); }
  catch { render({ error: 'Расширение не ответило. Откройте меню заново.' }); }
}

action.addEventListener('click', async () => {
  busy = true;
  action.disabled = true;
  actionError = '';
  try {
    const answer = await chrome.runtime.sendMessage({ action: pinned ? 'unpin' : 'pin' });
    if (answer.error) actionError = answer.error;
  } catch {
    actionError = 'Не удалось изменить рабочую вкладку.';
  } finally {
    busy = false;
    await refresh();
  }
});
await refresh();
setInterval(refresh, 1500);
