const form = document.getElementById('project-form');
const folder = document.getElementById('project-folder');
const browse = document.getElementById('browse');
const openProject = document.getElementById('open');
const projectStatus = document.getElementById('project-status');
const token = document.querySelector('meta[name="agentctl-token"]').content;
let choosing = false;
let opening = false;

async function projectRequest(action, path) {
  const response = await fetch('/api/project/' + action, {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Agentctl-Token': token},
    body: JSON.stringify({folder: path}),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

browse.addEventListener('click', async () => {
  if (choosing || opening) return;
  const originalPath = folder.value;
  choosing = browse.disabled = true;
  projectStatus.textContent = 'Choose a folder in the Windows dialog or paste its path here.';
  try {
    const result = await projectRequest('browse', originalPath);
    if (!opening) {
      if (result.folder && folder.value === originalPath) folder.value = result.folder;
      projectStatus.textContent = '';
    }
  } catch (error) {
    if (!opening) projectStatus.textContent = error.message;
  } finally {
    choosing = false;
    browse.disabled = opening;
    if (!opening && document.activeElement === document.body) (folder.value ? openProject : browse).focus();
  }
});

form.addEventListener('submit', async event => {
  event.preventDefault();
  if (opening) return;
  opening = browse.disabled = openProject.disabled = true;
  projectStatus.textContent = 'Opening your project…';
  try {
    await projectRequest('open', folder.value);
    window.location.reload();
  } catch (error) {
    projectStatus.textContent = error.message;
    opening = openProject.disabled = false;
    browse.disabled = choosing;
  }
});
