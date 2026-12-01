import assert from 'node:assert/strict';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { connect } from './mcp-client.mjs';

const root = resolve(import.meta.dirname, '..');
const folder = process.argv[2] ?? 'artifacts/scoped-routing';
const output = resolve(root, 'artifacts/qa/scoped-keepout');
await mkdir(output, { recursive: true });
const path = resolve(output, 'scoped.dsn');
await writeFile(path, `(pcb scoped (unit mm) (resolution mm 1000000)
  (structure (layer Top (type signal)) (boundary (rect pcb 0 0 12 12))
    (rule (width .2) (clearance .2)) (property (pcb_gpt_copper_edge .5))
    (keepout (rect signal 5 0 7 12) (property (pcb_gpt_id barrier)
      (pcb_gpt_nets B) (pcb_gpt_kinds pad track via zone) (pcb_gpt_clearance 0))))
  (library (image P (pin S 1 0 0)) (padstack S (shape (circle Top .5))))
  (placement (component P (place A1 2 4 front 0) (place A2 10 4 front 0)
    (place B1 2 8 front 0) (place B2 10 8 front 0)))
  (network (net A (pins A1-1 A2-1)) (net B (pins B1-1 B2-1))))`);
const client = await connect(root, { folder, pipe: `RoutePcb.Scoped-${process.pid}` });
const tool = client.tool;
try {
  const board = await tool('pcb_open', { dsnPath: path });
  assert.equal(board.nets, 2);
  await tool('pcb_update_rules', { savePath: resolve(output, 'scoped.do'), viaGridMm: .159 });
  const rules = await tool('pcb_get_rules');
  assert.equal(rules.copperEdgeClearance, .5);
  assert.deepEqual(rules.scopedKeepouts[0].keepoutNets, ['B']);
  await tool('pcb_select_net', { name: 'A' });
  assert.equal((await tool('pcb_get_board')).selectedNet, 'A');
  await tool('pcb_start_routing', { stage: 1, searchStepMm: .5, allowVias: false,
    maxExpandedNodes: 10000, maxNetMilliseconds: 1000, refinementPasses: 0 });
  const deadline = Date.now() + 30000;
  let status;
  do {
    await new Promise(resolve => setTimeout(resolve, 100));
    status = await tool('pcb_routing_status');
    assert.ok(Date.now() < deadline, 'routing timeout');
  } while (status.state === 'running');
  assert.equal(status.state, 'completed');
  const order = await tool('pcb_get_routing_order');
  assert.equal(order.items.find(x => x.net === 'A').status, 'routed');
  assert.notEqual(order.items.find(x => x.net === 'B').status, 'routed');
  await tool('pcb_start_routing', { stage: 2 });
  do {
    await new Promise(resolve => setTimeout(resolve, 100));
    status = await tool('pcb_routing_status');
    assert.ok(Date.now() < deadline, 'stage 2 timeout');
  } while (status.state === 'running');
  if (status.requiresHelp) await tool('pcb_manual_finish');
  const beforeGrid = await tool('pcb_get_board');
  assert.ok(beforeGrid.wireCount > 0);
  assert.equal(beforeGrid.routing.routed, 1);
  await tool('pcb_update_rules', { viaGridMm: .001 });
  const afterGrid = await tool('pcb_get_board');
  assert.equal(afterGrid.wireCount, beforeGrid.wireCount, 'grid update must preserve applied copper');
  assert.equal(afterGrid.routing.routed, 1, 'grid update must preserve the resumable queue');
  const context = await tool('pcb_manual_context', { limit: 100 });
  const ko = context.items.find(x => x.id === 'barrier');
  assert.deepEqual(ko.keepoutNets, ['B']);
  await tool('pcb_export_png', { path: resolve(output, 'board.png'), width: 1000 });
  console.log('PASS published MCP: scoped keepout, edge gap, shared selection, routing, grid update preserves copper and queue, context, PNG');
  const fanout = resolve(output, 'fanout.dsn');
  await writeFile(fanout, `(pcb fanout (unit mm) (resolution mm 1000000)
    (structure (layer Top (type signal)) (layer Bottom (type signal))
      (boundary (rect pcb 0 0 12 12)) (rule (width .2) (clearance .2)) (via V)
      (via_keepout (rect signal 0 0 2.9 12)) (via_keepout (rect signal 3.84 0 12 12)))
    (library (image PT (pin ST 1 0 0)) (image PB (pin SB 1 0 0))
      (padstack ST (shape (circle Top .3))) (padstack SB (shape (circle Bottom .3)))
      (padstack V (shape (circle Top .5)) (shape (circle Bottom .5))))
    (placement (component PT (place A 3.37 3 front 0)) (component PB (place B 9 9 front 0) (place C 9 4 front 0)))
    (network (net N (pins A-1 B-1 C-1))))`);
  await tool('pcb_open', { dsnPath: fanout });
  await tool('pcb_update_rules', { savePath: resolve(output, 'fanout.do'), viaGridMm: .01, wireGridMm: .5 });
  for (const stage of [1, 2]) {
    await tool('pcb_start_routing', { stage, searchStepMm: .5, maxExpandedNodes: 100000,
      maxNetMilliseconds: 10000, minStraightMm: .05, refinementPasses: 0, allowVias: true });
    const end = Date.now() + 30000;
    do {
      await new Promise(resolve => setTimeout(resolve, 100));
      status = await tool('pcb_routing_status');
      assert.ok(Date.now() < end, 'fanout routing timeout');
    } while (status.state === 'running');
    assert.equal(status.routed, 1, JSON.stringify(status));
  }
  const result = await tool('pcb_get_routing_order', { includePaths: true });
  assert.ok(result.items[0].viaGeometry.every(v => v.position.x > 3.34 && v.position.x < 3.40));
  await tool('pcb_manual_begin', { net: 'N' });
  const checked = await tool('pcb_manual_check');
  assert.equal(checked.validation.canCommit, true, JSON.stringify(checked));
  const compact = await tool('pcb_manual_status', { compact: true });
  assert.equal(compact.sessionId, checked.sessionId);
  assert.equal(compact.revision, checked.revision);
  assert.equal(compact.net, 'N');
  assert.equal(compact.validation.canCommit, checked.validation.canCommit);
  assert.deepEqual(compact.validation.pinGroups, checked.validation.pinGroups);
  assert.equal(compact.draft, null);
  assert.equal(compact.parkedDrafts, null);
  assert.deepEqual(compact.pins, []);
  assert.ok(JSON.stringify(compact).length < JSON.stringify(checked).length);
  const partial = await tool('pcb_manual_edit', { sessionId: checked.sessionId, expectedRevision: checked.revision,
    operations: checked.draft.paths.filter(p => p.layer === 'Bottom').map(p => ({ operation: 'delete_path', path: p.id })) });
  const selected = await tool('pcb_manual_set_controls', { sessionId: partial.sessionId, expectedRevision: partial.revision, layer: 'Bottom' });
  assert.equal(selected.controls.layer, 'Bottom');
  await tool('pcb_manual_autocomplete', { sessionId: selected.sessionId, expectedRevision: selected.revision, searchLayers: ['Bottom'], maxConnections: 1 });
  let manual;
  const layerDeadline = Date.now() + 30000;
  do {
    await new Promise(resolve => setTimeout(resolve, 100));
    manual = await tool('pcb_manual_status');
    assert.ok(Date.now() < layerDeadline, 'selected-layer autocomplete timeout');
  } while (manual.routing.state === 'manual_search');
  assert.equal(manual.validation.valid, true);
  assert.equal(manual.validation.connected, false);
  assert.equal(manual.validation.pinGroups.length, 2);
  await tool('pcb_manual_autocomplete', { sessionId: manual.sessionId, expectedRevision: manual.revision, searchLayers: ['Bottom'], maxConnections: 1 });
  do {
    await new Promise(resolve => setTimeout(resolve, 100));
    manual = await tool('pcb_manual_status');
    assert.ok(Date.now() < layerDeadline, 'incremental autocomplete timeout');
  } while (manual.routing.state === 'manual_search');
  assert.equal(manual.validation.canCommit, true, JSON.stringify(manual.validation));
  const oldIds = new Set(partial.draft.paths.map(p => p.id));
  assert.ok(manual.draft.paths.filter(p => !oldIds.has(p.id)).every(p => p.layer === 'Bottom'));
  await tool('pcb_manual_finish');
  console.log('PASS published MCP: off-grid fanout, complete stage 2, manual validation, shared layer selection and incremental restricted autocomplete');
  const blocked = resolve(output, 'blocked-partial.dsn');
  await writeFile(blocked, `(pcb blocked (unit mm) (resolution mm 1000000)
    (structure (layer Top (type signal)) (boundary (rect pcb 0 0 20 20))
      (rule (width .2) (clearance .2)) (keepout (circle Top 2 10 15)))
    (library (image P (pin S 1 0 0)) (padstack S (shape (circle Top .4))))
    (placement (component P (place A 10 15 front 0) (place B 2 10 front 0) (place C 18 10 front 0) (place NC 8 3 front 0)))
    (network (net N (pins A-1 B-1 C-1))))`);
  await tool('pcb_open', { dsnPath: blocked });
  for (const stage of [1, 2]) {
    await tool('pcb_start_routing', { stage, searchStepMm: .5, maxNetMilliseconds: 1000, allowVias: false });
    const end = Date.now() + 10000;
    do {
      await new Promise(resolve => setTimeout(resolve, 100));
      status = await tool('pcb_routing_status');
      assert.ok(Date.now() < end, 'blocked fixture timeout');
    } while (status.state === 'running');
  }
  manual = await tool('pcb_manual_begin', { net: 'N' });
  await tool('pcb_manual_autocomplete', { sessionId: manual.sessionId, expectedRevision: manual.revision, maxConnections: 1 });
  const partialDeadline = Date.now() + 10000;
  do {
    await new Promise(resolve => setTimeout(resolve, 100));
    manual = await tool('pcb_manual_status');
    assert.ok(Date.now() < partialDeadline, 'blocked incremental fixture timeout');
  } while (manual.routing.state === 'manual_search');
  assert.equal(manual.validation.valid, true);
  assert.equal(manual.validation.canCommit, false);
  assert.equal(manual.validation.pinGroups.length, 2);
  assert.ok(manual.validation.pinGroups.some(g => g.length === 1 && g[0] === 'A-1'));
  assert.equal(manual.searchError, null);
  await assert.rejects(tool('pcb_manual_commit', { sessionId: manual.sessionId, expectedRevision: manual.revision, resume: false }));
  const progress = await tool('pcb_manual_apply_progress', { sessionId: manual.sessionId, expectedRevision: manual.revision });
  assert.equal(progress.complete, false);
  assert.equal(progress.routing.routed, 0);
  assert.equal(progress.routing.pending, 1);
  const savedBoard = await tool('pcb_get_board');
  assert.ok(savedBoard.wireCount > 0);
  const progressReport = resolve(output, 'partial-progress.json');
  await tool('pcb_export_routing_report', { path: progressReport });
  await tool('pcb_open', { dsnPath: blocked, routingReportPath: progressReport });
  assert.equal((await tool('pcb_get_board')).wireCount, savedBoard.wireCount, 'checkpoint must not duplicate or lose partial copper');
  manual = await tool('pcb_manual_begin', { net: 'N' });
  assert.equal(manual.draft.paths.length, 0);
  assert.equal(manual.validation.pinGroups.length, 2);
  assert.equal(manual.validation.valid, true);
  await tool('pcb_manual_finish');
  console.log('PASS published MCP: accessible groups, checked partial copper, pending status and checkpoint continuation without duplication');
  assert.deepEqual((await tool('pcb_manual_status')).pins, [], 'inactive status must not return unassigned pins');
  const islands = resolve(output, 'separate-islands.dsn');
  await writeFile(islands, `(pcb islands (unit mm) (resolution mm 1000000)
    (structure (layer Top (type signal)) (boundary (rect pcb 0 0 20 20))
      (rule (width .2) (clearance .2)) (keepout (rect Top 8 0 12 20)))
    (library (image P (pin S 1 0 0)) (padstack S (shape (circle Top .4))))
    (placement (component P (place A 2 15 front 0) (place B 14 10 front 0) (place C 18 10 front 0)))
    (network (net N (pins A-1 B-1 C-1))))`);
  await tool('pcb_open', { dsnPath: islands });
  for (const stage of [1, 2]) {
    await tool('pcb_start_routing', { stage, searchStepMm: .5, maxNetMilliseconds: 1000, allowVias: false });
    const end = Date.now() + 10000;
    do {
      await new Promise(resolve => setTimeout(resolve, 100));
      status = await tool('pcb_routing_status');
      assert.ok(Date.now() < end, 'island fixture timeout');
    } while (status.state === 'running');
  }
  manual = await tool('pcb_manual_begin', { net: 'N' });
  assert.ok(manual.padExits.some(p => p.pin === 'A-1'));
  await tool('pcb_manual_autocomplete', { sessionId: manual.sessionId, expectedRevision: manual.revision, maxConnections: 1 });
  const islandDeadline = Date.now() + 10000;
  do {
    await new Promise(resolve => setTimeout(resolve, 100));
    manual = await tool('pcb_manual_status');
    assert.ok(Date.now() < islandDeadline, 'island incremental fixture timeout');
  } while (manual.routing.state === 'manual_search');
  assert.equal(manual.validation.valid, true);
  assert.equal(manual.validation.canCommit, false);
  assert.ok(manual.validation.pinGroups.some(g => g.includes('B-1') && g.includes('C-1')));
  manual = await tool('pcb_manual_edit', { sessionId: manual.sessionId, expectedRevision: manual.revision, operations: [{ operation: 'clear' }] });
  await assert.rejects(tool('pcb_manual_autocomplete', { sessionId: manual.sessionId, expectedRevision: manual.revision, startPin: 'Unknown-1' }));
  await tool('pcb_manual_autocomplete', { sessionId: manual.sessionId, expectedRevision: manual.revision, startPin: 'A-1', maxNetMilliseconds: 1000 });
  let focusDeadline = Date.now() + 10000;
  do {
    await new Promise(resolve => setTimeout(resolve, 100));
    manual = await tool('pcb_manual_status');
    assert.ok(Date.now() < focusDeadline, 'focused isolated-group timeout');
  } while (manual.routing.state === 'manual_search');
  assert.equal(manual.controls.startPin, 'A-1', 'MCP selection must be visible in the native controls');
  assert.equal(manual.validation.pinGroups.length, 3, 'focused search must not join unrelated groups');
  assert.equal(manual.draft.paths.length, 0);
  assert.ok(manual.searchError);
  await tool('pcb_manual_autocomplete', { sessionId: manual.sessionId, expectedRevision: manual.revision, startPin: 'B-1', maxNetMilliseconds: 1000 });
  focusDeadline = Date.now() + 10000;
  do {
    await new Promise(resolve => setTimeout(resolve, 100));
    manual = await tool('pcb_manual_status');
    assert.ok(Date.now() < focusDeadline, 'focused accessible-group timeout');
  } while (manual.routing.state === 'manual_search');
  assert.equal(manual.controls.startPin, 'B-1');
  assert.equal(manual.validation.valid, true);
  assert.equal(manual.validation.pinGroups.length, 2);
  assert.ok(manual.validation.pinGroups.some(g => g.includes('B-1') && g.includes('C-1')));
  await tool('pcb_manual_finish');
  console.log('PASS published MCP: incremental and pin-focused search, shared native pin selection, inactive status omits unassigned pads');
  const transverse = resolve(output, 'transverse-lands.dsn');
  await writeFile(transverse, `(pcb transverse (unit mm) (resolution mm 1000000)
    (structure (layer Top (type signal)) (boundary (rect pcb 0 0 20 20)) (rule (width .2) (clearance .2)))
    (library (image U (pin L 1 0 0)) (image R (pin S 1 0 0) (pin S 2 3 0))
      (padstack L (shape (rect Top -1 -.3 1 .3))) (padstack S (shape (rect Top -.3 -.8 .3 .8))))
    (placement (component U (place A 2 10 front 0)) (component R (place R1 5 10 front 0)))
    (network (net N (pins A-1 R1-1)) (net M (pins R1-2))))`);
  await tool('pcb_open', { dsnPath: transverse });
  for (const stage of [1, 2]) {
    await tool('pcb_start_routing', { stage, searchStepMm: .5, maxNetMilliseconds: 1000, allowVias: false });
    const end = Date.now() + 10000;
    do {
      await new Promise(resolve => setTimeout(resolve, 100));
      status = await tool('pcb_routing_status');
      assert.ok(Date.now() < end, 'transverse-land fixture timeout');
    } while (status.state === 'running');
  }
  manual = await tool('pcb_manual_begin', { net: 'N' });
  const exits = manual.padExits.filter(p => p.pin === 'R1-1');
  assert.ok(exits.some(p => Math.abs(p.center.x - p.end.x) < 1e-7));
  assert.ok(exits.some(p => Math.abs(p.center.y - p.end.y) < 1e-7));
  manual = await tool('pcb_manual_edit', { sessionId: manual.sessionId, expectedRevision: manual.revision,
    operations: [{ operation: 'clear' }, { operation: 'set_path', path: 'direct', layer: 'Top',
      nodes: [{ position: { x: 2, y: 10 } }, { position: { x: 5, y: 10 } }] }] });
  assert.equal(manual.validation.canCommit, true, JSON.stringify(manual.validation));
  await tool('pcb_manual_commit', { sessionId: manual.sessionId, expectedRevision: manual.revision, resume: false });
  console.log('PASS published MCP: transverse two-terminal lands expose and validate both lead and long-axis exits');
  for (const [stem, x, y] of [['bent-fanout', 3.6, 3.8], ['sideways-fanout', 2.9, 4.1]]) {
  const bent = resolve(output, stem + '.dsn');
  await writeFile(bent, `(pcb bent (unit mm) (resolution mm 1000000)
    (structure (layer Top (type signal)) (layer Bottom (type signal))
      (boundary (rect pcb 0 0 12 12)) (rule (width .2) (clearance .2)) (via V)
      (via_keepout (rect signal 0 0 ${x - .26} 12) (property (pcb_gpt_clearance 0)))
      (via_keepout (rect signal ${x + .26} 0 12 12) (property (pcb_gpt_clearance 0)))
      (via_keepout (rect signal 0 0 12 ${y - .26}) (property (pcb_gpt_clearance 0)))
      (via_keepout (rect signal 0 ${y + .26} 12 12) (property (pcb_gpt_clearance 0))))
    (library (image PT (pin ST 1 0 0)) (image PB (pin SB 1 0 0))
      (padstack ST (shape (rect Top -.5 -.15 .5 .15))) (padstack SB (shape (circle Bottom .3)))
      (padstack V (shape (circle Top .5)) (shape (circle Bottom .5))))
    (placement (component PT (place A 2 3 front 0)) (component PB (place B 9 9 front 0)))
    (network (net N (pins A-1 B-1))))`);
  await tool('pcb_open', { dsnPath: bent });
  await tool('pcb_update_rules', { savePath: resolve(output, stem + '.do'), viaGridMm: .01, wireGridMm: .5 });
  for (const stage of [1, 2]) {
    await tool('pcb_start_routing', { stage, searchStepMm: .5, maxExpandedNodes: 100000,
      maxNetMilliseconds: 10000, minStraightMm: .05, refinementPasses: 0, allowVias: true });
    const end = Date.now() + 20000;
    do {
      await new Promise(resolve => setTimeout(resolve, 100));
      status = await tool('pcb_routing_status');
      assert.ok(Date.now() < end, 'bent fanout timeout');
    } while (status.state === 'running');
    assert.equal(status.routed, 1, JSON.stringify(status));
  }
  manual = await tool('pcb_manual_begin', { net: 'N' });
  assert.equal(manual.validation.canCommit, true, JSON.stringify(manual.validation));
  assert.ok(manual.draft.vias.some(v => Math.abs(v.position.x - x) < .011 && Math.abs(v.position.y - y) < .011));
  await tool('pcb_manual_finish');
  console.log('PASS published MCP: ' + stem + ' reaches a legal off-grid pocket and passes manual validation');
  }
  const rebase = resolve(output, 'partial-rebase.dsn');
  await writeFile(rebase, `(pcb rebase (unit mm) (resolution mm 1000000)
    (structure (layer Top (type signal)) (boundary (rect pcb 0 0 20 20)) (rule (width .2) (clearance .2)))
    (library (image P (pin S 1 0 0)) (padstack S (shape (circle Top .4))))
    (placement (component P (place A 2 10 front 0) (place B 10 10 front 0) (place C 18 10 front 0) (place NC 8 3 front 0)))
    (network (net N (pins A-1 B-1 C-1))))`);
  await tool('pcb_open', { dsnPath: rebase });
  for (const stage of [1, 2]) {
    await tool('pcb_start_routing', { stage, searchStepMm: .5, maxNetMilliseconds: 3000, allowVias: false });
    const end = Date.now() + 10000;
    do {
      await new Promise(resolve => setTimeout(resolve, 100));
      status = await tool('pcb_routing_status');
      assert.ok(Date.now() < end, 'rebase fixture timeout');
    } while (status.state === 'running');
  }
  manual = await tool('pcb_manual_begin', { net: 'N' });
  manual = await tool('pcb_manual_edit', { sessionId: manual.sessionId, expectedRevision: manual.revision,
    operations: [{ operation: 'clear' }, { operation: 'set_path', path: 'partial', layer: 'Top',
      nodes: [{ position: { x: 2, y: 10 } }, { position: { x: 10, y: 10 } }] }] });
  assert.equal(manual.validation.valid, true);
  assert.equal(manual.validation.connected, false);
  await tool('pcb_manual_apply_progress', { sessionId: manual.sessionId, expectedRevision: manual.revision });
  manual = await tool('pcb_manual_begin', { net: 'N' });
  await tool('pcb_manual_autocomplete', { sessionId: manual.sessionId, expectedRevision: manual.revision });
  const rebaseDeadline = Date.now() + 10000;
  do {
    await new Promise(resolve => setTimeout(resolve, 100));
    manual = await tool('pcb_manual_status');
    assert.ok(Date.now() < rebaseDeadline, 'rebase autocomplete timeout');
  } while (manual.routing.state === 'manual_search');
  assert.equal(manual.validation.canCommit, true);
  await tool('pcb_manual_commit', { sessionId: manual.sessionId, expectedRevision: manual.revision, resume: false });
  const wiresBeforeEdit = (await tool('pcb_get_board')).wireCount;
  let edit = await tool('pcb_edit_begin');
  edit = await tool('pcb_edit_apply', { sessionId: edit.sessionId, expectedRevision: edit.revision,
    operations: [{ operation: 'move_component', reference: 'NC', position: { x: 9, y: 3 } }] });
  assert.equal(edit.validation.canCommit, true);
  await tool('pcb_edit_commit', { sessionId: edit.sessionId, expectedRevision: edit.revision });
  const rebaseReport = resolve(output, 'partial-rebase.json');
  await tool('pcb_export_routing_report', { path: rebaseReport });
  await tool('pcb_open', { dsnPath: rebase, routingReportPath: rebaseReport });
  assert.equal((await tool('pcb_get_board')).wireCount, wiresBeforeEdit);
  manual = await tool('pcb_manual_begin', { net: 'N' });
  assert.equal(manual.validation.canCommit, true, JSON.stringify(manual.validation));
  await tool('pcb_manual_finish');
  const damaged = JSON.parse((await readFile(rebaseReport, 'utf8')).replace(/^\uFEFF/, ''));
  damaged.workspaceBase.copper = [];
  const damagedReport = resolve(output, 'partial-rebase-damaged.json');
  await writeFile(damagedReport, JSON.stringify(damaged));
  await tool('pcb_open', { dsnPath: rebase, routingReportPath: damagedReport });
  const audited = await tool('pcb_get_board');
  assert.equal(audited.routing.routed, 0);
  assert.equal(audited.routing.pending, 1);
  assert.ok(audited.wireCount > 0, 'audit must preserve surviving copper');
  manual = await tool('pcb_manual_begin', { net: 'N' });
  assert.equal(manual.validation.connected, false);
  assert.equal(manual.draft.paths.length, 0, 'surviving copper belongs to the baseline exactly once');
  await tool('pcb_manual_finish');
  console.log('PASS published MCP: partial completion survives unrelated board edit and checkpoint; damaged routed flags become pending without losing copper');
} finally {
  await tool('pcb_close', { discardChanges: true });
  await client.close();
}
