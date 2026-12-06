# Glass on Windows

## 1. Install once

1. Open the [Glass repository on GitHub](https://github.com/Ky13r13/glass-agents) and click **Code → Download ZIP**. Right-click the ZIP in File Explorer and choose **Extract All**. If someone sent you the Glass ZIP, start with **Extract All**.
2. Install the **Python Install Manager** from [Python for Windows](https://www.python.org/downloads/windows/).
3. Double-click **Install Glass.cmd** in the extracted folder. The installer adds **Glass** to the Start menu and installs its managed-agent dependencies in your Windows user profile. Run it again from the updated Glass folder when you update.

## 2. Open a project

Open **Glass** from the Start menu. In the browser, click **Browse folders** and choose the folder containing your project. For a new project, create an empty folder in File Explorer first. You can also paste the folder's full path. Click **Open project** to initialize Glass there and open the workspace. The Start menu shortcut opens a console. Keep it open while you use the dashboard, and press **Ctrl+C** there to stop it.

If the browser doesn't open, open the single-use link printed in the terminal. To try Glass with synthetic activity and no AI account, run `agentctl dashboard --demo`.

## 3. Connect your AI and run a team

If Claude Code already works in your terminal, Glass can reuse its sign-in through the Claude Agent SDK. For Codex, follow the [Codex installation steps](https://github.com/openai/codex#quickstart), then run `codex login` in a fresh terminal. If Glass can't find Codex, run `(Get-Command codex.exe).Source` and paste that path into **Connections → Codex**.

Open **Teams**, select a saved team, and enter a task. For a first team, use **Draft a new team** and choose the runtime you have. Choose **Start a new project** if the team should create the starting files. Review the proposal in **Edit team**, then click **Save team** and **Launch team**. Glass handles project initialization when you open the folder.

Use **Agent library** in the team selector to save an agent on its own. **Export agent** and **Import agent** let you copy a definition between projects.

## Recurring tasks

Use Windows Task Scheduler to run `agentctl -C PROJECT agents ask AGENT "TASK"`. Manage earlier Glass registrations named `Glass-<id>` in Task Scheduler.
