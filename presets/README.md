# Workflow presets

Each JSON file defines a team and a named workflow for one task. Choose a preset and copy it into the project where the agents will run. From that project:

```bash
mkdir -p presets
cp /path/to/glass-agents/presets/client-report.json presets/
agentctl agents validate --config presets/client-report.json
agentctl agents run "Prepare the weekly report using inputs/brief.md" \
  --config presets/client-report.json --workflow client-report --include inputs/brief.md
```

| Preset | Output |
|---|---|
| backtest-research | A bounded experiment using your existing backtester and evaluation protocol |
| bom-audit | A report of part, quantity, revision, and unit discrepancies |
| client-report | A draft report with reconciled figures and source references |
| quote-draft | A draft scope and estimate using your rates and assumptions |

Each supplied writer has the scope `deliverables/<preset>/{run_id}/**`. During preparation Glass fills in the run ID in the scope and the team’s instructions, then saves that configuration with the run. The write audit flags edits to earlier runs’ deliverables. If you copied a previous preset, copy the new version or add `{run_id}` to the output paths and the writer’s scope in your copy.

To add a preset, create `presets/<name>.json` using the same agent configuration format, give the workflow the matching name, and validate it with the command above.
