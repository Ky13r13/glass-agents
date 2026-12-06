# Reusable workflow agents (0.2.0)

These built-in workflows use the managed agent controller. The controller runs the read-only prerequisites in order, then passes their findings to the lead. A failed prerequisite stops the workflow. Writing workflows also run a separate reviewer after the lead.

The code and release reviews check the normal entry point, unnecessary layers, and whether changed tests are discovered and catch distinct regressions. Review findings include the smallest fix and a way to check it.

```bash
agentctl workflow list
agentctl workflow run bugfix --goal "Fix CSV quoting; preserve existing output columns" --dry-run
agentctl workflow run bugfix --goal "Fix CSV quoting; preserve existing output columns"
```

Listing, exporting, and previewing workflows work on a fresh folder without creating project state or contacting a model. A real run initializes the project as needed. Use `agentctl init` if you want to create and review the project scaffolding first. Each stage consumes its own model context.

| Workflow | Sequence | Output |
|---|---|---|
| `bugfix` | Diagnose → implement → review | Focused fix and evidence-backed findings. |
| `code-review` | Review | Read-only actionable findings. |
| `tests` | Test plan → build tests → review | Regression/edge-case tests and their observed results. |
| `docs` | Audit docs → write docs → review | Documentation grounded in source. |
| `release-check` | Test-plan → doc-audit → review | Readiness assessment. |

Role contracts and their execution order live in `agentctl/workflows.py`. Writers on the same checkout run exclusively.

## Common commands

```bash
agentctl workflow run code-review --goal "Review the CSV import code for data loss and edge cases"
agentctl workflow run tests --goal "Add regression tests for malformed CSV rows" --write-scope 'tests/**'
agentctl workflow run docs --goal "Correct setup commands in README.md" --write-scope README.md
agentctl workflow run release-check --goal "Assess whether version 1.2 is ready for human release review"
```

The testing workflow assumes the requested behavior already exists or its expected behavior is specified. A read-only review may be unable to run tests that require writing caches/build artifacts. It must report that limitation; run the actual build/test command through `agentctl verify` as appropriate.

Optional domain workflows and their usage instructions live in [presets/](../presets/README.md).

## Export and customize

```bash
agentctl workflow export bugfix > bugfix-agents.json
# Edit the exported roles and workflow, then validate and run:
agentctl agents validate --config bugfix-agents.json
agentctl agents run "Fix CSV quoting" \
  --config bugfix-agents.json --workflow bugfix
```

`--include` and `--write-scope` are repeatable. Scopes are post-run audits of scanned files, not independent filesystem sandboxes. A file created above the scan size limit or in an excluded directory is outside this audit's coverage. The Codex sandbox is still the execution boundary.

Use `--backend` to select the template runtime and `--model` to override models within that runtime. With OpenCode, writing roles use OpenCode and read-only roles use Codex's configured model. Export and edit the configuration to assign different backends or models to individual roles.

## Execution versus acceptance

All workflows require human review. Feedback workflows record a structured reviewer decision of accept, revise, or reject. Acceptance is advisory. Read the reviewer findings and check the recorded evidence before delivering anything.

Role prompts prohibit customer contact, publishing, deployment, purchases, charging and remote account changes. These are behavioral instructions, not a technical guarantee about every connected tool. The package has no automated customer-delivery or payment step. Keep external credentials/tools limited to the permissions the job actually needs.

For routine scheduling, see [AUTOMATION_AND_REVENUE.md](AUTOMATION_AND_REVENUE.md) and the optional systemd example files. Nothing is scheduled merely by installing this package.
