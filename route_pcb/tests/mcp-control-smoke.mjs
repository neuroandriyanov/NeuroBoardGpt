import assert from 'node:assert/strict';
import { appendFile, copyFile, mkdir, mkdtemp, readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { connect } from './mcp-client.mjs';

const root = resolve(import.meta.dirname, '..');
const artifacts = resolve(root, 'artifacts/qa');
await mkdir(artifacts, { recursive: true });
const output = await mkdtemp(resolve(artifacts, 'mcp-control-'));
const dsnPath = resolve(output, 'board.dsn');
const doPath = resolve(output, 'rules.do');
const savedDoPath = resolve(output, 'rules-saved.do');
const routingReportPath = resolve(output, 'routing.json');
await copyFile(resolve(root, 'tests/fixtures/via-wall.dsn'), dsnPath);
const originalDo = [
  'unit mm', 'define (class Default N)', 'rule class Default (width 0.2)',
  'rule class Default (clearance 0.2)', 'circuit class Default (use_via V)',
  'grid via 0.1', 'route 20', '',
].join('\n');
await writeFile(doPath, originalDo);

const client = await connect(root, { folder: process.argv[2] ?? 'artifacts/app', pipe: 'RoutePcb.Control-' + process.pid });
const tool = client.tool;
const guard = state => ({ sessionId: state.sessionId, expectedRevision: state.revision });
const pathEdit = (path, layer, points) => ({
  operation: 'set_path', path, layer, nodes: points.map(([x, y]) => ({ position: { x, y } })),
});
async function waitRouting() {
  for (let attempt = 0; attempt < 300; attempt++) {
    const status = await tool('pcb_routing_status');
    if (!['running', 'cancelling', 'manual_search'].includes(status.state)) return status;
    await delay(40);
  }
  throw new Error('Routing did not settle');
}

try {
  const catalog = await client.listTools();
  const names = new Set(catalog.map(entry => entry.name));
  assert.equal(names.size, catalog.length);
  for (const name of [
    'pcb_close', 'pcb_attach_do', 'pcb_export_png', 'pcb_set_search', 'pcb_inspect_net',
    'pcb_set_window_state', 'pcb_set_panel', 'pcb_get_routing_options', 'pcb_set_routing_options',
    'pcb_rules_status', 'pcb_rules_edit', 'pcb_rules_save', 'pcb_rules_cancel',
    'pcb_edit_select', 'pcb_manual_set_controls', 'pcb_manual_switch_layer',
  ]) assert.ok(names.has(name), name);
  assert.equal((await tool('pcb_close')).alreadyClosed, true);
  assert.equal((await tool('pcb_get_board')).loaded, false);
  assert.equal((await tool('pcb_set_window_state', { state: 'maximized' })).ui.windowState, 'maximized');
  assert.equal((await tool('pcb_set_window_state', { state: 'minimized' })).ui.windowState, 'minimized');
  assert.equal((await tool('pcb_set_window_state', { state: 'hidden' })).ui.visible, false);
  assert.equal((await tool('pcb_set_window_state', { state: 'normal' })).ui.windowState, 'normal');

  assert.equal((await tool('pcb_open', { dsnPath })).doPath, null);
  assert.equal((await tool('pcb_attach_do', { doPath })).doPath, doPath);
  const found = await tool('pcb_inspect_net', { name: 'N' });
  assert.equal(found.doClass, 'Default');
  assert.equal(found.width, 0.2);
  assert.deepEqual(found.pads.map(pad => pad.pin), ['P1-1', 'P2-1']);
  const searched = await tool('pcb_set_search', { query: 'N', list: 'nets' });
  assert.deepEqual(searched.ui.search, { query: 'N', list: 'nets' });
  assert.deepEqual((await tool('pcb_set_search', { query: '', list: 'components' })).ui.search, { query: '', list: 'components' });
  const overview = await tool('pcb_set_display', { overview: true });
  const view = await tool('pcb_set_view', { layer: 'Bottom', x: 3, y: 4, zoom: 5 });
  assert.deepEqual(view.viewport, overview.viewport);
  assert.deepEqual(view.layerViewports.find(item => item.layer === 'Bottom'), { layer: 'Bottom', center: { x: 3, y: 4 }, zoom: 5 });
  const pngPath = resolve(output, 'overview.png');
  assert.equal((await tool('pcb_export_png', { path: pngPath, width: 640 })).path, pngPath);
  const png = await readFile(pngPath);
  assert.equal(png.subarray(0, 8).toString('hex'), '89504e470d0a1a0a');
  assert.equal(png.readUInt32BE(16), 640);
  assert.equal((await tool('pcb_set_panel', { panel: 'routing_report', visible: true })).ui.panels.routingReport, true);
  assert.equal((await tool('pcb_set_panel', { panel: 'routing_report', visible: false })).ui.panels.routingReport, false);
  console.log('PASS catalog, window lifecycle, board/DO, inspector, layer view and PNG');

  let rules = await tool('pcb_open_rules_editor');
  assert.equal(rules.active, true);
  assert.equal((await tool('pcb_rules_status')).sessionId, rules.sessionId);
  rules = await tool('pcb_rules_edit', { ...guard(rules), tab: 'routing' });
  assert.equal(rules.tab, 'routing');
  rules = await tool('pcb_rules_edit', { ...guard(rules), selectClass: 'Default' });
  assert.equal(rules.tab, 'classes');
  assert.equal(rules.selectedClass, 'Default');
  await assert.rejects(tool('pcb_rules_edit', { ...guard(rules), selectClass: 'missing', changes: { attemptsPerNet: 2 } }));
  await assert.rejects(tool('pcb_rules_edit', { ...guard(rules), changes: { attemptsPerNet: 2, wireGridMm: -1 } }));
  assert.deepEqual(await tool('pcb_rules_status'), { ...rules, opening: false });
  const staleRules = guard(rules);
  rules = await tool('pcb_rules_edit', { ...staleRules, changes: { classes: [{ name: 'Default', widthMm: 0.25 }], attemptsPerNet: 2 } });
  assert.equal(Number(rules.classes[0].widthMmText), 0.25);
  assert.equal(rules.dirty, true);
  assert.equal(await readFile(doPath, 'utf8'), originalDo);
  await assert.rejects(tool('pcb_rules_save', staleRules));
  assert.equal((await tool('pcb_rules_cancel', guard(rules))).active, false);
  assert.equal((await tool('pcb_inspect_net', { name: 'N' })).width, 0.2);

  rules = await tool('pcb_open_rules_editor');
  rules = await tool('pcb_rules_edit', { ...guard(rules), changes: { classes: [{ name: 'Default', widthMm: 0.25 }], steps: [{ index: 0, arguments: '21' }] } });
  assert.equal((await tool('pcb_rules_save', { ...guard(rules), savePath: savedDoPath })).doPath, savedDoPath);
  assert.equal((await tool('pcb_rules_status')).active, false);
  assert.equal((await tool('pcb_inspect_net', { name: 'N' })).width, 0.25);
  const savedDo = await readFile(savedDoPath, 'utf8');
  assert.match(savedDo, /route 21/);
  rules = await tool('pcb_open_rules_editor');
  await appendFile(savedDoPath, '# external change\n');
  await assert.rejects(tool('pcb_rules_save', guard(rules)));
  assert.equal((await tool('pcb_rules_status')).active, true);
  await tool('pcb_rules_cancel', guard(rules));
  await writeFile(savedDoPath, savedDo);

  const editor = await tool('pcb_edit_begin');
  const selection = await tool('pcb_edit_select', { ...guard(editor), id: 'P2', kind: 'component' });
  assert.deepEqual(selection.selection, { id: 'P2', kind: 'component' });
  assert.deepEqual((await tool('pcb_edit_status')).selection, selection.selection);
  await tool('pcb_edit_cancel', guard(editor));
  console.log('PASS rules draft validation, stale edit protection, cancel, Save As and board editor selection');

  const configured = await tool('pcb_set_routing_options', {
    searchStepMm: 0.5, maxExpandedNodes: 100000, maxNetMilliseconds: 3000, refinementPasses: 0,
  });
  assert.deepEqual(await tool('pcb_get_routing_options'), configured);
  assert.equal((await tool('pcb_routing_status')).state, 'idle');
  const job = await tool('pcb_start_routing', { stage: 1, useConfiguredOptions: true });
  assert.deepEqual(job.options, configured);
  assert.equal((await waitRouting()).state, 'completed');
  await tool('pcb_set_panel', { panel: 'routing_report', visible: true });
  await tool('pcb_preview_route', { net: 'N' });
  assert.equal((await tool('pcb_get_board')).ui.reportSelectedNet, 'N');
  await tool('pcb_preview_route');
  assert.equal((await tool('pcb_get_board')).ui.reportSelectedNet, null);
  await tool('pcb_start_routing', { stage: 2 });
  await waitRouting();

  let manual = await tool('pcb_manual_begin', { net: 'N' });
  const edit = async (...operations) => { manual = await tool('pcb_manual_edit', { ...guard(manual), operations }); };
  await edit({ operation: 'clear' }, pathEdit('first', 'Top', [[2, 6], [4.03, 6]]));
  manual = await tool('pcb_manual_set_controls', {
    ...guard(manual), mode: 'draw', layer: 'Bottom', padstack: 'V', snap: false, widthMm: 0.25, path: 'first', node: 1,
  });
  assert.deepEqual(manual.selection, { path: 'first', node: 1, via: null });
  assert.equal(manual.controls.layer, 'Bottom');
  assert.equal(manual.controls.snap, false);
  assert.equal((await tool('pcb_set_panel', { panel: 'manual', visible: false })).ui.panels.manualRouting, false);
  assert.equal((await tool('pcb_manual_status')).active, true);
  assert.equal((await tool('pcb_set_panel', { panel: 'manual', visible: true })).ui.panels.manualRouting, true);

  const staleManual = guard(manual);
  manual = await tool('pcb_manual_switch_layer', { ...staleManual, path: 'first', layer: 'Bottom' });
  const bottom = manual.selection.path;
  assert.deepEqual(manual.draft.vias[0].position, { x: 4, y: 6 });
  assert.deepEqual(manual.draft.paths.find(path => path.id === 'first').nodes.at(-1).position, { x: 4, y: 6 });
  await assert.rejects(tool('pcb_manual_switch_layer', { ...staleManual, path: 'first', layer: 'Bottom' }));
  await edit({ operation: 'undo' });
  assert.equal(manual.draft.vias.length, 0);
  await edit({ operation: 'redo' });
  await edit(pathEdit(bottom, 'Bottom', [[4, 6], [8, 6]]));
  manual = await tool('pcb_manual_switch_layer', { ...guard(manual), path: bottom, layer: 'Top', padstack: 'V' });
  await edit(pathEdit(manual.selection.path, 'Top', [[8, 6], [10, 6]]));
  assert.equal(manual.validation.canCommit, true);
  await tool('pcb_manual_commit', { ...guard(manual), resume: false });
  await tool('pcb_manual_begin', { net: 'N' });
  await tool('pcb_manual_finish');
  const restoredPaths = (await tool('pcb_get_routing_order', { stage: 2, includePaths: true })).items[0].paths;

  await assert.rejects(tool('pcb_close'));
  const originalDsn = await readFile(dsnPath, 'utf8');
  await appendFile(dsnPath, '\n');
  await assert.rejects(tool('pcb_close', { routingReportPath }));
  await writeFile(dsnPath, originalDsn);
  assert.equal((await tool('pcb_close', { routingReportPath })).closing, true);
  await delay(300);
  assert.equal((await tool('pcb_close')).alreadyClosed, true);
  const report = JSON.parse((await readFile(routingReportPath, 'utf8')).replace(/^\uFEFF/, ''));
  assert.equal(report.parkedDrafts.length, 1);
  const restored = await tool('pcb_open', { dsnPath, doPath: savedDoPath, routingReportPath });
  assert.equal(restored.wireCount, 3);
  assert.equal(restored.viaCount, 2);
  assert.deepEqual((await tool('pcb_get_routing_order', { stage: 2, includePaths: true })).items[0].paths, restoredPaths);
  assert.equal((await tool('pcb_close', { discardChanges: true })).closing, true);
  console.log('PASS routing configuration, atomic layer switch, undo/redo and checkpoint/reopen');
} finally {
  await client.close();
}
