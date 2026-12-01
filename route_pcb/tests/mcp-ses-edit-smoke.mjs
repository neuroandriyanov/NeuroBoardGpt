import { connect } from './mcp-client.mjs';
import { resolve } from 'node:path';
import { readFile, writeFile } from 'node:fs/promises';
import assert from 'node:assert/strict';

const root = resolve(import.meta.dirname, '..');
const client = await connect(root, { folder: process.argv[2] ?? 'artifacts/app', pipe: `RoutePcb.SesVerification-${process.pid}` });
const tool = client.tool;
let s;
const guard = () => ({ sessionId: s.sessionId, expectedRevision: s.revision });
const edit = async operations => s = await tool('pcb_edit_apply', { ...guard(), operations });
const begin = async () => s = await tool('pcb_edit_begin');
const cancel = () => tool('pcb_edit_cancel', guard());
const commit = (allowUnrouted = false) => tool('pcb_edit_commit', { ...guard(), allowUnrouted });
const fixture = (await readFile(resolve(root, 'tests/RoutePcb.Tests/BoardEditingTests.cs'), 'utf8')).split('"""')[1];
const path = resolve(root, 'artifacts/qa/edit-fixture.dsn');
const output = resolve(root, 'artifacts/qa/edit-fixture.ses');
await writeFile(path, fixture);
const wait = async () => {
  for (let n = 0; n < 300; n++) {
    const status = await tool('pcb_routing_status');
    if (!['running', 'cancelling'].includes(status.state)) return status;
    await new Promise(r => setTimeout(r, 40));
  }
  throw Error('Routing timeout');
};
try {
  let board = await tool('pcb_open', { dsnPath: path });
  assert.ok(board.capabilities.sesExport && board.capabilities.boardEditing);
  const objects = await tool('pcb_list_objects', { limit: 500 });
  assert.equal(objects.total, 6);
  const via = objects.items.find(o => o.kind === 'via');
  const wire = objects.items.find(o => o.kind === 'wire');
  await begin();
  await assert.rejects(tool('pcb_export_ses', { path: output }));
  const stale = guard();
  await edit([{ operation: 'move_via', id: via.id, position: { x: 11, y: 10 } }]);
  assert.ok(s.validation.canCommit, JSON.stringify(s.validation));
  await assert.rejects(tool('pcb_edit_apply', { ...stale, operations: [{ operation: 'delete', id: wire.id }] }));
  await commit();
  const exported = await tool('pcb_export_ses', { path: output });
  assert.equal(exported.wires, 2); assert.equal(exported.vias, 1);
  let text = await readFile(output, 'utf8');
  assert.match(text, /\(via "V" 11000 10000/);
  await begin(); await edit([{ operation: 'move_wire', id: wire.id, dy: 2 }]);
  assert.ok(s.validation.brokenConnections.includes('N'));
  await assert.rejects(commit());
  await edit([{ operation: 'undo' }]); assert.ok(s.validation.canCommit);
  await edit([{ operation: 'set_width', id: wire.id, width: .1 }]);
  assert.ok(!s.validation.valid); await assert.rejects(commit(true));
  await cancel();
  assert.equal((await tool('pcb_get_board')).wireCount, 2);
  console.log('PASS MCP moves imported via/attached nodes; guards drafts, stale edits, broken connectivity and clearances; exports SES');

  await tool('pcb_start_routing', { stage: 1, searchStepMm: .5, maxExpandedNodes: 10000, maxNetMilliseconds: 3000 });
  assert.equal((await wait()).state, 'completed');
  await tool('pcb_start_routing', { stage: 2 }); const routed = await wait();
  assert.equal(routed.routed, 2, JSON.stringify(routed));
  await begin();
  await edit([{ operation: 'move_component', reference: 'A', position: { x: 3, y: 13 }, rotation: 45 }]);
  assert.ok(s.validation.valid && s.validation.brokenConnections.includes('N'), JSON.stringify(s.validation));
  await assert.rejects(commit()); board = await commit(true);
  assert.equal(board.routing.state, 'stopped'); assert.equal(board.routing.pending, 1);
  const reportPath = resolve(root, 'artifacts/qa/edit-fixture-report.json');
  await tool('pcb_export_routing_report', { path: reportPath });
  await tool('pcb_export_ses', { path: output });
  text = await readFile(output, 'utf8'); assert.match(text, /\(place "A" 3000 13000 front 45/);
  const restored = await tool('pcb_open', { dsnPath: path, routingReportPath: reportPath });
  assert.equal(restored.wireCount, board.wireCount); assert.equal(restored.viaCount, board.viaCount);
  const component = await tool('pcb_inspect_component', { reference: 'A' }); assert.equal(component.position.y, 13); assert.equal(component.rotation, 45);
  assert.equal(restored.routing.pending, 1);
  console.log('PASS moved component marks net pending, preserves partial copper and survives report restore + SES export');

  const backupPath = resolve(root, 'artifacts/qa/routing-before-ses-update.json');
  const saved = JSON.parse((await readFile(backupPath, 'utf8')).replace(/^\uFEFF/, ''));
  board = await tool('pcb_open', { dsnPath: saved.dsnPath, doPath: saved.doPath, routingReportPath: backupPath });
  assert.equal(board.routing.routed, 68); assert.equal(board.wireCount, 120); assert.equal(board.viaCount, 6);
  await begin(); await edit([{ operation: 'move_component', reference: 'R33', dx: 0, dy: 0 }]);
  board = await commit(); assert.equal(board.routing.routed, 68);
  const actualSes = resolve(root, 'artifacts/qa/test-routed-staged.ses');
  await tool('pcb_export_ses', { path: actualSes }); text = await readFile(actualSes, 'utf8');
  assert.equal((text.match(/\(wire /g) ?? []).length, 120); assert.equal((text.match(/\(via /g) ?? []).length, 6);
  assert.equal((text.match(/\(place /g) ?? []).length, 133);
  await tool('pcb_manual_begin', { net: 'Net@141' });
  const manual = await tool('pcb_manual_check'); assert.ok(manual.validation.canCommit);
  await tool('pcb_manual_finish');
  await tool('pcb_export_routing_report', { path: resolve(root, 'artifacts/qa/staged-ses-report.json') });
  console.log('PASS actual board restored: 68 nets, 120 wires, 6 vias, 133 placements; Net@141 remains legal');
} finally { await client.close(); }
