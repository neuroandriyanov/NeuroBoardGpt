import { resolve } from 'node:path';
import { writeFile, mkdir } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { connect } from './mcp-client.mjs';

const root = resolve(import.meta.dirname, '..');
const dir = resolve(root, 'artifacts/qa'); await mkdir(dir, { recursive: true });
const client = await connect(root, { folder: 'artifacts/manual-update', pipe: 'RoutePcb.ManualVerification' });
const tool = client.tool;
const dsnPath = resolve(dir, 'manual-fixture.dsn'), doPath = resolve(dir, 'manual-fixture.do');
const report = resolve(dir, 'manual-draft-report.json');
await writeFile(dsnPath, `(pcb manual (resolution mm 1000)
 (structure (layer Top (type signal)) (layer Bottom (type signal))
 (boundary (rect pcb 0 0 20 20)) (rule (width .2) (clearance .2))
 (keepout wall (rect Top 9 0 11 12)) (via V))
 (library (image P (pin S 1 0 0)) (padstack S (shape (rect Top -1 -.3 1 .3)))
 (padstack V (shape (circle Top .6)) (shape (circle Bottom .6))))
 (placement (component P (place A1 2 17 front 0) (place A2 5 17 front 0)
 (place B1 2 10 front 0) (place B2 18 10 front 0)
 (place C1 2 2 front 0) (place C2 18 2 front 0)))
 (network (net A_Short (pins A1-1 A2-1)) (net B_Help (pins B1-1 B2-1)) (net C_Later (pins C1-1 C2-1))))`);
await writeFile(doPath, 'unit mm\n# route_pcb attempts 1\n# route_pcb on_failure continue\n');
async function wait(end, max = 300) {
  for (let i = 0; i < max; i++) { const s = await tool('pcb_routing_status'); if (end.includes(s.state)) return s; await new Promise(r => setTimeout(r, 100)); }
  throw Error('Routing did not reach ' + end);
}
let s;
const guard = () => ({ sessionId: s.sessionId, expectedRevision: s.revision });
const edit = async (...operations) => { s = await tool('pcb_manual_edit', { ...guard(), operations }); return s; };
const nodes = pts => pts.map(([x, y, radiusMm]) => ({ position: { x, y }, ...(radiusMm ? { radiusMm } : {}) }));
const path = { operation: 'set_path', path: 'manual-b', layer: 'Top', nodes: nodes([[2, 10], [4, 10], [8, 14], [12, 14], [16, 10], [18, 10]]) };
try {
  await tool('pcb_open', { dsnPath, doPath });
  await tool('pcb_start_routing', { searchStepMm: .5, maxExpandedNodes: 100, maxNetMilliseconds: 100, refinementPasses: 0, allowVias: false });
  await wait(['completed']); await tool('pcb_start_routing', { stage: 2 });
  let status = await wait(['awaiting_help']);
  assert.equal(status.currentNet, 'B_Help'); assert.equal(status.routed, 1); assert.equal(status.pending, 1); assert.equal(status.requiresHelp, true);
  await new Promise(r => setTimeout(r, 350)); assert.equal((await tool('pcb_routing_status')).pending, 1);
  await assert.rejects(tool('pcb_start_routing', { stage: 2 })); await assert.rejects(tool('pcb_open', { dsnPath, doPath }));
  console.log('PASS exhausted attempts pause before next net and block conflicting routing/open');
  if (process.argv.includes('--leave-prompt')) { await tool('pcb_show'); process.exitCode = 0; }
  else {
    s = await tool('pcb_manual_begin'); assert.equal(s.draft.net, 'B_Help'); assert.equal(s.pins.length, 2);
    await assert.rejects(tool('pcb_manual_commit', guard()));
    await edit(path); assert.equal(s.validation.canCommit, true);
    const stale = guard(); await edit({ operation: 'set_corner', path: 'manual-b', node: 2, radiusMm: .5 }); assert.equal(s.validation.canCommit, true);
    await assert.rejects(tool('pcb_manual_edit', { ...stale, operations: [{ operation: 'clear' }] }));
    await edit({ operation: 'undo' }); assert.equal(s.draft.paths[0].nodes[2].radiusMm, 0);
    await edit({ operation: 'redo' }); assert.equal(s.draft.paths[0].nodes[2].radiusMm, .5);
    await edit({ operation: 'set_width', width: .3 }); assert.equal(s.validation.canCommit, true);
    const context = await tool('pcb_manual_context', { x: 8, y: 0, width: 4, height: 13, layer: 'Top' }); assert(context.items.some(x => x.role === 'keepout'));
    await tool('pcb_export_routing_report', { path: report });
    const png = await tool('pcb_get_preview', { width: 1200 }); await writeFile(resolve(dir, 'manual-draft.png'), Buffer.from(png.content[0].data, 'base64'));
    await tool('pcb_manual_finish'); assert.equal((await tool('pcb_get_board')).wireCount, 1);
    await tool('pcb_open', { dsnPath, doPath, routingReportPath: report });
    s = await tool('pcb_manual_begin'); assert.equal(s.draft.paths[0].nodes[2].radiusMm, .5); assert.equal(s.validation.canCommit, true);
    console.log('PASS manual arc/width/undo/redo, stale revision guard, context and draft report restore');
    await tool('pcb_manual_commit', { ...guard(), resume: false }); assert.equal((await tool('pcb_get_board')).wireCount, 2);
    s = await tool('pcb_manual_begin', { net: 'C_Later' });
    const snapped = await tool('pcb_manual_snap', { position: { x: 2.05, y: 2.05 }, layer: 'Top' }); assert.deepEqual(snapped.position, { x: 2, y: 2 });
    await edit({ operation: 'route_to', path: 'c', position: snapped.position }, { operation: 'route_to', path: 'c', position: { x: 5, y: 2 } });
    await tool('pcb_manual_finish');
    s = await tool('pcb_manual_begin', { net: 'B_Help' });
    await edit({ operation: 'move_net', dy: 2 }); assert.equal(s.validation.canCommit, false);
    await assert.rejects(tool('pcb_manual_commit', guard())); await tool('pcb_manual_finish');
    assert.equal((await tool('pcb_manual_status')).parkedDrafts.length, 2);
    assert.equal((await tool('pcb_get_board')).wireCount, 2);
    s = await tool('pcb_manual_begin', { net: 'B_Help' }); await edit(path);
    await tool('pcb_manual_commit', guard()); status = await wait(['awaiting_help']); assert.equal(status.currentNet, 'C_Later'); assert.equal(status.routed, 2);
    console.log('PASS committed-net edit rollback and sequential resume only after valid manual commit');
    s = await tool('pcb_manual_begin');
    assert.equal(s.draft.paths[0].id, 'c');
    await edit({ operation: 'set_path', path: 'c', layer: 'Top', nodes: nodes([[2, 2], [5, 2]]) });
    await tool('pcb_manual_autocomplete', { ...guard(), maxExpandedNodes: 100000, maxNetMilliseconds: 5000, searchStepMm: .25 });
    await wait(['manual']); s = await tool('pcb_manual_status');
    assert.equal(s.validation.canCommit, true, JSON.stringify({ error: s.searchError, validation: s.validation }));
    await tool('pcb_manual_commit', guard()); assert.equal((await tool('pcb_routing_status')).state, 'completed');
    console.log('PASS autocomplete from partial draft, manual commit and completed queue');
    // Leave a representative draft visible for native UI verification.
    s = await tool('pcb_manual_begin', { net: 'B_Help' }); await edit(path);
    await tool('pcb_show');
  }
} finally { await client.close(); }
