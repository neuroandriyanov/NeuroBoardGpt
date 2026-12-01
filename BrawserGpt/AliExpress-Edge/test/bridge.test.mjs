import assert from 'node:assert/strict';
import { randomBytes, randomUUID } from 'node:crypto';
import test from 'node:test';
import { createBroker } from '../bridge.mjs';
import { assertUsable, navigationTarget, pageKind } from '../extension/tab-policy.mjs';

test('only catalog destinations accept automated navigation', () => {
  assert.equal(navigationTarget('https://aliexpress.ru/wholesale?SearchText=BAV99'), 'https://aliexpress.ru/wholesale?SearchText=BAV99');
  for (const target of [
    'https://aliexpress.ru/account',
    'https://aliexpress.ru/checkout',
    'https://aliexpress.ru//item/123.html/_____tmd_____/punish',
    'https://aliexpress.ru/item/123.html?foreign=value',
    'https://aliexpress.ru.evil.test/cart',
    'https://example.test@aliexpress.ru/cart',
  ]) assert.throws(() => navigationTarget(target));
  assert.throws(() => assertUsable(pageKind('https://aliexpress.ru/item/123.html', 'Пройдите проверку')), /CAPTCHA/);
  assert.throws(() => assertUsable(pageKind('https://aliexpress.ru/account')), /Вход/);
});

test('loopback authorizes only the paired extension and delivers a command at most once', async () => {
  const origin = 'chrome-extension://' + 'a'.repeat(32);
  const token = randomBytes(32).toString('base64url');
  const bridge = await createBroker({ token, port: 0, origin });
  const url = 'http://' + bridge.status().endpoint;
  const client = randomUUID();
  const call = (route, payload, headers = {}) => fetch(url + '/v1/' + route, {
    method: 'POST', headers: { Origin: origin, Authorization: 'Bearer ' + token, 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify(payload),
  });
  let poll;
  try {
    assert.equal((await call('poll', { client }, { Origin: 'https://aliexpress.ru' })).status, 403);
    assert.equal((await call('poll', { client }, { Authorization: 'Bearer invalid' })).status, 401);
    poll = call('poll', { client, pinned: true });
    for (let i = 0; i < 20 && !bridge.status().connected; i++) {
      await new Promise(resolve => setTimeout(resolve, 30));
    }
    assert.equal(bridge.status().pinned, true);
    const pending = bridge.command('page');
    const { command } = await (await poll).json();
    assert.equal(command.action, 'page');

    assert.equal((await call('poll', { client: randomUUID() })).status, 409);
    assert.equal((await call('result', { client, id: randomUUID(), ok: true })).status, 409);
    assert.equal((await call('result', { client, id: command.id, ok: true, result: { binding: 'fixture' } })).status, 200);
    assert.deepEqual(await pending, { binding: 'fixture' });
    assert.equal((await call('result', { client, id: command.id, ok: true })).status, 409);
  } finally {
    await bridge.close();
    await poll?.catch(() => {});
  }
});
