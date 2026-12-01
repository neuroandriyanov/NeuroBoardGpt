import { resolve } from 'node:path';
import { readFile, writeFile } from 'node:fs/promises';
import assert from 'node:assert/strict';
import { connect } from './mcp-client.mjs';

const root = resolve(import.meta.dirname, '..');
const path = resolve(root, process.argv.find(a => a.endsWith('.json')) ?? 'artifacts/qa/routing-before-zoom-update.json');
const saved = JSON.parse((await readFile(path, 'utf8')).replace(/^\uFEFF/, ''));
const actual = process.argv.includes('--actual');
// Shape metadata added in 0.6 is absent in older backups; compare every geometric field unchanged.
const compatible = value => JSON.parse(JSON.stringify(value, (key, v) => v === null && ['id', 'padstack', 'viaPosition', 'fixedType'].includes(key) ? undefined : v));
const client = await connect(root, actual ? {} : process.argv.includes('--manual-staged') ? { folder: 'artifacts/manual-update', pipe: 'RoutePcb.ManualVerification' } : { folder: 'artifacts/zoom-update', pipe: 'RoutePcb.ZoomVerification' });
try {
  const board = await client.tool('pcb_open', { dsnPath: saved.dsnPath, doPath: saved.doPath, routingReportPath: path });
  assert.equal(board.wireCount, saved.viewState.wireCount); assert.equal(board.viaCount, saved.viewState.viaCount);
  assert.equal(board.routing.routed, saved.status.routed); assert.equal(board.routing.state, saved.status.state);
  assert.deepEqual(board.routing.options, saved.status.options);
  const rows = (await client.tool('pcb_get_routing_order', { stage: 2, includePaths: true, limit: 500 })).items;
  for (const n of saved.nets) {
    const row = rows.find(r => r.net === n.net);
    assert.equal(row.order, n.order); assert.equal(row.committed, n.committed); assert.deepEqual(row.paths, n.paths); assert.deepEqual(compatible(row.viaGeometry), compatible(n.vias));
  }
  console.log(`PASS restored ${board.routing.routed} nets, ${board.wireCount} wires and ${board.viaCount} vias with unchanged geometry and routing order`);
  if (!actual) {
    const bad = resolve(root, 'artifacts/qa/invalid-routing-restore.json');
    await writeFile(bad, JSON.stringify({ ...saved, dsnHash: 'invalid' }));
    await assert.rejects(client.tool('pcb_open', { dsnPath: saved.dsnPath, doPath: saved.doPath, routingReportPath: bad }));
    assert.equal((await client.tool('pcb_get_board')).wireCount, saved.viewState.wireCount);
    await client.tool('pcb_start_routing', { stage: 2 }); await client.tool('pcb_cancel_routing');
    for (let i = 0; i < 100; i++) {
      const status = await client.tool('pcb_routing_status');
      if (!['running', 'cancelling'].includes(status.state)) { assert.equal(status.state, 'cancelled'); break; }
      await new Promise(r => setTimeout(r, 100));
    }
    assert.equal((await client.tool('pcb_get_board')).wireCount, saved.viewState.wireCount);
    console.log('PASS rejected mismatched source, resumed and cancelled without duplicating copper');
    await client.tool('pcb_open', { dsnPath: saved.dsnPath, doPath: saved.doPath });
  } else {
    await client.tool('pcb_set_layers', { visible: saved.viewState.visibleLayers });
    await client.tool('pcb_set_display', saved.viewState.display);
    if (saved.viewState.selectedComponent) await client.tool('pcb_select_component', { reference: saved.viewState.selectedComponent, focus: false });
    else if (saved.viewState.selectedNet) await client.tool('pcb_select_net', { name: saved.viewState.selectedNet });
    await client.tool('pcb_set_view', { ...saved.viewState.viewport.center, zoom: saved.viewState.viewport.zoom });
    const png = await client.tool('pcb_get_preview', { width: 1200 });
    await writeFile(resolve(root, path.includes('manual-update') ? 'artifacts/qa/restored-after-manual-update.png' : 'artifacts/qa/restored-after-zoom-update.png'), Buffer.from(png.content[0].data, 'base64'));
    await client.tool('pcb_show');
    console.log('PASS restored original viewport, layers and selection');
  }
} finally { await client.close(); }
