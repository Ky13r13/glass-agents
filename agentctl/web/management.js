'use strict';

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
    for (const [key, question] of Object.entries(plan.requirement_questions)) {
      const label = node('label', 'field', question);
      const answer = document.createElement('textarea');
      answer.name = key;
      answer.rows = 2;
      answer.maxLength = 800;
      answer.required = true;
      answer.oninput = () => answer.setCustomValidity(answer.value.trim() ? '' : 'Enter a requirement.');
      label.append(answer);
      fields.append(label);
    }
    intake.returnValue = '';
    intake.showModal();
    await new Promise(resolve => intake.addEventListener('close', resolve, {once: true}));
    if (intake.returnValue !== 'continue') return null;
    const requirements = Object.fromEntries([...fields.querySelectorAll('textarea')].map(a => [a.name, a.value.trim()]));
    return reviewedRequest(route, {...spec, requirements});
  }
  const content = $('access-review-content');
  content.replaceChildren(node('p', 'mono', plan.project));
  if (spec.goal) content.append(node('p', 'muted access-task', spec.goal));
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
  if (plan.required_checks.length) content.append(node('p', '', 'Required checks · ' + plan.required_checks.join(', ')));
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
