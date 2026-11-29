'use strict';

{
  const fields = {
    'team-backend': 'backend', 'team-model': 'model', 'team-instructions': 'instructions', 'team-scope': 'write_scope'
  };
  let saved, roster = [], active, dirty = false, pending = false, promptDraft = false;
  const form = $('team-form');
  const workflow = $('team-workflow');
  const lead = $('team-lead');
  const reviewer = $('team-reviewer');
  const status = $('team-status');
  const draftSummary = $('team-draft-summary');
  const draftProvider = $('team-draft-provider');
  const draftModel = $('team-draft-model');
  const draftModels = new Map();
  let otherAgents = [], selectedWorkflow = '';
  let reserveAgents = new Set();
  let watchingDraft = null;
  draftModel.addEventListener('input', () => draftModels.set(draftProvider.value, draftModel.value));
  draftProvider.addEventListener('change', () => {
    modelPicker(draftModel.id, draftProvider.value, draftModels.get(draftProvider.value));
  });

  modelPicker(draftModel.id, draftProvider.value);

  function options(select, entries, selected) {
    select.replaceChildren(...entries.map(([value, label]) => new Option(label, value)));
    select.value = entries.some(([value]) => selected === value) ? selected : '';
  }

  function controls() {
    form.inert = pending;
    $('team-reload').disabled = pending;
    $('team-run').disabled = dirty || !workflow.value || pending;
    $('team-copy').disabled = !active || roster.length + otherAgents.length === saved?.max_agents;
    $('team-add').disabled = !saved || roster.length + otherAgents.length === saved.max_agents;
  }

  function changed() {
    dirty = true;
    promptDraft = false;
    draftSummary.hidden = true;
    status.textContent = 'Unsaved changes';
    controls();
  }

  function renderRoster() {
    $('team-count').textContent = roster.length + (roster.length === 1 ? ' role' : ' roles');
    $('team-count-add').max = saved.max_agents - roster.length - otherAgents.length;
    $('team-roster').replaceChildren(...roster.map(agent => {
      const row = button('', 'team-agent', () => {
        active = agent;
        renderRoster();
        renderAgent();
        $('team-agent-name').focus();
      });
      row.setAttribute('aria-pressed', String(agent === active));
      row.append(node('strong', '', agent.name), node('span', 'muted',
        agent.backend === 'claude-sdk' ? 'Claude' : BACKENDS[agent.backend]));
      return row;
    }));
  }

  function renderAgent() {
    $('team-editor').hidden = !active;
    $('team-no-agent').hidden = !!active;
    controls();
    if (!active) return;
    $('team-agent-name').value = active.name;
    $('team-agent-name').readOnly = saved.agents.some(agent => agent.name === active.name);
    for (const [id, field] of Object.entries(fields)) {
      $(id).value = field === 'write_scope' ? active[field].join(', ') : active[field] ?? '';
    }
    modelPicker('team-model', active.backend, active.model);
    const tools = Object.entries(saved.available_tools);
    $('team-tools').replaceChildren(...tools.map(([name, description]) => {
      const label = node('label'), checkbox = node('input');
      checkbox.type = 'checkbox';
      checkbox.checked = active.project_tools.includes(name);
      checkbox.addEventListener('change', () => {
        active.project_tools = checkbox.checked ? [...active.project_tools, name] : active.project_tools.filter(tool => tool !== name);
        updateCounts();
        changed();
      });
      label.append(checkbox, document.createTextNode(name + ' — ' + description));
      return label;
    }));
    if (!tools.length) $('team-tools').textContent = 'No project tools configured.';
    updateCounts();
    renderSkills();
    $('team-peers').replaceChildren(...roster.filter(agent => agent !== active).map(agent => {
      const label = node('label');
      const checkbox = node('input');
      checkbox.type = 'checkbox';
      checkbox.checked = active.peers.includes(agent.name);
      checkbox.addEventListener('change', () => {
        active.peers = checkbox.checked ? [...active.peers, agent.name] : active.peers.filter(name => name !== agent.name);
        changed();
      });
      label.append(checkbox, document.createTextNode(agent.name));
      return label;
    }));
  }

  function updateCounts() {
    $('team-skills-count').textContent = active.skills.length;
    $('team-tools-count').textContent = active.project_tools.length;
  }

  function renderSkills() {
    const query = $('team-skill-search').value.trim().toLowerCase();
    const matches = Object.entries(saved.available_skills)
      .filter(([name, description]) => (name + ' ' + description).toLowerCase().includes(query))
      .sort(([a], [b]) => Number(active.skills.includes(b)) - Number(active.skills.includes(a)));
    $('team-skills').replaceChildren(...matches.map(([name, description]) => {
      const label = node('label');
      const checkbox = node('input');
      checkbox.type = 'checkbox';
      checkbox.checked = active.skills.includes(name);
      checkbox.addEventListener('change', () => {
        active.skills = checkbox.checked ? [...active.skills, name] : active.skills.filter(skill => skill !== name);
        updateCounts();
        changed();
      });
      label.append(checkbox, document.createTextNode(name + ' — ' + description));
      return label;
    }));
    if (!matches.length) $('team-skills').textContent = 'No matching skills.';
  }
  $('team-skill-search').addEventListener('input', renderSkills);

  function renderRoles(leadName = lead.value, reviewerName = reviewer.value) {
    options(lead, [['', 'Choose lead'], ...roster.map(agent => [agent.name, agent.name])], leadName);
    const eligible = roster.filter(agent => agent.name !== lead.value && !agent.write_scope.length);
    options(reviewer, [['', 'No reviewer'], ...eligible.map(agent => [agent.name, agent.name])], reviewerName);
    const prerequisites = saved.workflows[workflow.value]?.prerequisites || [];
    const reserves = roster.filter(({name}) => name !== lead.value && name !== reviewer.value && !prerequisites.includes(name));
    reserveAgents = new Set(reserves.map(agent => agent.name).filter(name => reserveAgents.has(name)));
    $('team-reserve-options').hidden = !lead.value || !reserves.length;
    $('team-reserves').replaceChildren(...reserves.map(({name}) => {
      const label = node('label'), checkbox = node('input');
      checkbox.type = 'checkbox';
      checkbox.checked = reserveAgents.has(name);
      checkbox.addEventListener('change', () => {
        if (checkbox.checked) reserveAgents.add(name);
        else reserveAgents.delete(name);
        changed();
      });
      label.append(checkbox, document.createTextNode(name));
      return label;
    }));
  }

  function chooseWorkflow() {
    const spec = saved.workflows[workflow.value];
    $('team-workflow-new').hidden = !!spec;
    renderRoles(spec?.agent || spec?.worker || '', spec?.reviewer || '');
    controls();
  }

  function renderTrust() {
    const trust = saved?.trust;
    const panel = $('team-trust');
    panel.hidden = !trust || !trust.required || trust.trusted;
    if (!panel.hidden) $('team-trust-list').textContent = trust.description;
  }

  $('team-trust-approve').addEventListener('click', async () => {
    if (!saved?.trust) return;
    if (dirty) { toast('Save or discard your team changes before approving commands.'); return; }
    if (!window.confirm('Allow Glass to run the listed commands for this project?')) return;
    try {
      showTeam(await api('/api/team/trust', {sha256: saved.trust.sha256}), workflow.value);
      toast('Commands approved for this project.');
    } catch (error) { toast(error.message); }
  });

  function showTeam(result, name = '') {
    saved = result;
    renderTrust();

    const editable = Object.entries(saved.workflows).filter(([, spec]) => spec.type !== 'swarm');
    options(workflow, [['', 'Create workflow'], ...editable.map(([key]) => [key, key])], name);
    selectedWorkflow = workflow.value;
    if (state?.root && selectedWorkflow) localStorage.setItem('glass.workflow.' + state.root, selectedWorkflow);
    const spec = saved.workflows[selectedWorkflow];
    reserveAgents = new Set(spec?.reserve_agents);
    otherAgents = spec ? saved.agents.filter(agent => !spec.members.includes(agent.name)) : [];
    roster = structuredClone(saved.agents.filter(agent => !otherAgents.includes(agent)));
    active = roster.find(agent => agent.name === (spec?.worker || spec?.agent)) || roster[0];
    dirty = false;
    promptDraft = false;
    draftSummary.hidden = true;
    status.textContent = '';
    form.hidden = false;
    $('team-reload').hidden = false;
    chooseWorkflow();
    renderRoster();
    renderAgent();
  }

  async function loadTeam() {
    if (pending || (dirty && !window.confirm('Discard unsaved team changes?'))) return;
    pending = true;
    controls();
    status.textContent = 'Loading agent definitions…';
    try {
      const result = await api('/api/team');
      const last = workflow.value || (state?.root && localStorage.getItem('glass.workflow.' + state.root));
      const editable = Object.keys(result.workflows).filter(name => result.workflows[name].type !== 'swarm');
      showTeam(result, editable.includes(last) ? last : editable[0]);
      const current = await api('/api/team/draft');
      if (current && ['running', 'cancelling'].includes(current.status)) {
        await watchDraft(current);
      }
    } catch (error) {
      status.textContent = error.message;
      $('team-reload').hidden = false;
    } finally { pending = false; controls(); }
  }

  function addAgents(source) {
    const count = $('team-count-add').valueAsNumber;
    if (!Number.isInteger(count) || count < 1 || count + roster.length + otherAgents.length > saved.max_agents) {
      toast('Enter a count that keeps the roster within ' + saved.max_agents + ' agents.');
      return;
    }
    const template = source || {backend: 'claude-sdk', model: null, instructions: '', write_scope: [], peers: [], skills: [], project_tools: []};
    let index = 1;
    for (let added = 0; added < count; added++) {
      while ([...otherAgents, ...roster].some(agent => agent.name === 'agent-' + index)) index++;
      const agent = {...structuredClone(template), name: 'agent-' + index++};
      roster.push(agent);
      if (added === 0) active = agent;
    }
    changed();
    renderRoster();
    renderRoles(lead.value || active.name);
    renderAgent();
    $('team-agent-name').focus();
  }

  document.querySelector('[data-view="teams"]').addEventListener('click', () => { if (!saved) loadTeam(); });
  $('team-reload').addEventListener('click', loadTeam);
  $('team-add').addEventListener('click', () => addAgents());
  $('team-copy').addEventListener('click', () => addAgents(active));
  $('team-remove').addEventListener('click', () => {
    roster = roster.filter(agent => agent !== active);
    for (const agent of roster) agent.peers = agent.peers.filter(name => name !== active.name);
    active = roster[0];
    changed();
    renderRoster();
    renderRoles();
    renderAgent();
  });

  $('team-agent-name').addEventListener('change', e => {
    const previous = active.name;
    const name = e.target.value.trim();
    if (!/^[a-zA-Z][a-zA-Z0-9_-]{0,39}$/.test(name) || name === 'controller' ||
        [...otherAgents, ...roster].some(agent => agent !== active && agent.name === name)) {
      toast('Choose a unique agent name beginning with a letter.');
      e.target.value = previous;
      return;
    }
    const renamed = value => value === previous ? name : value;
    active.name = name;
    for (const agent of roster) agent.peers = agent.peers.map(renamed);
    reserveAgents = new Set([...reserveAgents].map(renamed));
    changed();
    renderRoster();
    renderRoles(renamed(lead.value), renamed(reviewer.value));
  });
  for (const [id, field] of Object.entries(fields)) {
    $(id).addEventListener('input', e => {
      const value = e.target.value;
      if (field === 'write_scope') active[field] = value.split(',').map(path => path.trim()).filter(Boolean);
      else if (field === 'model') active[field] = value.trim() || null;
      else active[field] = value;
      if (field === 'backend') {
        active.model = null;
        modelPicker('team-model', active.backend);
        renderRoster();
      }
      if (field === 'write_scope') renderRoles();
      changed();
    });
  }
  workflow.addEventListener('change', () => {
    if (dirty && !window.confirm('Discard unsaved team changes?')) { workflow.value = selectedWorkflow; return; }
    showTeam(saved, workflow.value);
  });
  lead.addEventListener('change', () => { renderRoles(); changed(); });
  reviewer.addEventListener('change', () => { renderRoles(); changed(); });
  $('team-workflow-name').addEventListener('input', changed);

  function showDraftProgress(draft) {
    const provider = draft.provider === 'claude-sdk' ? 'Claude' : BACKENDS[draft.provider] || 'Planner';
    const stages = {starting: 'Starting ' + provider, drafting: provider + ' is drafting roles and communication links',
      validating: 'Checking team configuration'};
    const outcomes = {completed: 'Team proposal ready', failed: 'Draft failed', cancelled: 'Draft cancelled',
      cancelling: 'Stopping ' + provider};
    $('team-progress').hidden = false;
    $('team-progress-stage').textContent = outcomes[draft.status] || stages[draft.stage];
    const minutes = Math.floor(draft.elapsed_seconds / 60);
    const seconds = String(draft.elapsed_seconds % 60).padStart(2, '0');
    $('team-progress-time').textContent = minutes + ':' + seconds;
    const active = ['running', 'cancelling'].includes(draft.status);
    $('team-progress-bar').hidden = !active;
    $('team-draft-cancel').hidden = draft.status !== 'running';
    const idle = draft.seconds_since_activity ?? draft.elapsed_seconds;
    const waiting = draft.seconds_since_activity === null ? 'Waiting for the first ' + provider + ' event.'
      : 'Last ' + provider + ' output ' + draft.seconds_since_activity + 's ago.';
    const quiet = idle >= 30 ? ' You can keep waiting or cancel.' : '';
    $('team-progress-activity').textContent = draft.error || (active && draft.stage !== 'validating' ? waiting + quiet : '');
  }

  function applyDraft(result) {
    if (result.revision !== saved.revision) throw new Error('Agent definitions changed. Reload Teams before drafting.');
    if (saved.agents.length + result.agents.length > saved.max_agents) throw new Error('The draft would exceed the roster limit.');
    otherAgents = saved.agents;
    roster = result.agents;
    reserveAgents = new Set();
    active = roster.find(agent => agent.name === result.workflow.lead);
    workflow.value = '';
    selectedWorkflow = '';
    $('team-workflow-new').hidden = false;
    $('team-workflow-name').value = result.workflow.name;
    renderRoles(result.workflow.lead, result.workflow.reviewer);
    changed();
    promptDraft = true;
    draftSummary.textContent = result.summary + ' Review the draft, then save it before launching.';
    draftSummary.hidden = false;
    renderRoster();
    if (matchMedia('(prefers-reduced-motion: no-preference)').matches) {
      [...$('team-roster').children].slice(0, 12).forEach((row, i) =>
        row.animate([{opacity: 0, translate: '0 5px'}, {opacity: 1, translate: '0 0'}],
          {duration: 210, delay: i * 22, fill: 'backwards'}));
    }
    renderAgent();
  }

  async function watchDraft(draft) {
    const id = draft.id;
    watchingDraft = id;
    try {
      showDraftProgress(draft);
      let failures = 0;
      while (['running', 'cancelling'].includes(draft.status)) {
        await new Promise(resolve => setTimeout(resolve, 750));
        try {
          draft = await api('/api/team/draft');
          failures = 0;
        } catch (error) {
          failures++;
          $('team-progress-activity').textContent = 'Reconnecting to the dashboard…';
          if (failures >= 5) throw new Error('Could not check the draft. Reload saved team to reconnect.');
          continue;
        }
        if (draft?.id !== id) throw new Error('This draft is no longer available.');
        showDraftProgress(draft);
      }
      if (draft.status === 'completed') {
        if (!$('team-goal').value) $('team-goal').value = draft.goal;
        applyDraft(draft.result);
      } else {
        status.textContent = dirty ? 'Unsaved changes' : '';
      }
    } finally { watchingDraft = null; }
  }

  $('team-draft-cancel').addEventListener('click', async () => {
    if (!watchingDraft) return;
    try { showDraftProgress(await api('/api/team/draft/cancel', {id: watchingDraft})); }
    catch (error) { toast(error.message); }
  });

  $('team-draft').addEventListener('click', async () => {
    if (pending) return;
    if (dirty && !promptDraft) {
      toast('Save or reload your manual edits before drafting a new team.');
      return;
    }
    const goal = $('team-goal').value.trim();
    if (!goal) {
      $('team-goal').focus();
      toast('Describe the task first.');
      return;
    }
    const backends = [...$('team-draft-backends').querySelectorAll('input:checked')].map(input => input.value);
    if (!backends.length) {
      toast('Select the runtimes the team can use.');
      return;
    }
    pending = true;
    controls();
    status.textContent = '';
    try {
      await watchDraft(await api('/api/team/draft', {
        goal, mode: $('team-draft-mode').value, provider: draftProvider.value, model: draftModel.value, backends,
      }));
    } catch (error) {
      status.textContent = dirty ? 'Unsaved changes' : '';
      $('team-progress').hidden = true;
      toast(error.message);
    }
    finally { pending = false; controls(); }
  });

  form.addEventListener('submit', async e => {
    e.preventDefault();
    if (pending) return;
    const missing = roster.find(agent => !agent.instructions.trim());
    if (missing) {
      active = missing;
      renderRoster();
      renderAgent();
      $('team-instructions').focus();
      toast('Add instructions for ' + missing.name + '.');
      return;
    }
    const name = workflow.value || $('team-workflow-name').value.trim();
    if (!workflow.value && Object.hasOwn(saved.workflows, name)) {
      toast('Choose a unique name or select the existing workflow.');
      return;
    }
    pending = true;
    controls();
    try {
      const result = await api('/api/team', {revision: saved.revision, agents: [...otherAgents, ...roster],
        workflow: {name, lead: lead.value, reviewer: reviewer.value, reserve_agents: [...reserveAgents]}});
      showTeam(result, name);
      toast('Team saved.');
      refresh();
    } catch (error) { toast(error.message); }
    finally { pending = false; controls(); }
  });

  $('team-run').addEventListener('click', async () => {
    if (dirty || pending || !workflow.value) return;
    const goal = $('team-goal').value.trim();
    if (!goal) {
      $('team-goal').focus();
      toast('Describe what the team should do.');
      return;
    }
    pending = true;
    controls();
    try {
      const job = await api('/api/team/launch', {revision: saved.revision, workflow: workflow.value, goal});
      selected = job.id;
      focus = null;
      $('team-goal').value = '';
      setView('agents');
      await refresh();
      toast('Team queued.');
    } catch (error) { toast(error.message); }
    finally { pending = false; controls(); }
  });
}
