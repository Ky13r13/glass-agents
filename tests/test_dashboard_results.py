"""Exercise the dashboard's real output rendering with local event fixtures."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from agentctl.common import Store, state_dir
from agentctl.dashboard import Dashboard


class DashboardResults(unittest.TestCase):
    def test_review_metadata_comes_from_controller_events(self):
        with tempfile.TemporaryDirectory() as temp:
            dashboard = Dashboard(Path(temp))
            try:
                folder = state_dir(dashboard.root) / "runs" / "proof"
                folder.mkdir(parents=True)
                Store(dashboard.root).save({"id": "proof", "created": "2026-01-01", "folder": str(folder),
                                            "status": "completed"})
                event = {"type": "agentctl.review.decision", "iteration": 2, "required_checks": ["test", "lint"],
                         "checks_pass": False, "review": {"decision": "revise", "feedback": "Fix lint."}}
                (folder / "events.jsonl").write_text(json.dumps(event) + "\n", encoding="utf-8")
                output, = dashboard.events("proof")["events"]
                self.assertEqual(output["flow"]["iteration"], 2)
                self.assertEqual(output["flow"]["check_count"], 2)
                self.assertFalse(output["flow"]["checks_pass"])
                self.assertEqual(output["review_feedback"], "Fix lint.")
            finally:
                dashboard.close()

    @unittest.skipUnless(shutil.which("node"), "Node.js needed for dashboard interactions")
    def test_graph_report_and_on_demand_actions(self):
        script = Path(__file__).resolve().parents[1] / "agentctl/web/app.js"
        result = subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict'), vm = require('node:vm');
const fields = {}, noop = () => {};
class Element {
  constructor(tag) { this.localName = tag; this.children = []; this.style = {}; this.isConnected = true; }
  set id(id) { fields[id] = this; }
  set innerHTML(value) { throw Error('Agent output must stay text'); }
  addEventListener(event, fn) { this[event] = fn; }
  setAttribute() {}
  querySelector() { return {}; }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  text() { return [this.textContent, ...this.children.map(c => typeof c === 'string' ? c : c.text())].join(' '); }
  all(tag) { return [this, ...this.children.flatMap(c => c instanceof Element ? c.all(tag) : [])].filter(c => !tag || c.localName === tag); }
}
const field = id => fields[id] ??= new Element();
const document = {getElementById: field, createElement: tag => new Element(tag),
  querySelector: () => ({}), querySelectorAll: () => [], addEventListener: noop};
class Observer { observe() {} }
const context = vm.createContext({document, MutationObserver: Observer, ResizeObserver: Observer,
  matchMedia: () => ({}), addEventListener: noop, agentPortrait: noop, brandPortrait: noop, attachDropletPull: noop,
  requestAnimationFrame: noop, setTimeout: noop, setInterval: noop, fetch: () => new Promise(noop)});
vm.runInContext(require('node:fs').readFileSync(process.argv[1], 'utf8'), context);
const run = {workflow_type: 'feedback', status: 'completed', loop_outcome: 'accepted', loop_iteration: 7,
  checks: [{argv:['test'], exit_code:0, source_changed_during_check:true}, {argv:['lint'], exit_code:1, contract_passed:false}],
  answer_excerpt: '## Evidence\nSummary\n## Worker account (unverified)\n- **Done** <img src=bad>\n- `code`\nFull loop state: file\nAgent messages: path'};
context.job = {id:'j', run_id:'proof', status:'completed', backend:'claude-sdk', run};
context.events = Array.from({length:7}, (_, i) => ({review_feedback:'Feedback ' + i, flow:{type:'review.decision', iteration:i+1, check_count:i,
  checks_pass:i === 6, decision:i === 6 ? 'accept':'revise'}}));
vm.runInContext("selected = job.id; state = {jobs:[job]}; feeds.set(selected, {events}); setTab('results')", context);
const calls = [];
let recoverable = false;
context.api = async path => { calls.push(path); return {run_id:'proof', recoverable, reasons:['Inspect access'], action:'Check', phase:'review'}; };
const root = field('tab-results');
context.renderResults(context.job);
assert.equal(field('flow-panel').hidden, true);
assert.equal(field('run-path').all('li').length, 4);
assert.match(field('run-path').text(), /Round 1/);
assert.match(field('run-path').text(), /6 required checks passed/);
assert.match(field('run-path').text(), /Feedback 6/);
assert.match(root.text(), /0 of 2 recorded checks passed/);
assert.doesNotMatch(root.text(), /output contract failed/);
assert.match(root.all('details').find(el => el.text().includes('Goal, roles')).text(), /Agent messages: path/);
assert.match(root.text(), /Check readiness/);
assert.match(root.text(), /<img src=bad>/);
assert.equal(root.all('img').length, 0);
assert.equal(root.all('code').length, 1);
run.status = context.job.status = 'interrupted';
context.renderResults(context.job);
context.renderResults(context.job);
assert.deepEqual(calls, []);
(async () => {
  const button = root.all('button').find(el => el.textContent === 'Preview recovery');
  await button.click();
  assert.deepEqual(calls, ['/api/recovery?id=proof']);
  assert.doesNotMatch(root.text(), /--continue/);
  recoverable = true;
  await button.click();
  assert.match(root.text(), /agentctl recover proof --continue/);
  context.events.splice(0, 7, {flow:{type:'iteration.started', iteration:1}});
  run.final_review = {iteration:1, decision:'revise', check_ids:[]};
  context.renderRunPath(context.job);
  assert.match(field('run-path').text(), /Changes requested/);
  delete run.final_review;
  context.events.splice(0, 7, {kind:'message', text:'Hello'}, {kind:'tool'}, {kind:'tool'});
  context.renderRunPath(context.job);
  assert.match(field('run-path').text(), /Tool events · 2/);
  context.events.length = 0;
  context.renderRunPath(context.job);
  assert.equal(field('run-path').hidden, true);
  context.setTab('activity');
  assert.equal(field('flow-panel').hidden, false);
})().catch(error => { console.error(error); process.exitCode = 1; });
""", str(script)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
