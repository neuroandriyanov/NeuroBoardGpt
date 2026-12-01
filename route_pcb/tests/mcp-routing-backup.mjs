import { resolve } from 'node:path';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import assert from 'node:assert/strict';
import { connect } from './mcp-client.mjs';

const root = resolve(import.meta.dirname, '..');
const client = await connect(root);
const path = resolve(root, process.argv[2] ?? 'artifacts/qa/routing-before-zoom-update.json');
const sha = s => createHash('sha256').update(s.replace(/^\uFEFF/, '')).digest('hex').toUpperCase();
try {
  const board = await client.tool('pcb_get_board');
  assert.equal(board.routing.stage, 2); assert.ok(!['running', 'cancelling'].includes(board.routing.state));
  await mkdir(resolve(root, 'artifacts/qa'), { recursive: true });
  await client.tool('pcb_export_routing_report', { path });
  const report = JSON.parse((await readFile(path, 'utf8')).replace(/^\uFEFF/, ''));
  const order = await client.tool('pcb_get_routing_order', { stage: 1, limit: 500, includePaths: true });
  // The original 0.4 report predates resumable reports; normalise its tool projection into the core model.
  const nets = order.items.map(({ vias, viaGeometry, ...n }) => ({ ...n, vias: viaGeometry ?? [] }));
  report.stage1Order ??= { searchStepMm: board.routing.actualSearchStepMm, nets, cancelled: false, elapsedMs: 0 };
  report.dsnHash = sha(await readFile(board.dsnPath, 'utf8'));
  const rules = await client.tool('pcb_get_rules');
  if (board.doPath) assert.equal(sha(await readFile(board.doPath, 'utf8')), sha(rules.commands.sourceText), 'DO was changed outside the app');
  report.doHash = sha(rules.commands.sourceText);
  report.viewState = board;
  await writeFile(path, JSON.stringify(report));
  console.log(JSON.stringify({ saved: path, committedNets: report.nets.filter(n => n.committed).length, wireCount: board.wireCount, viaCount: board.viaCount }));
} finally { await client.close(); }
