'use strict';

const openAgentSchedule = (() => {
  const dialog = $('schedule-dialog');
  const goal = $('schedule-goal');
  const time = $('schedule-time');
  const save = $('schedule-save');
  const run = $('schedule-run');
  const pause = $('schedule-pause');
  const resultLink = $('schedule-result-open');
  let session;

  function showError(message) {
    $('schedule-error').textContent = message;
    $('schedule-error').hidden = !message;
  }

  function render() {
    const job = session.data?.job;
    const scheduler = job?.scheduler;
    const loading = session.busy || !session.data;
    const dirty = goal.value.trim() !== (job?.goal || '') || time.value !== (job?.time || '');
    const changed = session.data && session.data.revision !== session.revision;
    goal.disabled = time.disabled = save.disabled = loading || !!changed;
    run.hidden = pause.hidden = !scheduler;
    run.disabled = loading || dirty || changed || job?.needs_review || scheduler?.paused || scheduler?.state === 'Running';
    pause.disabled = loading || (scheduler?.paused && (changed || job?.needs_review));
    pause.textContent = scheduler?.paused ? 'Resume' : 'Pause';
    resultLink.hidden = !job?.last?.run_id;
    let status = '';
    if (!session.data) status = 'Loading schedule…';
    else if (changed) status = 'Close this dialog and reload the agent to review the latest definition.';
    else if (job?.needs_review) status = 'Agent definitions changed. Review the agent and save this schedule again.';
    else if (job && !scheduler) status = 'The system task is missing. Save this schedule again.';
    else if (scheduler?.state === 'Running') status = 'Running…';
    else if (scheduler?.paused) status = 'Paused';
    else if (scheduler?.next_run) status = 'Next run · ' + new Date(scheduler.next_run).toLocaleString();
    $('schedule-state').textContent = status;
    const last = job?.last;
    let result = '';
    if (scheduler?.last_code && scheduler.state !== 'Running' &&
        (!last || new Date(scheduler.last_run) > new Date(last.started))) {
      result = 'The scheduler reported an error (' + scheduler.last_code + ').';
    } else if (last) {
      const outcome = last.success ? 'Completed' : 'Failed';
      result = outcome + ' · ' + new Date(last.finished).toLocaleString() + ' · ' + last.detail;
    }
    $('schedule-result').textContent = result;
  }

  async function update(current, action) {
    if (!current || current !== session || current.busy || (!action && current.request)) return;
    if (action) {
      current.busy = true;
      showError('');
      render();
      await current.request;
    }
    if (session !== current) return;
    const loadFields = !current.data || action === 'save';
    const spec = {agent: current.agent, action, revision: current.revision, goal: goal.value, time: time.value};
    const request = !action ? api('/api/schedule?agent=' + encodeURIComponent(current.agent)) :
      action === 'pause' ? api('/api/schedule', spec) : reviewedRequest('/api/schedule', spec);
    current.request = request.catch(() => {});
    try {
      const data = await request;
      if (!data || session !== current) return;
      if (loadFields) {
        showError('');
        goal.value = data.job?.goal || '';
        time.value = data.job?.time || '';
      }
      current.data = data;
      if (action === 'run') toast('Run requested.');
    } catch (error) {
      if (session === current) showError(error.message);
    } finally {
      current.request = null;
      if (action) current.busy = false;
      if (session === current) render();
    }
  }

  $('schedule-form').addEventListener('submit', event => {
    event.preventDefault();
    update(session, 'save');
  });
  goal.addEventListener('input', render);
  time.addEventListener('input', render);
  run.addEventListener('click', () => update(session, 'run'));
  pause.addEventListener('click', () => update(session, session.data.job.scheduler.paused ? 'resume' : 'pause'));
  resultLink.addEventListener('click', async () => {
    selected = session.data.job.last.run_id;
    focus = null;
    dialog.close();
    setView('agents');
    await refresh();
  });
  dialog.addEventListener('close', () => {
    clearInterval(session?.poll);
    session = null;
  });
  return (agent, revision) => {
    session = {agent: agent.name, revision};
    goal.value = time.value = '';
    $('schedule-title').textContent = 'Schedule ' + agent.name;
    $('schedule-access').textContent = agent.write_scope.length ?
      'Write access · ' + agent.write_scope.join(', ') : 'Project access · read-only';
    showError('');
    render();
    dialog.showModal();
    update(session);
    session.poll = setInterval(() => update(session), 5000);
  };
})();
