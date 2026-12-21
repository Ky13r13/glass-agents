# Check agent output with Rattle

```bash
agentctl verify --rattle RUN_ID
```

This runs [Rattle](https://github.com/anthropics/rattle)'s proof checker on the `.rt` files a run changed. Glass records the result as check evidence. Agents can still write C, Python or any other language. Rattle covers only `.rt` files. Glass lists every other changed file as not covered by Rattle, and those files can still fail other checks.

## What Rattle adds

Rattle is a Rust-like language with `requires` and `ensures` contracts. Its compiler fails the build unless it can prove each function meets its contract. Ordinary tests check sample inputs. Rattle checks the contract for every input.

A passing Rattle check shows only that the proofs passed against the contracts in the source. It does not show that those contracts match your task. Glass reports it in those terms. Read the contracts the agent wrote or changed, just as you would read its tests.

## Set up once

1. Build the Rattle compiler from its repository by [following its build instructions](https://github.com/anthropics/rattle/blob/main/rattle/README.md#building-from-source). This needs x86-64 Linux, 32 GiB of memory and several hours.
2. Make your project a Bazel module that depends on Rattle. See Rattle's `rattle/tests/outside` example.
3. Put `bazel` (Bazelisk) on `PATH`.
4. Optional: give your agents Rattle's `skills/rattle` and `skills/antt` folders so they can write contracts and proofs.

## Check a run

1. Run the task: `agentctl start "Add a bounds-checked parser in parser.rt"`.
2. Check it with Rattle: `agentctl verify --rattle RUN_ID`. By default this runs `bazel build //...` in the project root.
3. To check a single target, pass your own command: `agentctl verify --rattle RUN_ID -- bazel test //parser:parser_test`.
4. Run your usual checks for any other languages, for example `agentctl verify RUN_ID -- make test`.
5. Read the handoff with `agentctl status RUN_ID`, or open `.agentctl/HANDOFF.md`.

Glass records the following fields on each Rattle check:

| Field | Meaning |
| --- | --- |
| `verifier` | `"rattle"` |
| `rattle_checked` | `.rt` files added or changed since the run started |
| `not_covered_by_rattle` | Every other added or changed file. Check these with other tools. |
| `proof_scope_changed` | Changed `BUILD`, `BUILD.bazel`, `MODULE.bazel`, `WORKSPACE`, `.bazelrc` or `.bzl` files |

## Rules Glass enforces

- **No `.rt` changes, no Rattle check.** Glass refuses to record a Rattle pass that checked nothing. Use plain `agentctl verify` instead.
- **Proof-skipping builds are refused.** Glass rejects commands that contain `--unproved`, `--define checked=take` or `--output_groups=code`, because those builds skip or import proofs.
- **Build-file changes are flagged.** An agent can change Bazel files to weaken what Rattle proves. For example, it can mark modules with `unproved = [...]`, add `axioms` or add `cc_deps`. Glass names these files in the handoff. Review them before you trust the result.
- **Stale results are flagged.** As with any check, editing a scanned file after the check marks the result as stale.

## C and other foreign code

A Rattle crate can call C through `extern` blocks with `cc_deps`. Rattle assumes each C function meets its declared contract, and no proof covers the C code itself. Glass lists those `.c` and `.h` files under `not_covered_by_rattle`. Test them as you would any other C code.

## Limits

- Rattle is a research preview with known gaps in its soundness. Read its threat model, and do not treat a passing check as a security guarantee.
- Rattle supports only x86-64 Linux.
- Like other `agentctl verify` commands, the Rattle check runs on the host and runs your project's Bazel files. Use it only on checkouts you trust.
- Glass's tests use a stand-in command. They do not run the real Rattle toolchain.
