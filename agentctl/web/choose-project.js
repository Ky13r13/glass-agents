'use strict';

const form = document.getElementById('project-form');
const folder = document.getElementById('project-folder');
const browse = document.getElementById('browse');
const open = document.getElementById('open');
const status = document.getElementById('project-status');
const token = document.querySelector('meta[name="agentctl-token"]').content;

async function projectRequest(action, message, onSuccess) {
  browse.disabled = open.disabled = folder.disabled = true;
  status.textContent = message;
  try {
    const response = await fetch('/api/project/' + action, {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Agentctl-Token': token},
      body: JSON.stringify({folder: folder.value}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    status.textContent = '';
    onSuccess(result);
  } catch (error) {
    status.textContent = error.message;
  } finally {
    browse.disabled = open.disabled = folder.disabled = false;
  }
}

browse.addEventListener('click', async () => {
  await projectRequest('browse', 'Choose a folder in the Windows dialog.', result => {
    if (result.folder) folder.value = result.folder;
  });
  (folder.value ? open : browse).focus();
});

form.addEventListener('submit', event => {
  event.preventDefault();
  if (!open.disabled) {
    projectRequest('open', 'Opening your project…', () => window.location.reload());
  }
});
