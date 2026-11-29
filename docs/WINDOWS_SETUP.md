# Glass on Windows

## 1. Install once

1. Open the [Glass repository on GitHub](https://github.com/Ky13r13/glass-agents) and click **Code → Download ZIP**. Right-click the ZIP in File Explorer and choose **Extract All**. If someone sent you the Glass ZIP, start with **Extract All**.
2. Install the **Python Install Manager** from [Python for Windows](https://www.python.org/downloads/windows/).
3. Open the extracted folder containing `README.md` and `agentctl`. In File Explorer's address bar, type `powershell` and press **Enter**. Run these commands one at a time.

```powershell
py install 3.13
py -3.13 scripts\install_windows.py
```

The installer puts Glass and its managed-agent dependencies in your Windows user profile and adds `agentctl` to your user PATH. Close your terminal app and reopen it after installation. Run the installer again from the updated Glass folder when you update.

## 2. Open a project

In a new terminal, from any folder, run:

```powershell
agentctl dashboard
```

In the browser, click **Browse folders** and choose the folder containing your project. For a new project, create an empty folder in File Explorer first. You can also paste the folder's full path. Click **Open project** to initialize Glass there and open the workspace. Keep the terminal open while you use Glass. Press **Ctrl+C** to stop it.

If the browser doesn't open, open the single-use link printed in the terminal. To try Glass with synthetic activity and no AI account, run `agentctl dashboard --demo`.

## 3. Connect your AI and run a team

If Claude Code already works in your terminal, Glass can reuse its sign-in through the Claude Agent SDK. For Codex, follow the [Codex installation steps](https://github.com/openai/codex#quickstart), then run `codex login` in a fresh terminal. If Glass can't find Codex, run `(Get-Command codex.exe).Source` and paste that path into **Connections → Codex**.

Open **Teams** and describe your task. Under **Draft with**, choose **Claude Code** or **Codex**. Under **Runtimes the team can use**, select the tools you have. Click **Draft team**, review the proposal, then click **Save team** and **Launch team**. Choose **Start a new project** if the team should create the starting files.
