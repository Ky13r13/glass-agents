"""Exercise the launch dialog's real handlers without starting a model or a browser."""
from pathlib import Path
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "Node.js needed for the dashboard JavaScript")
class DashboardLaunch(unittest.TestCase):
    def test_repeat_routes_built_in_and_saved_workflows_separately(self):
        script = Path(__file__).resolve().parents[1] / "agentctl/web/app.js"
        result = subprocess.run(["node", "-e", r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fields = {};
const noop = () => {};
class Element {
  constructor(label, value = '') { this.value = value; }
  addEventListener(event, fn) { this[event] = fn; }
  querySelector() { return {}; }
  replaceChildren(option) { this.value = option?.value || ''; }
  append(option) { this.value ||= option?.value; }
  add() {}
  reset() {}
  showModal() {}
}
const field = id => fields[id] ??= new Element();
const document = {getElementById: field, createElement: () => new Element(),
  querySelector: () => ({}), querySelectorAll: () => [], addEventListener: noop};
class Observer { observe() {} }
const requests = [];
const context = vm.createContext({document, Option: Element, MutationObserver: Observer,
  ResizeObserver: Observer, matchMedia: () => ({}), addEventListener: noop,
  agentPortrait: noop, brandPortrait: noop, attachDropletPull: noop, requestAnimationFrame: noop,
  setTimeout: noop, setInterval: noop, fetch: () => new Promise(noop),
  reviewedRequest: (path, spec) => { requests.push({path, spec}); }});
vm.runInContext(require('node:fs').readFileSync(process.argv[1], 'utf8'), context);
vm.runInContext("state = {workflows: [{name: 'code-review', writes: false}]}", context);
function submit() {
  field('launch-form').submit({preventDefault: noop});
  return requests.pop();
}
const job = {backend: 'claude-sdk', agent_workflow: 'code-review', permission: 'workspace-write', model: 'fixture'};
context.openLaunch({...job, template: 'code-review', template_backend: 'codex'});
assert.equal(field('launch-backend').disabled, false);
assert.equal(field('launch-permission').value, 'read-only');
const repeated = submit();
assert.equal(repeated.path, '/api/workflow');
assert.equal(repeated.spec.workflow, 'code-review');
assert.equal(repeated.spec.backend, 'codex');
assert.equal(repeated.spec.model, 'fixture');
field('launch-backend').value = 'claude-sdk';
field('launch-backend').change();
const claude = submit();
assert.equal(claude.path, '/api/workflow');
assert.equal(claude.spec.workflow, 'code-review');
assert.equal(claude.spec.backend, 'claude-sdk');
context.openLaunch(job);
assert.equal(field('launch-backend').disabled, true);
const saved = submit();
assert.equal(saved.path, '/api/jobs');
assert.equal(saved.spec.agent_workflow, 'code-review');
""", str(script)], capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
