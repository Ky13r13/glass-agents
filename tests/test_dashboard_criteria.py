"""Exercise the planned brief and readiness interactions without a provider or browser."""
from pathlib import Path
import shutil
import subprocess
import unittest

from agentctl.agent_config import starter_config
from agentctl.common import UserError, write_json
from agentctl.dashboard import Dashboard
from test_workflows import BaseWorkspace


class CriteriaIntake(BaseWorkspace):
    def test_only_configured_checks_can_be_selected_when_queueing(self):
        config = starter_config()
        config["tools"]["csv"] = {"argv": ["fixture-check"]}
        config["workflows"]["default"].update(planner="advisor", required_checks=["csv"])
        write_json(self.root / ".agentctl/agents.json", config)
        self.approve_commands()
        dashboard = Dashboard(self.root, self.cfg)
        try:
            spec = {"backend": "claude-sdk", "permission": "workspace-write", "goal": "Handle commas"}
            plan = dashboard.access_review("/api/jobs", spec)
            self.assertTrue(plan["supports_criteria"])
            self.assertEqual(plan["required_checks"], ["csv"])
            criterion = {"id": "commas", "text": "Quote embedded commas", "check": "unknown"}
            brief = {"deliverable": "CSV export", "boundary": "src/export.py", "criteria": [criterion]}
            with dashboard.guard:
                with self.assertRaisesRegex(UserError, "required check"):
                    dashboard.enqueue(dict(spec, requirements=brief))
                criterion.update(check="csv", require_tests=True)
                job = dashboard.enqueue(dict(spec, requirements=brief))
                dashboard.cancel(job["id"])
                self.assertEqual(dashboard.find(job["id"])["requirements"], brief)
        finally:
            dashboard.close()


@unittest.skipUnless(shutil.which("node"), "Node.js needed for dashboard interactions")
class DashboardCriteria(unittest.TestCase):
    def test_criteria_editor_and_evidence(self):
        web = Path(__file__).resolve().parents[1] / "agentctl/web"
        result = subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
const fields = {}, noop = () => {};
class Element {
  constructor(tag) { this.localName = tag; this.children = []; this.value = ''; this.isConnected = true; }
  set id(value) { fields[value] = this; }
  set innerHTML(value) { throw Error('Agent text must never be interpreted as HTML'); }
  addEventListener(event, listener) { this[event] = listener; }
  setAttribute() {}
  setCustomValidity(message) { this.error = message; }
  showModal() { this.open = true; }
  finish(value) { assert.ok(this.open); this.open = false; this.returnValue = value; this.close(); }
  focus() { this.focused = true; }
  scrollIntoView() {}
  closest(tag) { return this.localName === tag ? this : this.parentElement?.closest(tag); }
  querySelector() { return {}; }
  append(...nodes) { for (const n of nodes) { if (n instanceof Element) n.parentElement = this; this.children.push(n); } }
  insertBefore(node, before) { this.children.splice(this.children.indexOf(before), 0, node); }
  remove() { const a = this.parentElement.children; a.splice(a.indexOf(this), 1); }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  text() { return [this.textContent, ...this.children.map(n => n instanceof Element ? n.text() : n)].join(' '); }
  all(tag) { return [this, ...this.children.flatMap(n => n instanceof Element ? n.all(tag) : [])].filter(n => n.localName === tag); }
  button(title) { return this.all('button').find(b => b.textContent === title); }
}
const field = id => fields[id] ??= new Element();
const document = {getElementById: field, createElement: tag => new Element(tag),
  querySelector: () => ({}), querySelectorAll: () => [], addEventListener: noop};
class Observer { observe() {} }
const ctx = vm.createContext({document, MutationObserver: Observer, ResizeObserver: Observer,
  matchMedia: () => ({}), addEventListener: noop, agentPortrait: noop, brandPortrait: noop, attachDropletPull: noop,
  requestAnimationFrame: noop, setTimeout: noop, setInterval: noop, fetch: () => new Promise(noop)});
for (const file of ['app.js', 'management.js']) vm.runInContext(fs.readFileSync(file, 'utf8'), ctx);
const plan = {roles:[], includes:[], commands_approved:true, token:'reviewed', required_checks:['csv','csv'],
  supports_criteria:true, requirement_questions:{deliverable:'What?', boundary:'Where?', acceptance:'How?'}};
const calls = [];
ctx.api = async (path, body) => {
  calls.push(path);
  return path === '/api/access-review' ? plan : body;
};
const tick = () => new Promise(setImmediate);
(async () => {
  const brief = field('requirements-fields'), access = field('access-review-dialog');
  const request = ctx.reviewedRequest('/api/jobs', {goal:'Fix CSV'});
  await tick();
  const [deliverable, boundary, acceptance] = brief.all('textarea');
  deliverable.value = 'Export CSV'; boundary.value = 'Export only';
  const [toggle] = brief.all('input');
  toggle.checked = true; toggle.onchange();
  assert.equal(acceptance.disabled, true);
  const [editor] = brief.all('fieldset');
  const rows = () => editor.all('fieldset').slice(1);
  const first = rows()[0], select = first.all('select')[0];
  assert.deepEqual(select.all('option').map(o => o.value), ['', 'check:csv', 'source', 'human']);
  select.value = 'check:csv'; select.onchange();
  first.all('input').at(-1).checked = true;
  first.all('textarea')[0].value = 'Quotes are escaped';
  editor.button('Add criterion').click();
  const second = rows()[1], [id, path] = second.all('input');
  id.value = 'ac-1'; id.oninput(); assert.match(id.error, /different ID/);
  id.value = 'source-file'; id.oninput(); assert.equal(id.error, '');
  second.all('select')[0].value = 'source'; second.all('select')[0].onchange();
  assert.equal(path.disabled, false);
  path.value = '../notes'; path.oninput(); assert.match(path.error, /relative/);
  path.value = 'src/export.py'; path.oninput(); assert.equal(path.error, '');
  second.all('textarea')[0].value = 'Exporter documented';
  editor.button('Add criterion').click();
  editor.button('Add criterion').click();
  rows()[2].button('Remove').click();
  const third = rows()[2];
  third.all('select')[0].value = 'human'; third.all('select')[0].onchange();
  third.all('textarea')[0].value = 'Inspect output';
  for (let i = 3; i < 12; i++) editor.button('Add criterion').click();
  assert.equal(editor.button('Add criterion').disabled, true);
  while (rows().length > 3) rows().at(-1).button('Remove').click();
  assert.equal(editor.button('Add criterion').disabled, false);
  toggle.checked = false; toggle.onchange();
  assert.equal(editor.disabled, true);
  assert.equal(acceptance.disabled, false);
  toggle.checked = true; toggle.onchange();
  field('requirements-dialog').finish('continue');
  await tick();
  assert.match(field('access-review-content').text(), /source-file/);
  assert.deepEqual(calls, ['/api/access-review', '/api/access-review']);
  access.finish('approve');
  const submitted = await request;
  assert.equal(submitted.review, 'reviewed');
  assert.deepEqual(JSON.parse(JSON.stringify(submitted.requirements)), {
    deliverable:'Export CSV', boundary:'Export only', criteria:[
      {id:'AC-1',text:'Quotes are escaped',check:'csv',require_tests:true},
      {id:'source-file',text:'Exporter documented',source:'src/export.py'},
      {id:'AC-4',text:'Inspect output',human:true}]});
  plan.supports_criteria = false;
  const legacy = ctx.reviewedRequest('/api/jobs', {goal:'Inspect CSV'});
  await tick();
  assert.equal(brief.all('input').length, 0);
  brief.all('textarea')[2].value = ' Free text ';
  field('requirements-dialog').finish('continue');
  await tick(); access.finish('approve');
  assert.equal((await legacy).requirements.acceptance, 'Free text');

  const criteria = [
    {id:'AC-1',text:'Quotes',status:'failed',tool:'csv',tests_passed:0,check_ids:['first'],reason:'No passing tests.'},
    {id:'source-file',text:'Source',status:'inspect',path:'src/export.py',line:8,excerpt:'<img src=bad>',finding:'Export function.'},
    {id:'AC-4',text:'Inspect output',kind:'human',status:'pending',proposal:'csv'},
    {id:'sign-off',text:'Release',status:'approved',decision_id:'d1',note:'Approved after inspection.'}];
  const checks = ['first','2','3','4'].map(call_id => ({call_id,argv:['check'],exit_code:0}));
  const job = {id:'j',run_id:'proof',status:'completed',backend:'claude-sdk',run:{workflow_type:'feedback',status:'completed',loop_outcome:'accepted',checks}};
  ctx.api = async path => { assert.equal(path,'/api/readiness?id=proof'); return {ready:false,criteria,checks:[],reasons:[]}; };
  vm.runInContext("state = {jobs:[]}", ctx);
  ctx.renderResults(job);
  const root = field('tab-results');
  await root.button('Check readiness').click();
  for (const text of ['No passing tests.', '0 tests passed', 'src/export.py:8', '<img src=bad>', 'Export function.',
     'agentctl decide proof AC-4 --approve', 'agentctl decide proof AC-4 --reject', 'Decision · d1', 'Approved after inspection.']) {
    assert.ok(root.text().includes(text), text);
  }
  assert.equal(root.all('img').length, 0);
  root.button('View receipt first').click();
  assert.ok(field('receipt-first').focused);
  assert.ok(field('receipt-first').closest('details').open);
  job.run.loop_outcome = 'rejected';
  ctx.renderResults(job);
  await root.button('Check readiness').click();
  assert.doesNotMatch(root.text(), /agentctl decide/);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""], cwd=web, capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
