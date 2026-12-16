'use strict';

function briefField(label, control) {
  const field = node('label', 'field', label);
  field.append(control);
  return field;
}

function criteriaEditor(fields, acceptance, checks) {
  const toggle = node('input'), label = node('label', 'criteria-toggle');
  toggle.type = 'checkbox';
  label.append(toggle, 'Link each criterion to evidence');
  const editor = node('fieldset', 'criteria-editor');
  editor.hidden = editor.disabled = true;
  const items = node('div'), rows = [];
  let sequence = 0;
  const add = button('Add criterion', 'button secondary', () => addRow().text.focus());
  editor.append(node('legend', '', 'Acceptance criteria'), items, add);
  if (!checks.length) editor.append(node('p', 'muted', 'Readiness also requires a workflow check. Configure one in Teams.'));
  fields.insertBefore(label, acceptance.parentElement);
  fields.append(editor);

  function validateIds() {
    const used = new Set();
    for (const {id} of rows) {
      const name = id.value.trim();
      id.setCustomValidity(!/^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/.test(name)
        ? 'Start with a letter. Use letters, digits, hyphens or underscores.'
        : used.has(name.toLowerCase()) ? 'Choose a different ID for this criterion.' : '');
      used.add(name.toLowerCase());
    }
  }

  function updateRows() {
    add.disabled = rows.length >= 12;
    rows.forEach(({remove, legend}, index) => {
      legend.textContent = 'Criterion ' + (index + 1);
      remove.hidden = rows.length === 1;
      remove.setAttribute('aria-label', 'Remove criterion ' + (index + 1));
    });
    validateIds();
  }

  function addRow() {
    const row = node('fieldset', 'criterion-row'), legend = node('legend');
    const id = node('input'), text = node('textarea'), evidence = node('select');
    id.required = text.required = evidence.required = true;
    do { id.value = 'AC-' + (++sequence); } while (rows.some(r => r.id.value.trim().toUpperCase() === id.value));
    id.maxLength = 40;
    id.oninput = validateIds;
    text.rows = 2;
    text.maxLength = 400;
    text.oninput = () => text.setCustomValidity(text.value.trim() ? '' : 'Describe the expected result.');
    const options = [['', 'Choose evidence'], ...[...new Set(checks)].map(c => ['check:' + c, 'Check · ' + c]),
      ['source', 'Source finding'], ['human', 'Human decision']];
    for (const [value, title] of options) {
      const option = node('option', '', title);
      option.value = value;
      evidence.append(option);
    }
    const test = node('input'), tests = node('label', 'criteria-toggle');
    test.type = 'checkbox';
    tests.append(test, 'Require the check to report at least one passing test');
    const path = node('input'), source = briefField('Project file to cite', path);
    path.placeholder = 'src/export.py';
    path.maxLength = 400;
    path.required = true;
    path.oninput = () => {
      const value = path.value.trim();
      const invalid = /[\\:*?\[\]\x00-\x1f]/.test(value)
        || value.split('/').some(part => ['', '.', '..', '.agentctl', '.git'].includes(part.toLowerCase()));
      path.setCustomValidity(invalid ? 'Enter a project-relative file such as src/export.py.' : '');
    };
    const human = node('p', 'muted', 'Record the human decision in the terminal after reviewing the run.');
    evidence.onchange = () => {
      tests.hidden = !evidence.value.startsWith('check:');
      source.hidden = path.disabled = evidence.value !== 'source';
      human.hidden = evidence.value !== 'human';
    };
    evidence.onchange();
    const remove = button('Remove', 'text-button', () => {
      const index = rows.findIndex(r => r.id === id);
      rows.splice(index, 1);
      row.remove();
      updateRows();
      (rows[index]?.text || add).focus();
    });
    const header = node('div', 'criterion-fields');
    header.append(briefField('ID', id), briefField('Evidence', evidence), remove);
    row.append(legend, header, briefField('Expected result', text), source, tests, human);
    items.append(row);
    const entry = {id, text, evidence, path, test, remove, legend};
    rows.push(entry);
    updateRows();
    return entry;
  }

  toggle.onchange = () => {
    acceptance.parentElement.hidden = acceptance.disabled = toggle.checked;
    editor.hidden = editor.disabled = !toggle.checked;
    if (toggle.checked && !rows.length) addRow();
  };
  return () => rows.map(({id, text, evidence, path, test}) => {
    const criterion = {id: id.value.trim(), text: text.value.trim()};
    if (evidence.value === 'human') criterion.human = true;
    else if (evidence.value === 'source') criterion.source = path.value.trim();
    else {
      criterion.check = evidence.value.slice('check:'.length);
      if (test.checked) criterion.require_tests = true;
    }
    return criterion;
  });
}

function reviewChecks(content, plan) {
  const sandboxes = plan.check_sandboxes || {};
  const counts = new Map(), host = [];
  for (const name of plan.required_checks) {
    if (Object.hasOwn(sandboxes, name)) counts.set(name, (counts.get(name) || 0) + 1);
    else host.push(name);
  }
  if (host.length) {
    const label = counts.size ? 'Checks on the project host' : 'Required checks run on the project host';
    content.append(node('p', '', label + ' · ' + host.join(', ')));
  }
  if (!counts.size) return;
  const block = node('section', 'access-role');
  block.append(node('h3', '', 'Disposable Docker checks'),
    node('p', '', 'Each check gets a fresh container. Network disabled · No live mounts · No host fallback.'),
    node('p', 'muted', plan.sandbox_limits));
  for (const [name, count] of counts) {
    const target = sandboxes[name];
    const label = name + (count > 1 ? ' × ' + count : '');
    infoRow(block, label, 'Docker · ' + target.timeout_seconds + ' s timeout');
    infoRow(block, 'Image ID', target.image);
    const files = target.files;
    if (files.length <= 5) infoRow(block, 'Files copied in', files.join('\n'));
    else {
      const details = disclosure('Review all ' + files.length + ' files copied in');
      details.append(node('pre', '', files.join('\n')));
      block.append(details);
    }
  }
  content.append(block);
}

async function reviewedRequest(route, spec) {
  const dialog = $('access-review-dialog');
  if (dialog.open) throw new Error('Finish the current access review first.');
  const plan = await api('/api/access-review', {route, spec});
  if (dialog.open) throw new Error('Finish the current access review first.');
  if (plan.requirement_questions && !spec.requirements) {
    const intake = $('requirements-dialog');
    if (intake.open) throw new Error('Finish the current task brief first.');
    $('requirements-goal').textContent = spec.goal;
    const fields = $('requirements-fields');
    fields.replaceChildren();
    const answers = {};
    for (const [key, question] of Object.entries(plan.requirement_questions)) {
      const answer = document.createElement('textarea');
      answer.name = key;
      answer.rows = 2;
      answer.maxLength = 800;
      answer.required = true;
      answer.oninput = () => answer.setCustomValidity(answer.value.trim() ? '' : 'Enter a requirement.');
      fields.append(briefField(question, answer));
      answers[key] = answer;
    }
    const criteria = plan.supports_criteria && criteriaEditor(fields, answers.acceptance, plan.required_checks);
    intake.returnValue = '';
    intake.showModal();
    await new Promise(resolve => intake.addEventListener('close', resolve, {once: true}));
    if (intake.returnValue !== 'continue') return null;
    const requirements = {};
    for (const [key, input] of Object.entries(answers)) {
      if (!input.disabled) requirements[key] = input.value.trim();
    }
    if (criteria && answers.acceptance.disabled) requirements.criteria = criteria();
    return reviewedRequest(route, {...spec, requirements});
  }
  const content = $('access-review-content');
  content.replaceChildren(node('p', 'mono', plan.project));
  if (spec.goal) content.append(node('p', 'muted access-task', spec.goal));
  if (spec.requirements?.criteria) {
    const criteria = disclosure('Review acceptance criteria');
    for (const item of spec.requirements.criteria) {
      const evidence = item.check ? 'Check · ' + item.check + (item.require_tests ? ' · passing tests required' : '')
        : item.source ? 'Source · ' + item.source : 'Human decision';
      infoRow(criteria, item.id, item.text + '\n' + evidence);
    }
    content.append(criteria);
  }
  reviewChecks(content, plan);
  for (const role of plan.roles) {
    const block = node('section', 'access-role');
    block.append(node('h3', '', role.name + ' · ' + (BACKENDS[role.backend] || role.backend)),
      node('p', '', role.read));
    infoRow(block, 'Configured writes', role.write.length ? role.write.join(', ') : 'Read-only');
    infoRow(block, 'Context destination', [role.provider, role.model, role.endpoint].filter(Boolean).join(' · '));
    if (role.executable) infoRow(block, 'Executable', role.executable);
    infoRow(block, 'Shell', role.shell);
    infoRow(block, 'Web research', role.web);
    infoRow(block, 'Project commands', role.tools.join(', ') || 'None');
    infoRow(block, 'MCP servers', [...new Set([...role.servers, ...role.runtime_integrations])].join(', ') || 'None detected');
    content.append(block);
  }
  if (plan.includes.length) content.append(node('p', '', 'Included files · ' + plan.includes.join(', ')));
  if (!plan.commands_approved) content.append(node('p', 'error-text', 'Approve this project’s commands in Teams before launching.'));
  $('access-review-approve').disabled = !plan.commands_approved;
  dialog.returnValue = '';
  dialog.showModal();
  await new Promise(resolve => dialog.addEventListener('close', resolve, {once: true}));
  if (dialog.returnValue !== 'approve') return null;
  return api(route, {...spec, review: plan.token});
}

const retentionError = message => {
  $('retention-error').textContent = message;
  $('retention-error').hidden = !message;
};
const selectedRuns = () => [...$('retention-runs').querySelectorAll('input:checked')].map(input => input.value);

async function loadRetention() {
  let rows = $('retention-runs').querySelector('.retention-list');
  if (!rows) {
    rows = node('div', 'retention-list');
    $('retention-runs').append(rows);
  }
  $('retention-delete').disabled = true;
  $('retention-storage').textContent = 'Measuring run artifacts…';
  rows.replaceChildren();
  try {
    const data = await api('/api/retention');
    const size = new Intl.NumberFormat(undefined, {style: 'unit', unit: 'megabyte', maximumFractionDigits: 2})
      .format(data.artifact_bytes / 1e6);
    $('retention-storage').textContent = size + ' of run artifacts · ' + data.folder;
    $('retention-days').value = data.days ?? '';
    if (!data.runs.length) rows.append(node('p', 'muted', 'No finished runs.'));
    for (const run of data.runs) {
      const label = node('label', 'retention-row'), box = node('input');
      box.type = 'checkbox';
      box.value = run.id;
      label.append(box, node('span', '', clip(run.goal, 130) + ' · ' + new Date(run.created).toLocaleDateString()));
      rows.append(label);
    }
  } catch (error) {
    $('retention-storage').textContent = '';
    retentionError(error.message);
  }
}

$('retention-open').addEventListener('click', () => {
  retentionError('');
  $('retention-dialog').showModal();
  loadRetention();
});
$('retention-folder').addEventListener('click', async () => {
  try { await api('/api/retention', {action: 'open'}); }
  catch (error) { retentionError(error.message); }
});
$('retention-form').addEventListener('submit', async event => {
  event.preventDefault();
  const field = $('retention-days');
  try {
    retentionError('');
    await api('/api/retention', {action: 'policy', days: field.value ? field.valueAsNumber : null});
    toast('Retention saved.');
  } catch (error) { retentionError(error.message); }
});
$('retention-runs').addEventListener('change', () => {
  $('retention-delete').disabled = selectedRuns().length === 0;
});
$('retention-delete').addEventListener('click', async () => {
  const ids = selectedRuns();
  if (!ids.length || !window.confirm('Permanently delete the selected run records and artifacts?')) return;
  $('retention-delete').disabled = true;
  try {
    retentionError('');
    await api('/api/retention', {action: 'delete', ids, confirm: true});
    await loadRetention();
    await refresh();
  } catch (error) {
    retentionError(error.message);
    $('retention-delete').disabled = false;
  }
});
