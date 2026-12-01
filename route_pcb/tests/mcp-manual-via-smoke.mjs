import { resolve } from 'node:path';
import assert from 'node:assert/strict';
import { connect } from './mcp-client.mjs';

const root = resolve(import.meta.dirname, '..');
const client = await connect(root, { folder: 'artifacts/manual-update', pipe: 'RoutePcb.ManualVerification' });
const tool = client.tool;
async function wait() {
  for (let i = 0; i < 300; i++) { const s = await tool('pcb_routing_status'); if (!['running', 'cancelling', 'manual_search'].includes(s.state)) return s; await new Promise(r => setTimeout(r, 100)); }
  throw Error('Search did not stop');
}
let s;
const guard = () => ({ sessionId: s.sessionId, expectedRevision: s.revision });
const edit = async (...operations) => s = await tool('pcb_manual_edit', { ...guard(), operations });
const path = (id, layer, points) => ({ operation: 'set_path', path: id, layer, nodes: points.map(([x, y]) => ({ position: { x, y } })) });
try {
  const state = await tool('pcb_routing_status'); if (state.requiresHelp) { await tool('pcb_manual_finish'); await wait(); }
  await tool('pcb_open', { dsnPath: resolve(root, 'tests/fixtures/via-wall.dsn') });
  await tool('pcb_start_routing', { searchStepMm: .5, maxExpandedNodes: 100, maxNetMilliseconds: 100, refinementPasses: 0 }); await wait();
  await tool('pcb_start_routing', { stage: 2 }); await wait();
  s = await tool('pcb_manual_begin', { net: 'N' });
  await edit({ operation: 'clear' }, path('a', 'Top', [[2, 6], [4, 6]]), path('b', 'Bottom', [[4, 6], [8, 6]]), path('c', 'Top', [[8, 6], [10, 6]]),
    { operation: 'insert_via', via: 'v1', position: { x: 4, y: 6 }, padstack: 'V' }, { operation: 'insert_via', via: 'v2', position: { x: 8, y: 6 }, padstack: 'V' });
  assert.equal(s.validation.canCommit, true);
  await edit({ operation: 'move_via', via: 'v1', position: { x: 4.1, y: 6 } });
  assert.deepEqual(s.draft.paths[0].nodes.at(-1).position, { x: 4.1, y: 6 }); assert.equal(s.validation.canCommit, true);
  await edit({ operation: 'delete_via', via: 'v1' }); assert.equal(s.validation.connected, false);
  await assert.rejects(tool('pcb_manual_commit', guard())); await edit({ operation: 'undo' });
  await edit({ operation: 'change_layer', path: 'b', layer: 'Top' }); assert.equal(s.validation.valid, false); await edit({ operation: 'undo' });
  await edit({ operation: 'move_via', via: 'v2', position: { x: 6, y: 6 } }); assert.equal(s.validation.valid, false); await edit({ operation: 'undo' });
  await tool('pcb_manual_commit', guard());
  const board = await tool('pcb_get_board'); assert.equal(board.routing.state, 'completed'); assert.equal(board.wireCount, 3); assert.equal(board.viaCount, 2);
  console.log('PASS manual layer transitions, via movement with attached ends, deletion/connectivity, illegal layer/via rejection, undo and atomic commit');
} finally { await client.close(); }
