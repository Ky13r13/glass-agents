'use strict';

async function reviewedRequest(route, spec) {
  const dialog = $('access-review-dialog');
  if (dialog.open) throw new Error('Finish the current access review first.');
  const plan = await api('/api/access-review', {route, spec});
  if (dialog.open) throw new Error('Finish the current access review first.');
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

async function showSchedules(pause = false) {
  const content = $('schedules-content');
  const button = $('schedules-pause-all');
  button.disabled = $('schedules-refresh').disabled = true;
  content.textContent = pause ? 'Pausing schedules…' : 'Loading schedules…';
  try {
    const rows = pause ? await api('/api/schedules/pause', {}) : await api('/api/schedules');
    content.replaceChildren();
    if (!rows.length) content.textContent = 'There are no schedules for this project.';
    for (const row of rows) {
      const item = node('section', 'access-role');
      item.append(node('h3', '', row.agent + ' · ' + row.time), node('p', 'muted access-task', row.goal));
      const scheduler = row.scheduler;
      const next = scheduler?.next_run ? new Date(scheduler.next_run).toLocaleString() : '';
      const status = row.error || (!scheduler ? 'System task missing' : scheduler.paused ? 'Paused' :
        scheduler.state === 'Running' ? 'Running' : next ? 'Next run · ' + next : 'Enabled');
      item.append(node('p', '', status));
      if (row.needs_review) item.append(node('p', 'muted', 'Review and save the agent schedule again.'));
      if (scheduler?.last_code && scheduler.state !== 'Running' &&
          (!row.last || new Date(scheduler.last_run) > new Date(row.last.started))) {
        item.append(node('p', 'muted', 'Scheduler error · ' + scheduler.last_code));
      } else if (row.last) {
        const result = row.last.success ? 'Completed' : 'Failed';
        item.append(node('p', 'muted access-task', result + ' · ' + new Date(row.last.finished).toLocaleString() + ' · ' + row.last.detail));
      }
      content.append(item);
    }
    button.disabled = !rows.some(row => row.error || (row.scheduler && !row.scheduler.paused));
  } catch (error) {
    content.textContent = error.message;
  } finally {
    $('schedules-refresh').disabled = false;
  }
}

$('schedule-overview').addEventListener('click', () => {
  $('schedules-dialog').showModal();
  showSchedules();
});
$('schedules-refresh').addEventListener('click', () => showSchedules());
$('schedules-pause-all').addEventListener('click', () => {
  if (window.confirm('Pause future scheduled starts for this project? Running tasks will continue.')) showSchedules(true);
});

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
