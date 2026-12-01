import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { resolve } from 'node:path';
import { mkdir, writeFile, readFile } from 'node:fs/promises';
import assert from 'node:assert/strict';

const root = resolve(import.meta.dirname, '..');
const demoDsn = resolve(root, 'tests/fixtures/demo-router.dsn');
const demoDo = resolve(root, 'tests/fixtures/demo-router.do');
const child = spawn(resolve(root, process.argv[2] ?? 'artifacts/app', 'RoutePcb.Mcp.exe'), ['--pipe', `RoutePcb.Smoke-${process.pid}`], { windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] });
const exited = new Promise((resolve, reject) => {
  child.once('error', reject);
  child.once('close', code => code === 0 ? resolve() : reject(Error('MCP exit code: ' + code)));
});
child.stderr.on('data', b => process.stderr.write(b));
let seq = 0;
const pending = new Map();
createInterface({ input: child.stdout }).on('line', line => {
  const message = JSON.parse(line);
  const task = pending.get(message.id);
  if (!task) throw Error('Unexpected response: ' + line);
  clearTimeout(task.timer); pending.delete(message.id);
  if (message.error) task.reject(Error(JSON.stringify(message.error))); else task.resolve(message.result);
});
function request(method, params = {}) {
  return new Promise((resolve, reject) => {
    const id = ++seq;
    const timer = setTimeout(() => { pending.delete(id); reject(Error('Timeout: ' + method)); }, 65000);
    pending.set(id, { resolve, reject, timer });
    child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n');
  });
}
async function tool(name, args = {}) {
  const result = await request('tools/call', { name, arguments: args });
  assert.equal(result.isError, false, JSON.stringify(result));
  console.log('PASS ' + name);
  return result.structuredContent ?? result;
}
try {
  const init = await request('initialize', { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'smoke-test', version: '1' } });
  assert.equal(init.protocolVersion, '2025-11-25');
  child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) + '\n');
  const list = await request('tools/list');
  const names = new Set(list.tools.map(tool => tool.name));
  assert.equal(names.size, list.tools.length);
  assert.ok(names.has('pcb_export_png') && names.has('pcb_close') && names.has('pcb_rules_edit'));
  console.log(`PASS MCP initialization and ${list.tools.length} tools`);
  await mkdir(resolve(root, 'artifacts/qa'), { recursive: true });
  const stage2Rules = resolve(root, 'artifacts/qa/stage2-rules.do');
  await writeFile(stage2Rules, 'unit mm\n# route_pcb attempts 2\n# route_pcb on_failure stop\n# route_pcb manual_help off\n');
  await tool('pcb_open', { dsnPath: resolve(root, 'tests/fixtures/via-wall.dsn'), doPath: stage2Rules });
  assert.equal((await request('tools/call', { name: 'pcb_start_routing', arguments: { stage: 2 } })).isError, true);
  await tool('pcb_start_routing', { searchStepMm: .5, maxExpandedNodes: 100000, refinementPasses: 0, padExitMm: .3, minStraightMm: .25, allowVias: true });
  assert.equal((await waitRouting()).state, 'completed');
  const viaOrder = await tool('pcb_get_routing_order', { includePaths: true });
  assert.equal(viaOrder.items[0].status, 'routed'); assert.equal(viaOrder.items[0].vias, 2);
  assert.equal(viaOrder.items[0].viaGeometry.length, 2); assert.equal(viaOrder.items[0].attempts[0].withVias, false); assert.equal(viaOrder.items[0].attempts.at(-1).withVias, true);
  await tool('pcb_preview_route', { net: 'N' });
  const viaPng = await tool('pcb_get_preview', { width: 1200 });
  await writeFile(resolve(root, 'artifacts/qa/via-preview.png'), Buffer.from(viaPng.content[0].data, 'base64'));
  await tool('pcb_start_routing', { stage: 2, allowVias: false, maxExpandedNodes: 10000, maxNetMilliseconds: 1000 });
  const stopped = await waitRouting(); assert.equal(stopped.stage, 2); assert.equal(stopped.state, 'stopped'); assert.equal(stopped.committed, false);
  const failedNet = (await tool('pcb_get_routing_order', { includePaths: true })).items[0];
  assert.equal(failedNet.routingAttempts, 2); assert.equal(failedNet.paths.length, 0); assert.equal(failedNet.committed, false);
  assert.deepEqual([...new Set(failedNet.attempts.map(a => a.cycle))], [1, 2]);
  await tool('pcb_update_rules', { attemptsPerNet: 1, onFailure: 'continue' });
  assert.equal((await tool('pcb_routing_status')).orderFinal, true);
  assert.deepEqual((await tool('pcb_get_rules')).commands.routing, { attemptsPerNet: 1, onFailure: 'continue', manualHelp: false });
  await tool('pcb_start_routing', { stage: 2, allowVias: true, maxExpandedNodes: 100000, maxNetMilliseconds: 10000 });
  const placedVia = await waitRouting(); assert.equal(placedVia.state, 'completed'); assert.equal(placedVia.committed, true);
  assert.equal((await tool('pcb_get_board')).viaCount, 2);
  const placedGeometry = (await tool('pcb_get_routing_order', { includePaths: true })).items[0];
  assert.equal(placedGeometry.committed, true); assert.equal(placedGeometry.routingAttempts, 3); assert.equal(placedGeometry.viaGeometry.length, 2);
  assert.equal((await tool('pcb_get_routing_order', { stage: 1 })).items[0].committed, false);
  await tool('pcb_preview_route'); assert.equal((await tool('pcb_get_board')).viaCount, 2);
  await tool('pcb_open', { dsnPath: resolve(root, 'tests/fixtures/sequential-crossing.dsn') });
  await tool('pcb_start_routing', { searchStepMm: .25, allowVias: false }); assert.equal((await waitRouting()).state, 'completed');
  await tool('pcb_start_routing', { stage: 2 }); assert.equal((await waitRouting()).state, 'completed');
  const crossing = (await tool('pcb_get_routing_order', { includePaths: true })).items;
  assert.deepEqual(crossing.map(n => n.net), ['Short', 'Long']); assert.ok(crossing.every(n => n.committed));
  assert.equal(crossing[0].lengthMm, 6); assert.ok(crossing[1].lengthMm > crossing[1].estimatedLengthMm);
  const crossingLog = (await tool('pcb_get_routing_report', { limit: 500 })).entries.map(e => e.message);
  assert.ok(crossingLog.findIndex(m => m.startsWith('Short: проложена')) < crossingLog.findIndex(m => m === 'Прокладка Long'));
  const crossingPng = await tool('pcb_get_preview', { width: 1000 });
  await writeFile(resolve(root, 'artifacts/qa/sequential-crossing.png'), Buffer.from(crossingPng.content[0].data, 'base64'));
  await tool('pcb_export_routing_report', { path: resolve(root, 'artifacts/qa/stage2-report.json') });
  const stage2Report = JSON.parse((await readFile(resolve(root, 'artifacts/qa/stage2-report.json'), 'utf8')).replace(/^\uFEFF/, ''));
  assert.equal(stage2Report.status.stage, 2); assert.deepEqual(stage2Report.nets.map(n => n.net), ['Short', 'Long']);
  await tool('pcb_start_routing', { stage: 1, searchStepMm: .25 }); assert.equal((await waitRouting()).state, 'completed');
  assert.equal((await tool('pcb_get_board')).wireCount, 0);
  const boundedBoard = resolve(root, 'artifacts/qa/routing-limit.dsn');
  await writeFile(boundedBoard, `(pcb bounded (unit mm) (resolution mm 1000)
    (structure (layer Top (type signal)) (boundary (rect pcb 0 0 32 12)) (rule (width .2) (clearance .2)))
    (placement (component T (place A 2 4 front 0) (place B 28 6 front 0)))
    (library (image T (pin P 1 0 0)) (padstack P (shape (rect Top -1 -.15 1 .15))))
    (network (net N (pins A-1 B-1))))`);
  await tool('pcb_open', { dsnPath: boundedBoard });
  await tool('pcb_start_routing', { searchStepMm: .02, maxExpandedNodes: 100, maxNetMilliseconds: 10000, refinementPasses: 0, allowVias: false });
  assert.equal((await waitRouting()).state, 'completed');
  const boundedRoute = (await tool('pcb_get_routing_order', { includePaths: true })).items[0];
  assert.equal(boundedRoute.status, 'routed'); assert.equal(boundedRoute.attempts[0].limitReached, true);
  assert.equal(boundedRoute.attempts[0].layer, 'Top'); assert.equal(boundedRoute.attempts[0].expandedNodes, 100);
  assert.equal(boundedRoute.paths.length, 1);
  await tool('pcb_start_routing', { stage: 2 }); assert.equal((await waitRouting()).routed, 1);
  assert.equal((await tool('pcb_get_board')).wireCount, 1);

  const importedBoard = resolve(root, 'artifacts/qa/routing-imported.dsn');
  const importedReport = resolve(root, 'artifacts/qa/routing-imported.json');
  await writeFile(importedBoard, `(pcb imported (unit mm) (resolution mm 1000)
    (structure (layer Top (type signal)) (boundary (rect pcb 0 0 12 12)) (rule (width .2) (clearance .2)))
    (placement (component T (place A 2 6 front 0) (place B 10 6 front 0)))
    (library (image T (pin P 1 0 0)) (padstack P (shape (circle Top .3))))
    (network (net N (pins A-1 B-1)))
    (wiring (wire (path Top .2 2 6 10 6) (net N) (type fix))))`);
  await tool('pcb_open', { dsnPath: importedBoard });
  await tool('pcb_start_routing'); assert.equal((await waitRouting()).state, 'completed');
  await tool('pcb_start_routing', { stage: 2 }); assert.equal((await waitRouting()).routed, 1);
  const importedRoute = (await tool('pcb_get_routing_order', { includePaths: true })).items[0];
  assert.equal(importedRoute.committed, true); assert.equal(importedRoute.lengthMm, 0);
  assert.deepEqual(importedRoute.paths, []); assert.equal(importedRoute.routingAttempts, 0);
  await tool('pcb_export_routing_report', { path: importedReport });
  const restoredImport = await tool('pcb_open', { dsnPath: importedBoard, routingReportPath: importedReport });
  assert.equal(restoredImport.wireCount, 1); assert.equal(restoredImport.routing.routed, 1);

  const board = await tool('pcb_open', { dsnPath: demoDsn, doPath: demoDo });
  assert.equal(board.components, 4); assert.equal(board.nets, 3); assert.equal(board.layers.length, 4);
  const components = await tool('pcb_list_components', { query: 'IC1' }); assert.equal(components.items[0].reference, 'IC1');
  const component = await tool('pcb_inspect_component', { reference: 'IC1' }); assert.equal(component.pads.length, 3);
  const selected = await tool('pcb_select_component', { reference: 'IC1', focus: true }); assert.equal(selected.selectedComponent, 'IC1');
  const layers = await tool('pcb_set_layers', { visible: ['Bottom'] }); assert.deepEqual(layers.visibleLayers, ['Bottom']);
  const badLayer = await request('tools/call', { name: 'pcb_set_layers', arguments: { visible: ['missing'] } }); assert.equal(badLayer.isError, true);
  const afterBad = await tool('pcb_get_board'); assert.deepEqual(afterBad.visibleLayers, ['Bottom']);
  const invalidOpen = await request('tools/call', { name: 'pcb_open', arguments: { dsnPath: resolve(root, 'tests/fixtures/missing.dsn') } }); assert.equal(invalidOpen.isError, true);
  assert.equal((await tool('pcb_get_board')).components, 4);
  const net = await tool('pcb_select_net', { name: 'SIG' }); assert.equal(net.selectedNet, 'SIG');
  const rules = await tool('pcb_get_rules'); assert.equal(rules.commands.classes.length, 2);
  await tool('pcb_set_layers', { visible: ['Top', 'Gnd', 'Pwr', 'Bottom'] });
  await tool('pcb_select_net'); await tool('pcb_set_view', { fit: true });
  const preview = await tool('pcb_get_preview', { width: 1200 });
  assert.equal(preview.content[0].type, 'image');
  const png = Buffer.from(preview.content[0].data, 'base64'); assert.equal(png.subarray(1, 4).toString(), 'PNG');
  await mkdir(resolve(root, 'artifacts/qa'), { recursive: true });
  await writeFile(resolve(root, 'artifacts/qa/board.png'), png);
  await tool('pcb_set_display', { overview: true, labels: false });
  const overview = await tool('pcb_get_preview', { width: 1600 });
  await writeFile(resolve(root, 'artifacts/qa/layers.png'), Buffer.from(overview.content[0].data, 'base64'));
  await tool('pcb_set_display', { overview: false, labels: true });
  const resource = await request('resources/read', { uri: 'pcb://current/summary' }); assert.equal(JSON.parse(resource.contents[0].text).components, 4);
  const originalDo = await readFile(demoDo, 'utf8');
  const originalDsn = await readFile(demoDsn, 'utf8');
  await tool('pcb_update_rules', { savePath: resolve(root, 'artifacts/qa/mcp-rules.do'), classes: [{ name: 'Signal', widthMm: .254 }], wireGridMm: .05, necking: false });
  const edited = await tool('pcb_get_rules'); assert.ok(Math.abs(edited.commands.classes[0].width - .254) < 1e-9); assert.ok(Math.abs(edited.commands.grids.wire - .05) < 1e-9);
  assert.equal(edited.steps[3].arguments, '25 16');
  await tool('pcb_open', { dsnPath: demoDsn, doPath: demoDo });
  async function waitRouting() {
    const deadline = Date.now() + 120000;
    for (;;) {
      const result = await request('tools/call', { name: 'pcb_routing_status', arguments: {} });
      assert.equal(result.isError, false); const status = result.structuredContent;
      if (!['running', 'cancelling'].includes(status.state)) return status;
      if (Date.now() > deadline) throw Error('Routing did not complete');
      await new Promise(resolve => setTimeout(resolve, 300));
    }
  }
  await tool('pcb_start_routing', { searchStepMm: .25 });
  const finished = await waitRouting(); assert.equal(finished.state, 'completed'); assert.equal(finished.completed, 3); assert.equal(finished.committed, false);
  const order = await tool('pcb_get_routing_order', { limit: 500, includePaths: true }); assert.equal(order.items.length, 3);
  const routed = order.items.filter(r => r.status === 'routed');
  assert.equal(routed.length, 2, JSON.stringify(order.items.map(({ net, status, reason }) => ({ net, status, reason }))));
  for (let i = 0; i < routed.length; i++) { assert.equal(routed[i].order, i + 1); assert.equal(routed[i].vias, 0); if (i) assert.ok(routed[i].lengthMm >= routed[i - 1].lengthMm); }
  for (const r of order.items.filter(r => r.status !== 'routed')) { assert.equal(r.lengthMm, null); assert.equal(r.order, null); }
  assert.equal(order.items.find(r => r.net === 'VCC').status, 'excluded');
  const logs = await tool('pcb_get_routing_report', { limit: 500 }); assert.ok(logs.entries.length >= 3);
  const logTail = await tool('pcb_get_routing_report', { afterSequence: logs.entries.at(-1).sequence }); assert.equal(logTail.entries.length, 0);
  await tool('pcb_preview_route', { net: routed[0].net });
  const routePreview = await tool('pcb_get_preview', { width: 1200 });
  await writeFile(resolve(root, 'artifacts/qa/route-preview.png'), Buffer.from(routePreview.content[0].data, 'base64'));
  await tool('pcb_preview_route');
  await tool('pcb_export_routing_report', { path: resolve(root, 'artifacts/qa/routing-report.json') });
  const exported = JSON.parse((await readFile(resolve(root, 'artifacts/qa/routing-report.json'), 'utf8')).replace(/^\uFEFF/, '')); assert.equal(exported.nets.length, 3);
  await tool('pcb_export_routing_report', { path: resolve(root, 'artifacts/qa/routing-report.csv') });
  const afterRouting = await tool('pcb_get_board'); assert.equal(afterRouting.wireCount, 0); assert.equal(afterRouting.viaCount, 0);
  assert.equal(await readFile(demoDo, 'utf8'), originalDo); assert.equal(await readFile(demoDsn, 'utf8'), originalDsn);
  await tool('pcb_show_routing_report');
  await tool('pcb_preview_route', { net: 'SIG' });
  await tool('pcb_set_display', { planes: false, labels: false });
  const corrected = await tool('pcb_get_preview', { width: 1400 });
  await writeFile(resolve(root, 'artifacts/qa/signal-preview.png'), Buffer.from(corrected.content[0].data, 'base64'));
  console.log('PASS routing, reports, rule editing and unchanged source files: ' + JSON.stringify(finished));
  await tool('pcb_show');
  console.log('PASS full MCP integration; previews saved in artifacts/qa');
} finally {
  for (const task of pending.values()) clearTimeout(task.timer);
  child.stdin.end();
  let timer;
  try {
    await Promise.race([exited, new Promise((_, reject) => { timer = setTimeout(() => reject(Error('MCP stdio did not close while the GUI remained open')), 5000); })]);
    console.log('PASS MCP shutdown with native window still open');
  } finally { clearTimeout(timer); child.kill(); }
}
