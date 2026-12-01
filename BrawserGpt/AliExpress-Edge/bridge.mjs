import { createHash, randomUUID, timingSafeEqual } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { cartDom, pageState, productDom, searchDom } from '../AliExpress-Min/page-dom.mjs';

const maxBodyBytes = 512 * 1024;
const peerTimeout = 35_000;
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const pageActions = new Map([[pageState, 'state'], [searchDom, 'search'], [productDom, 'product'], [cartDom, 'cart']]);

export function extensionOrigin(key) {
  const hex = createHash('sha256').update(Buffer.from(key, 'base64')).digest('hex').slice(0, 32);
  return 'chrome-extension://' + [...hex].map(c => String.fromCharCode(97 + parseInt(c, 16))).join('');
}

function send(res, status, payload = {}) {
  if (res.destroyed || res.writableEnded) return;
  res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
  res.end(JSON.stringify(payload));
}

async function body(req) {
  const chunks = [];
  let length = 0;
  for await (const chunk of req) {
    length += chunk.length;
    if (length > maxBodyBytes) throw Error('Сообщение расширения превышает допустимый размер.');
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

export async function createBroker({ token, port, origin }) {
  if (!/^[A-Za-z0-9_-]{43}$/.test(token) || !/^chrome-extension:\/\/[a-p]{32}$/.test(origin)) {
    throw Error('Проверьте локальные файлы расширения. Запустите setup-edge.cmd.');
  }
  const secret = Buffer.from('Bearer ' + token);
  let peer, pendingPoll, pendingJob;

  const isConnected = () => Boolean(peer && Date.now() - peer.seen < peerTimeout);

  function status() {
    const connected = isConnected();
    return {
      browser: 'edge', transport: 'extension', connected, pinned: connected && peer.pinned,
      endpoint: `127.0.0.1:${server.address().port}`,
    };
  }

  function releasePoll(payload) {
    const poll = pendingPoll;
    if (!poll) return;
    pendingPoll = null;
    clearTimeout(poll.timer);
    send(poll.res, 200, payload);
  }

  function finish(error, result) {
    const job = pendingJob;
    if (!job) return;
    pendingJob = null;
    clearTimeout(job.timer);
    if (error) job.reject(Error(error));
    else job.resolve(result);
  }

  function deliver() {
    if (pendingPoll && pendingJob && !pendingJob.delivered) {
      pendingJob.delivered = true;
      releasePoll({ command: pendingJob.message });
    }
  }

  function authorized(req) {
    const supplied = Buffer.from(req.headers.authorization || '');
    return supplied.length === secret.length && timingSafeEqual(supplied, secret);
  }

  const server = createServer((req, res) => {
    const validHost = req.headers.host === `127.0.0.1:${server.address().port}`;
    const validRoute = ['/v1/poll', '/v1/result'].includes(req.url);
    if (!validHost || !validRoute || req.headers.origin !== origin) {
      send(res, 403, { error: 'Допускается только установленное расширение Edge.' });
      return;
    }
    res.setHeader('Access-Control-Allow-Origin', origin);
    if (req.method === 'OPTIONS') {
      res.setHeader('Access-Control-Allow-Methods', 'POST');
      res.setHeader('Access-Control-Allow-Headers', 'authorization, content-type');
      res.setHeader('Access-Control-Allow-Private-Network', 'true');
      res.writeHead(204).end();
      return;
    }
    if (req.method !== 'POST' || !authorized(req)) {
      send(res, 401, { error: 'Локальный ключ расширения не совпадает. Обновите сборку через setup-edge.cmd.' });
      return;
    }
    handle(req, res).catch(() => send(res, 400, { error: 'Неверное сообщение расширения.' }));
  });

  async function handle(req, res) {
    const data = await body(req);
    if (!data || !uuid.test(data.client)) throw Error('Client id missing');
    if (req.url === '/v1/result') {
      if (!peer || data.client !== peer.id || pendingJob?.message.id !== data.id || !pendingJob.delivered) {
        send(res, 409, { error: 'Срок команды истёк.' });
        return;
      }
      peer.seen = Date.now();
      finish(data.ok === true ? null : String(data.error || 'Расширение не выполнило команду.').slice(0, 500), data.result);
      send(res, 200, { ok: true });
      return;
    }

    if (isConnected() && peer.id !== data.client) {
      send(res, 409, { error: 'Расширение уже подключено из другого профиля Edge.' });
      return;
    }
    if (peer?.id !== data.client) finish('Подключение Edge сменилось. Сверьте открытую вкладку и корзину.');
    peer = { id: data.client, seen: Date.now(), pinned: data.pinned === true };
    releasePoll({});
    const poll = { res, timer: setTimeout(() => releasePoll({}), 11_000) };
    pendingPoll = poll;
    res.on('close', () => {
      if (pendingPoll === poll) {
        clearTimeout(poll.timer);
        pendingPoll = null;
      }
    });
    deliver();
  }

  try {
    await new Promise((resolve, reject) => {
      server.once('error', reject);
      server.listen(port, '127.0.0.1', resolve);
    });
  } catch (error) {
    if (error.code === 'EADDRINUSE') throw Error(`Локальный порт Edge ${port} уже занят. Проверьте, не запущен ли второй aliexpress-edge.`);
    throw error;
  }

  function command(action, args = {}) {
    if (!isConnected()) throw Error('Расширение Edge пока не подключено. Откройте его меню в Edge и закрепите вкладку AliExpress.');
    if (pendingJob) throw Error('Расширение уже выполняет команду.');
    return new Promise((resolve, reject) => {
      pendingJob = {
        message: { id: randomUUID(), action, args }, resolve, reject, delivered: false,
        timer: setTimeout(() => finish('Edge не подтвердил команду. Сначала проверьте открытую вкладку и корзину.'), 30_000),
      };
      deliver();
    });
  }

  function close() {
    releasePoll({});
    finish('Локальный MCP завершён.');
    return new Promise(resolve => {
      server.close(resolve);
      server.closeAllConnections();
    });
  }

  return { status, command, close };
}

export async function createEdgeBrowser() {
  const read = name => readFile(new URL(name, import.meta.url), 'utf8');
  let token;
  try { token = (await read('./data/bridge-key.txt')).trim(); }
  catch { throw Error('Нет локального ключа Edge. Запустите setup-edge.cmd.'); }
  const [settings, manifest] = await Promise.all([
    read('./bridge-settings.json').then(JSON.parse),
    read('./extension/manifest.json').then(JSON.parse),
  ]);
  const broker = await createBroker({ token, port: settings.port, origin: extensionOrigin(manifest.key) });
  return {
    ...broker,
    start: () => broker.command('focus'),
    bind: action => broker.command(action === 'open_new' ? 'open_tab' : 'release_tab'),
    async usePage(action) {
      const { binding } = await broker.command('page');
      return action({
        go: url => broker.command('navigate', { binding, url }),
        eval(fn, ...args) {
          const name = pageActions.get(fn);
          if (!name) throw Error('Эта операция отсутствует в расширении Edge.');
          return broker.command('read_or_act', { binding, name, args });
        },
      });
    },
  };
}
