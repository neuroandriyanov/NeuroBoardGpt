import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { mkdir, writeFile } from 'node:fs/promises';
import { connect } from './mcp-client.mjs';

const root = resolve(import.meta.dirname, '..');
const client = await connect(root, { pipe: `RoutePcb.ZoomVerification-${process.pid}` });
try {
  const before = await client.tool('pcb_get_board');
  if (process.argv.includes('--inspect')) {
    console.log(JSON.stringify({ loaded: before.loaded, dsnPath: before.dsnPath, doPath: before.doPath, wireCount: before.wireCount, viaCount: before.viaCount, viewport: before.viewport, rendering: before.rendering, routing: before.routing }));
  } else {
    assert.ok(!before.routing?.committed && !['running', 'cancelling'].includes(before.routing?.state), 'Keep the current routing session intact');
    await mkdir(resolve(root, 'artifacts/qa'), { recursive: true });
    await client.tool('pcb_open', { dsnPath: resolve(root, 'tests/fixtures/demo-router.dsn') });
    const initial = await client.tool('pcb_get_board'); assert.equal(initial.rendering.settleMilliseconds, 160);
    await client.tool('pcb_set_view', { x: 57, y: 28, zoom: 18 });
    const image = await client.tool('pcb_get_preview', { width: 1200 });
    await writeFile(resolve(root, 'artifacts/qa/zoom-exact.png'), Buffer.from(image.content[0].data, 'base64'));
    const exact = await client.tool('pcb_get_board'); assert.equal(exact.rendering.fast, false); assert.equal(exact.viewport.zoom, 18);
    assert.ok(exact.rendering.detailedFrames > initial.rendering.detailedFrames);
    await client.tool('pcb_get_preview', { width: 1200 });
    assert.equal((await client.tool('pcb_get_board')).rendering.detailedFrames, exact.rendering.detailedFrames);
    await client.tool('pcb_set_layers', { visible: ['Bottom'] });
    const bottom = await client.tool('pcb_get_preview', { width: 1200 }); assert.notEqual(image.content[0].data, bottom.content[0].data);
    await client.tool('pcb_set_layers', { visible: ['Top', 'Gnd', 'Pwr', 'Bottom'] });
    await client.tool('pcb_select_component', { reference: 'IC1', focus: true });
    const selected = await client.tool('pcb_get_preview', { width: 1200 }); assert.notEqual(image.content[0].data, selected.content[0].data);
    await client.tool('pcb_set_display', { overview: true });
    const layers = await client.tool('pcb_get_preview', { width: 1400 });
    await writeFile(resolve(root, 'artifacts/qa/zoom-layers.png'), Buffer.from(layers.content[0].data, 'base64'));
    await client.tool('pcb_set_display', { overview: false }); await client.tool('pcb_select_component'); await client.tool('pcb_set_view', { fit: true });
    await client.tool('pcb_show');
    console.log('PASS MCP exact view, cache reuse, layer/selection invalidation and all-layer snapshots');
  }
} finally { await client.close(); }
