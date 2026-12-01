import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';
import { connect } from './mcp-client.mjs';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const dsnPath = resolve(root, 'tests', 'fixtures', 'contact-audit.dsn');
const original = await readFile(dsnPath);
const client = await connect(root, { folder: process.argv[2], pipe: `RoutePcb.Contacts-${process.pid}-${Date.now()}` });
const { tool } = client;
const guard = state => ({ sessionId: state.sessionId, expectedRevision: state.revision });
let draftOpen = false;
let testFailed = false;

try {
  const catalog = await client.listTools();
  for (const name of ['pcb_check_contacts', 'pcb_preview_contact_repair']) {
    assert.equal(catalog.find(entry => entry.name === name)?.annotations.readOnlyHint, true);
  }
  const opened = await tool('pcb_open', { dsnPath });
  assert.equal(opened.capabilities.copperContacts, true);

  const audit = await tool('pcb_check_contacts', { layer: 'Top', kind: 'via', limit: 1 });
  assert.equal(audit.sessionId, null);
  assert.equal(audit.objects.pads, 2);
  assert.equal(audit.objects.vias, 2);
  assert.equal(audit.objects.wires, 2);
  assert.equal(audit.layers.Bottom.via.centered, 2);
  assert.equal(audit.total, 1);
  assert.equal(audit.nextOffset, null);
  const [defect] = audit.items;
  assert.equal(defect.status, 'near_gap');
  assert.equal(defect.gapMm, 0.0743);
  assert.equal((await tool('pcb_check_contacts', { layer: 'Bottom', kind: 'via' })).total, 0);
  assert.deepEqual((await tool('pcb_check_contacts', { offset: 1 })).items, []);

  const baseWires = await tool('pcb_list_objects', { kind: 'wire' });
  const basePreview = await tool('pcb_preview_contact_repair', { contactId: defect.id, ...guard(audit) });
  assert.equal(basePreview.safeToApply, true);
  assert.deepEqual(await tool('pcb_list_objects', { kind: 'wire' }), baseWires);
  assert.equal((await tool('pcb_get_board')).editing, null);

  assert.equal((await tool('pcb_set_panel', { panel: 'contacts', visible: true })).ui.panels.contacts, true);
  let selected;
  for (let poll = 0; poll < 40 && !selected; poll++) {
    if (poll > 0) await delay(100);
    selected = (await tool('pcb_get_board')).ui.selectedContact;
  }
  assert.equal(selected?.id, defect.id);
  assert.equal(selected.revision, audit.revision);
  assert.equal(selected.layer, defect.layer);
  assert.deepEqual(selected.atMm, defect.atMm);
  assert.equal((await tool('pcb_set_panel', { panel: 'contacts', visible: false })).ui.selectedContact, null);

  const draft = await tool('pcb_edit_begin');
  draftOpen = true;
  const fresh = await tool('pcb_check_contacts');
  assert.deepEqual(guard(fresh), guard(draft));
  await assert.rejects(tool('pcb_preview_contact_repair', { contactId: defect.id, ...guard(audit) }), /pcb_check_contacts/);
  const before = await tool('pcb_list_objects', { kind: 'wire' });
  const preview = await tool('pcb_preview_contact_repair', { contactId: fresh.items[0].id, ...guard(fresh) });
  assert.equal(preview.state, 'preview');
  assert.equal(preview.safeToApply, true);
  assert.equal(preview.validation.canCommit, true);
  assert.equal(preview.operations.length, 1);
  assert.deepEqual(Object.keys(preview.operations[0]).sort(), ['id', 'operation', 'points']);
  assert.equal(preview.operations[0].operation, 'set_points');
  assert.deepEqual(await tool('pcb_list_objects', { kind: 'wire' }), before);
  assert.equal((await tool('pcb_edit_status')).canUndo, false);

  const applied = await tool('pcb_edit_apply', { ...guard(fresh), operations: preview.operations });
  assert.equal(applied.canUndo, true);
  assert.equal((await tool('pcb_edit_check')).validation.canCommit, true);
  const repaired = await tool('pcb_check_contacts');
  assert.equal(repaired.total, 0);
  assert.equal(repaired.layers.Top.via.centered, 2);
  await assert.rejects(tool('pcb_edit_apply', { ...guard(fresh), operations: preview.operations }));
  await tool('pcb_edit_commit', guard(applied));
  draftOpen = false;
  assert.equal((await tool('pcb_check_contacts')).total, 0);
  assert.deepEqual(await readFile(dsnPath), original);
  console.log('PASS copper contact audit, native panel, read-only preview and checked draft repair');
} catch (error) {
  testFailed = true;
  throw error;
} finally {
  try {
    if (draftOpen) {
      const state = await tool('pcb_edit_status');
      if (state.active) await tool('pcb_edit_cancel', guard(state));
    }
    await tool('pcb_close', { discardChanges: true });
  } catch (error) {
    if (!testFailed) throw error;
    console.error('Could not close the isolated RoutePCB test window:', error.message);
  } finally {
    await client.close();
  }
}
