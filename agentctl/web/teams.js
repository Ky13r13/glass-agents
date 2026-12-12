'use strict';

{
  const fields = {
    'team-backend': 'backend', 'team-model': 'model', 'team-instructions': 'instructions', 'team-scope': 'write_scope'
  };
  let saved, roster = [], active, dirty = false, pending = false, promptDraft = false;
  const form = $('team-form');
  const workflow = $('team-workflow');
  const lead = $('team-lead');
  const planner = $('team-planner');
  const reviewer = $('team-reviewer');
  const status = $('team-status');
  const draftSummary = $('team-draft-summary');
  const draftProvider = $('team-draft-provider');
  const draftModel = $('team-draft-model');
  const draftModels = new Map();
  const library = '@agents';
  const agentFields = ['backend', 'model', 'instructions', 'write_scope', 'skills', 'tool_transport'];
  const importFile = $('team-import-file');
  const runtimes = [...$('team-draft-backends').querySelectorAll('input')];
  let otherAgents = [], selectedWorkflow = '';
  let reserveAgents = new Set(), excludedAgents = new Set();
  let watchingDraft = null;
  let previousProvider = draftProvider.value;
  draftModel.addEventListener('input', () => draftModels.set(draftProvider.value, draftModel.value));
  draftProvider.addEventListener('change', () => {
    const checked = runtimes.filter(input => input.checked);
    if (checked.length === 1 && checked[0].value === previousProvider) {
      for (const input of runtimes) input.checked = input.value === draftProvider.value;
    }
    previousProvider = draftProvider.value;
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
    $('team-run').disabled = dirty || !saved?.workflows[workflow.value] || pending;
    const full = !saved || roster.length + otherAgents.length >= saved.max_agents;
    $('team-copy').disabled = !active || full;
    $('team-add').disabled = $('team-import').disabled = full;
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
    $('team-existing-field').hidden = workflow.value === library || !otherAgents.length;
    options($('team-existing'), [['', 'Choose an agent'], ...otherAgents.map(agent => [agent.name, agent.name])], '');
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
    $('team-remove').hidden = workflow.value === library;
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

  let skillLimit = 20;
  function renderSkills() {
    const query = $('team-skill-search').value.trim().toLowerCase();
    const words = query.split(/\s+/).filter(Boolean);
    const assignedOnly = $('team-skills-assigned').checked;
    const matches = Object.entries(saved.available_skills).filter(([name, description]) =>
      (!assignedOnly || active.skills.includes(name)) && words.every(word =>
        (name + ' ' + description).toLowerCase().includes(word)));
    const rank = name => (name === query ? 4 : 0) + (query && name.includes(query) ? 2 : 0) + Number(active.skills.includes(name));
    matches.sort(([a], [b]) => rank(b) - rank(a) || a.localeCompare(b));
    $('skill-results').textContent = Math.min(matches.length, skillLimit) + ' of ' + matches.length + ' skills';
    $('skill-more').hidden = matches.length <= skillLimit;
    $('team-skills').replaceChildren(...matches.slice(0, skillLimit).map(([name, description]) => {
      const label = node('label');
      const checkbox = node('input');
      checkbox.type = 'checkbox';
      checkbox.checked = active.skills.includes(name);
      checkbox.addEventListener('change', () => {
        active.skills = checkbox.checked ? [...active.skills, name] : active.skills.filter(skill => skill !== name);
        updateCounts();
        changed();
        if (assignedOnly) renderSkills();
      });
      label.append(checkbox, document.createTextNode(name + ' — ' + description));
      const row = node('div', 'skill-row');
      const preview = button('Preview', 'button secondary small', async () => {
        try {
          const result = await api('/api/skill?name=' + encodeURIComponent(name));
          showText(name, result.text);
        } catch (error) { toast(error.message); }
      });
      preview.setAttribute('aria-label', 'Preview ' + name);
      row.append(label, preview);
      return row;
    }));
    if (!matches.length) $('team-skills').textContent = 'No matching skills.';
  }
  for (const id of ['team-skill-search', 'team-skills-assigned']) {
    $(id).addEventListener('input', () => { skillLimit = 20; renderSkills(); });
  }
  $('skill-more').addEventListener('click', () => { skillLimit += 20; renderSkills(); });

  function renderRoles(leadName = lead.value, reviewerName = reviewer.value, plannerName = planner.value) {
    options(lead, [['', 'Choose lead'], ...roster.map(agent => [agent.name, agent.name])], leadName);
    const eligible = roster.filter(agent => agent.name !== lead.value && !agent.write_scope.length);
    options(reviewer, [['', 'No reviewer'], ...eligible.map(agent => [agent.name, agent.name])], reviewerName);
    const prerequisites = saved.workflows[workflow.value]?.prerequisites || [];
    options(planner, [['', 'Skip planning'], ...roster.filter(a => ['claude-sdk', 'codex'].includes(a.backend) && !prerequisites.includes(a.name)).map(a => [a.name, a.name])], plannerName);
    const reserves = roster.filter(({name}) => name !== lead.value && name !== reviewer.value && name !== planner.value && !prerequisites.includes(name));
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
    $('team-workflow-new').hidden = !!workflow.value;
    renderRoles(spec?.agent || spec?.worker || '', spec?.reviewer || '', spec?.planner || '');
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
    options(workflow, [['', 'New team'], ...editable.map(([key]) => [key, key]), [library, 'Agent library']], name);
    selectedWorkflow = workflow.value;
    if (state?.root && selectedWorkflow) localStorage.setItem('glass.workflow.' + state.root, selectedWorkflow);
    const spec = saved.workflows[selectedWorkflow];
    const inLibrary = selectedWorkflow === library;
    $('team-task').hidden = $('team-roles').hidden = inLibrary;
    $('team-edit-title').textContent = inLibrary ? 'Project agents' : 'Edit team';
    $('team-edit').open = !spec;
    $('team-save').textContent = inLibrary ? 'Save agents' : 'Save team';
    $('team-draft-options').open = !selectedWorkflow;
    reserveAgents = new Set(spec?.reserve_agents);
    excludedAgents = new Set(spec?.excluded_agents);
    otherAgents = inLibrary ? [] : saved.agents.filter(agent => !spec?.members.includes(agent.name));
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
      showTeam(result, last === library || editable.includes(last) ? last : editable[0]);
      const current = await api('/api/team/draft');
      if (current && ['running', 'cancelling'].includes(current.status)) {
        await watchDraft(current);
      }
    } catch (error) {
      status.textContent = error.message;
      $('team-reload').hidden = false;
    } finally { pending = false; controls(); }
  }

  function addAgent(source, base = 'agent') {
    if (roster.length + otherAgents.length >= saved.max_agents) {
      toast('The project has reached its limit of ' + saved.max_agents + ' agents.');
      return;
    }
    const template = source || {backend: 'claude-sdk', model: null, instructions: '', write_scope: [], peers: [], skills: [], project_tools: []};
    const names = new Set([...otherAgents, ...roster].map(agent => agent.name));
    let name = base;
    for (let index = 2; names.has(name); index++) {
      const suffix = '-' + index;
      name = base.slice(0, 40 - suffix.length) + suffix;
    }
    includeAgent({...structuredClone(template), name});
  }

  function includeAgent(agent) {
    active = agent;
    roster.push(agent);
    excludedAgents.delete(agent.name);
    changed();
    renderRoster();
    renderRoles(lead.value || active.name);
    renderAgent();
    $('team-agent-name').focus();
  }

  document.querySelector('[data-view="teams"]').addEventListener('click', () => { if (!saved) loadTeam(); });
  $('team-reload').addEventListener('click', loadTeam);
  $('team-add').addEventListener('click', () => addAgent());
  $('team-copy').addEventListener('click', () => addAgent(active, active.name));
  $('team-existing').addEventListener('change', event => {
    const agent = otherAgents.find(item => item.name === event.target.value);
    if (!agent) return;
    otherAgents = otherAgents.filter(item => item !== agent);
    includeAgent(structuredClone(agent));
    if (lead.value !== agent.name && !roster.some(item => item.peers.includes(agent.name))) {
      toast('Assign a role or connect this agent to a teammate before saving.');
    }
  });
  $('team-import').addEventListener('click', () => importFile.click());
  importFile.addEventListener('change', async () => {
    const file = importFile.files[0];
    importFile.value = '';
    if (!file || pending) return;
    pending = true;
    controls();
    try {
      if (file.size > 65536) throw new Error('Choose a Glass agent JSON file under 64 KiB.');
      const portable = await api('/api/team/agent-file', JSON.parse(await file.text()));
      addAgent({...portable.agent, peers: [], project_tools: []}, portable.name);
      toast('Review the imported instructions and write access, then save.');
    } catch (error) { toast(error.message); }
    finally {
      pending = false;
      controls();
      $('team-agent-name').focus();
    }
  });
  $('team-export').addEventListener('click', async () => {
    const agent = Object.fromEntries(agentFields.filter(field => active[field] !== undefined)
      .map(field => [field, active[field]]));
    try {
      const portable = await api('/api/team/agent-file', {version: 1, name: active.name, agent});
      const url = URL.createObjectURL(new Blob([JSON.stringify(portable, null, 2) + '\n'], {type: 'application/json'}));
      const link = node('a');
      link.href = url;
      link.download = portable.name + '.glass-agent.json';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) { toast(error.message); }
  });
  $('team-remove').addEventListener('click', () => {
    const original = saved.agents.find(agent => agent.name === active.name);
    roster = roster.filter(agent => agent !== active);
    if (original) {
      otherAgents.push(original);
      excludedAgents.add(original.name);
    } else {
      for (const agent of roster) agent.peers = agent.peers.filter(name => name !== active.name);
    }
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
    renderRoles(renamed(lead.value), renamed(reviewer.value), renamed(planner.value));
  });
  for (const [id, field] of Object.entries(fields)) {
    $(id).addEventListener('input', e => {
      const value = e.target.value;
      if (field === 'write_scope') active[field] = value.split(',').map(path => path.trim()).filter(Boolean);
      else if (field === 'model') active[field] = value.trim() || null;
      else active[field] = value;
      if (field === 'backend') {
        active.model = null;
        active.tool_transport = 'auto';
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
  planner.addEventListener('change', () => { renderRoles(); changed(); });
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
    excludedAgents = new Set();
    active = roster.find(agent => agent.name === result.workflow.lead);
    workflow.value = '';
    selectedWorkflow = '';
    $('team-edit').open = true;
    $('team-edit-title').textContent = 'Edit team';
    $('team-workflow-new').hidden = false;
    $('team-workflow-name').value = result.workflow.name;
    renderRoles(result.workflow.lead, result.workflow.reviewer, result.workflow.lead);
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
    const inLibrary = workflow.value === library;
    const name = workflow.value || $('team-workflow-name').value.trim();
    if (!workflow.value && Object.hasOwn(saved.workflows, name)) {
      toast('Choose a unique name or select the existing workflow.');
      return;
    }
    if (!inLibrary && !lead.value) {
      lead.focus();
      toast('Choose a lead agent for this team.');
      return;
    }
    pending = true;
    controls();
    try {
      const result = await api('/api/team', {revision: saved.revision, agents: roster,
        workflow: inLibrary ? null : {name, lead: lead.value, reviewer: reviewer.value, planner: planner.value,
          reserve_agents: [...reserveAgents], excluded_agents: [...excludedAgents]}});
      const preserved = active?.name;
      showTeam(result, name);
      if (inLibrary && preserved) {
        active = roster.find(agent => agent.name === preserved);
        renderRoster();
        renderAgent();
      }
      toast(inLibrary ? 'Agents saved.' : 'Team saved.');
      refresh();
    } catch (error) { toast(error.message); }
    finally { pending = false; controls(); }
  });

  const swarmWorkflow = $('swarm-workflow');
  function showSwarmSettings() {
    const spec = saved?.workflows[swarmWorkflow.value];
    $('swarm-settings').textContent = spec ?
      spec.candidates.join(', ') + ' · Critics: ' + spec.critics.join(', ') +
      ' · Up to ' + spec.max_rounds + ' rounds · ' +
      (spec.apply_winner ? 'Applies the winner automatically' : 'Manual patch application') : '';
  }
  swarmWorkflow.addEventListener('change', showSwarmSettings);
  let previewedExample;
  function refreshSwarmChoices(selectedName) {
    const names = Object.keys(saved.workflows).filter(name => saved.workflows[name].type === 'swarm');
    swarmWorkflow.replaceChildren(...names.map(name => new Option(name, name)));
    if (selectedName) swarmWorkflow.value = selectedName;
    $('swarm-empty').hidden = !!names.length;
    $('swarm-preview').hidden = true;
    $('swarm-example').disabled = state.demo;
    $('swarm-submit').disabled = !names.length || state.demo;
    showSwarmSettings();
  }
  $('open-swarm').addEventListener('click', () => {
    if (!saved || dirty || pending) { toast('Load the team and finish any pending edits first.'); return; }
    refreshSwarmChoices();
    $('swarm-goal').value = '';
    $('swarm-dialog').showModal();
  });
  $('swarm-example').addEventListener('click', async () => {
    const button = $('swarm-example');
    button.disabled = true;
    $('swarm-preview').hidden = true;
    try {
      const example = await api('/api/swarm/example');
      const [name, spec] = Object.entries(example.workflows)[0];
      const details = $('swarm-preview-details');
      details.replaceChildren();
      infoRow(details, 'Workflow', name);
      for (const role of [...spec.candidates, ...spec.critics]) {
        const agent = example.agents[role];
        const kind = spec.critics.includes(role) ? 'Critic' : 'Candidate';
        infoRow(details, kind, role + ' · ' + agent.backend + ' · ' + (agent.write_scope.join(', ') || 'Read-only'));
      }
      const checks = Object.entries(example.checks).map(([key, argv]) => key + ' · ' + JSON.stringify(argv));
      infoRow(details, 'Required checks', checks.join(' / ') || 'None configured');
      infoRow(details, 'Maximum rounds', String(spec.max_rounds));
      infoRow(details, 'Winner patch', spec.apply_winner ? 'Applied automatically' : 'Manual application');
      previewedExample = {name, revision: example.revision};
      $('swarm-preview').hidden = false;
    } catch (error) { toast(error.message); }
    finally { button.disabled = false; }
  });
  $('swarm-example-save').addEventListener('click', async () => {
    const button = $('swarm-example-save');
    button.disabled = true;
    try {
      const result = await api('/api/swarm/example', {revision: previewedExample.revision});
      showTeam(result, workflow.value);
      refreshSwarmChoices(previewedExample.name);
      toast('Swarm configuration saved.');
    } catch (error) { toast(error.message); }
    finally { button.disabled = false; }
  });
  async function launchSavedWorkflow(swarm) {
    const goalField = $(swarm ? 'swarm-goal' : 'team-goal');
    const name = swarm ? swarmWorkflow.value : workflow.value;
    if (dirty || pending || !name) return;
    const goal = goalField.value.trim();
    if (!goal) {
      goalField.focus();
      toast('Describe the goal for this run.');
      return;
    }
    pending = true;
    controls();
    $('swarm-submit').disabled = true;
    try {
      const job = await reviewedRequest(swarm ? '/api/swarm' : '/api/team/launch',
        {revision: saved.revision, workflow: name, goal});
      if (!job) return;
      if (swarm) $('swarm-dialog').close();
      selected = job.id;
      focus = null;
      goalField.value = '';
      setView('agents');
      await refresh();
      toast(swarm ? 'Swarm queued.' : 'Team queued.');
    } catch (error) { toast(error.message); }
    finally { pending = false; controls(); $('swarm-submit').disabled = false; }
  }
  $('team-run').addEventListener('click', () => launchSavedWorkflow(false));
  $('swarm-form').addEventListener('submit', event => {
    event.preventDefault();
    return launchSavedWorkflow(true);
  });
}
