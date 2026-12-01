import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { resolve } from 'node:path';

export async function connect(root, { folder = 'artifacts/app', pipe } = {}) {
  const child = spawn(resolve(root, folder, 'RoutePcb.Mcp.exe'), pipe ? ['--pipe', pipe] : [], { windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] });
  const pending = new Map(); let seq = 0;
  const exited = new Promise((resolve, reject) => { child.once('error', reject); child.once('close', code => code === 0 ? resolve() : reject(Error('MCP exit: ' + code))); });
  child.stderr.on('data', b => process.stderr.write(b));
  createInterface({ input: child.stdout }).on('line', line => {
    const message = JSON.parse(line), task = pending.get(message.id);
    if (!task) return;
    clearTimeout(task.timer); pending.delete(message.id);
    if (message.error) task.reject(Error(JSON.stringify(message.error))); else task.resolve(message.result);
  });
  const request = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++seq;
    const timer = setTimeout(() => { pending.delete(id); reject(Error('Timeout: ' + method)); }, 65000);
    pending.set(id, { resolve, reject, timer });
    child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n');
  });
  const tool = async (name, args = {}) => {
    const result = await request('tools/call', { name, arguments: args });
    if (result.isError) throw Error(JSON.stringify(result));
    return result.structuredContent ?? result;
  };
  await request('initialize', { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'zoom-check', version: '1' } });
  child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) + '\n');
  return { tool, listTools: async () => (await request('tools/list')).tools, close: async () => {
    child.stdin.end(); let timer;
    try { await Promise.race([exited, new Promise((_, reject) => { timer = setTimeout(() => reject(Error('MCP shutdown timeout')), 5000); })]); }
    finally { clearTimeout(timer); for (const task of pending.values()) clearTimeout(task.timer); child.kill(); }
  } };
}
