# Run Glass on a Mac

Start in the Glass source folder in Terminal. Run `python3 --version` and check for Python 3.11 or newer. If needed, install [Python for macOS](https://www.python.org/downloads/macos/) and reopen Terminal. The same commands work on Apple silicon and Intel.

## Try the dashboard

1. Run `bash "Open Glass.command" --demo`. This uses a temporary project with scripted activity and needs no model account.
2. Open **Runs** in the browser. If the browser stays closed, copy the full single-use link printed in Terminal. Keep the link private.
3. Press **Control+C** in Terminal to stop Glass.

## Open a project

1. Double-click **Open Glass.command** in Finder or run `bash "Open Glass.command"` in Terminal. Keep Terminal open while using Glass.
2. Click **Browse folders** and select your project. You can also paste its absolute path, such as `/Users/me/Documents/My Project`.
3. Click **Open project**. Glass creates project state under `.agentctl/` and preserves existing project instructions.

The launcher uses the checkout's `.venv/bin/python` when present, otherwise `python3` on PATH. To bypass the folder picker, use `python3 -m agentctl -C "$HOME/Documents/My Project" dashboard` from the Glass folder. If the default port is busy, Glass prints a link with the selected port.

## Install for managed teams

Use an isolated environment in this checkout. This downloads the optional dependencies without changing your system Python or other projects.

On Intel Macs, pip may build the `cryptography` dependency from source. If it asks for a compiler, Rust or OpenSSL, follow the [macOS build instructions](https://cryptography.io/en/latest/installation/#building-cryptography-on-macos) and retry the pip command. The dashboard launcher alone needs only Python.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install '.[agents]'
agentctl agents demo
agentctl dashboard
```

The [feedback demo](QUICKSTART.md) should run two iterations using local fixtures. Activate the environment in each new terminal where you want the installed `agentctl` command. For updates, rerun the pip command after pulling changes and restart Glass. The Finder launcher picks up the checkout's environment automatically.

For a standalone core command without managed dependencies, use [the shell installer](CLI_GUIDE.md#install). The launcher's default location is `~/.local/bin/agentctl`. The installer prints the PATH adjustment if needed.

## Connect a runtime

- Install and sign in to the provider CLI separately. If **Connections** cannot find Codex, run `command -v codex` in the terminal where it works and save the absolute executable path. **Check CLI** checks discovery and version.
- Run `agentctl doctor` to inspect hardware and Ollama availability. Apple silicon uses shared memory. The hardware report does not establish where inference runs. Glass's live process socket sampling is Linux-only.
- Isolated proposals require a local Linux Docker engine. For Docker Desktop, Glass checks the [per-user socket](https://docs.docker.com/desktop/setup/install/mac-permission-requirements/) at `~/.docker/run/docker.sock` first, then the system socket at `/var/run/docker.sock`. The [Docker checks guide](REFERENCE.md#run-a-disposable-docker-check) describes the image and resource requirements.

## Storage and removal

**History → Manage logs** opens the run folder in Finder. Settings and approvals default to `~/.config/glass/`. Keep confidential projects outside synced folders. See [storage and access](SAFETY_AND_STORAGE.md).

Stop a source launch with **Control+C**. For a pip install, activate the environment and run `python -m pip uninstall agentctl-workspace`. For the standalone or linked shell installer, use **Connections → Storage → Uninstall Glass** to remove the launcher. These steps leave project history and user settings in place.
