"""Launch and receipt views distinguish disposable checks from host commands."""
from pathlib import Path
import shutil
import subprocess
import unittest

from agentctl.access_review import review
from agentctl.agent_config import starter_config
from agentctl.common import write_json
from agentctl.dashboard_teams import read_team_config, save_team, team_state
from test_workflows import BaseWorkspace


class SandboxReview(BaseWorkspace):
    def test_team_edit_preserves_execution_policy_and_review_shows_only_selected_checks(self):
        config = starter_config()
        policy = {"backend": "docker", "image": "sha256:" + "a" * 64, "files": ["src/export.py"]}
        config["tools"].update(lint={"argv": ["lint"]},
                               csv={"argv": ["python", "-m", "unittest"], "sandbox": policy, "timeout_seconds": 30},
                               unused={"argv": ["python", "extra.py"], "sandbox": dict(policy, files=["extra.py"])})
        checks = ["lint", "csv", "csv"]
        config["workflows"]["default"]["required_checks"] = checks
        write_json(self.root / ".agentctl/agents.json", config)
        self.approve_commands()
        team = team_state(self.root)
        self.assertEqual(list(team["available_tools"]), ["lint"])
        team["agents"][0]["instructions"] = "Inspect CSV changes."
        save_team(self.root, {"revision": team["revision"], "agents": team["agents"],
                              "workflow": {"name": "default", "lead": "worker", "reviewer": "reviewer"}})
        saved, _ = read_team_config(self.root)
        self.assertEqual(saved["tools"]["csv"]["sandbox"], policy)
        self.assertEqual(saved["workflows"]["default"]["required_checks"], checks)
        plan = review(self.root, self.cfg, {"backend": "claude-sdk"})
        self.assertTrue(plan["commands_approved"])
        self.assertEqual(plan["required_checks"], checks)
        self.assertEqual(plan["check_sandboxes"], {"csv": dict(policy, timeout_seconds=30)})
        self.assertTrue(plan["sandbox_limits"])
        self.assertNotIn("check_sandboxes", review(self.root, self.cfg, {"backend": "codex"}))


@unittest.skipUnless(shutil.which("node"), "Node.js needed for dashboard interactions")
class SandboxRendering(unittest.TestCase):
    def test_mixed_targets_and_receipts(self):
        web = Path(__file__).resolve().parents[1] / "agentctl/web"
        result = subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict'), vm = require('node:vm'), fs = require('node:fs');
const fields = {}, noop = () => {};
class Element {
  constructor() { this.children = []; }
  set id(value) { fields[value] = this; }
  set innerHTML(value) { throw Error('Use plain text for project paths'); }
  addEventListener() {}
  setAttribute() {}
  querySelector() { return {}; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  text() { return [this.textContent, ...this.children.map(n => n instanceof Element ? n.text() : n)].join(' '); }
}
const field = id => fields[id] ??= new Element();
const document = {getElementById: field, createElement: () => new Element(), createElementNS: () => new Element(),
  querySelector: () => ({}), querySelectorAll: () => [], addEventListener: noop};
class Observer { observe() {} }
const ctx = vm.createContext({document, MutationObserver: Observer, ResizeObserver: Observer,
  matchMedia: () => ({}), addEventListener: noop, agentPortrait: noop, brandPortrait: noop, attachDropletPull: noop,
  requestAnimationFrame: noop, setTimeout: noop, setInterval: noop, fetch: () => new Promise(noop)});
for (const file of ['app.js', 'management.js']) vm.runInContext(fs.readFileSync(file, 'utf8'), ctx);
ctx.renderPlan({goal:'Repair value', status:'blocked', reason:'Attempt limit reached', checks:[],
  steps:[{id:'fix', level:1, needs:[], role:'worker', write:['a.py'], goal:'Change <value>',
    criteria:['AC'], status:'blocked', attempts:[[{id:'receipt123', tool:'verify', status:'failed'}],[]]},
    {id:'inspect', level:2, needs:['fix'], role:'controller', write:[], goal:'Inspect it',
    criteria:['AC'], status:'waiting', attempts:[]}]});
for (const text of ['Change <value>', 'After fix', 'Attempt limit reached', 'receipt123', 'Combined checks']) {
  assert.ok(field('plan-graph').text().includes(text), text);
}
const image = 'sha256:' + 'a'.repeat(64), backend = 'docker';
const csv = {backend, image, files:['src/export.py'], timeout_seconds:30};
const plan = {required_checks:['lint', 'csv', 'csv'], check_sandboxes:{csv}, sandbox_limits:'1 CPU'};
const mixed = new Element();
ctx.reviewChecks(mixed, plan);
for (const text of ['project host · lint', 'Disposable Docker', 'Network disabled', 'No live mounts',
                    'No host fallback', '1 CPU', 'csv × 2', '30 s timeout', image, 'src/export.py']) {
  assert.ok(mixed.text().includes(text), text);
}
assert.doesNotMatch(mixed.text(), /lint, csv/);
const only = new Element();
csv.files = Array.from({length:6}, (_,i) => 'test-' + i + '.py');
ctx.reviewChecks(only, {...plan, required_checks:['csv']});
assert.doesNotMatch(only.text(), /project host/);
assert.match(only.text(), /Review all 6 files/);
assert.match(only.text(), /test-5.py/);
const sandbox = {backend, image, manifest_sha256:'b'.repeat(64), file_count:6, completed:true};
const checks = [{call_id:'r1', tool:'csv', argv:['test'], exit_code:0, sandbox},
                {call_id:'r2', tool:'lint', argv:['lint'], exit_code:0},
                {call_id:'r3', tool:'csv', argv:['test'], exit_code:124, sandbox:{backend,image,completed:false}, error:'No Docker CLI.'}];
vm.runInContext("state = {jobs:[]}", ctx);
ctx.renderResults({id:'j',run_id:'proof',status:'completed',run:{status:'completed',checks}});
const docker = field('receipt-r1').text(), host = field('receipt-r2').text();
assert.match(docker, /Docker sandbox · csv/);
assert.ok(docker.includes(image) && docker.includes(sandbox.manifest_sha256));
assert.match(host, /Project host/);
assert.doesNotMatch(host, /Docker/);
assert.match(field('receipt-r3').text(), /Docker check incomplete.*No Docker CLI/);
assert.doesNotMatch(field('receipt-r3').text(), /exit 124/);
assert.match(field('tab-results').text(), /Manual checks run on the project host/);
"""], cwd=web, capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
