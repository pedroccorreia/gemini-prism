# Prism release plan

## 1. Purpose, scope and status

This document defines the releases that update Prism to close the nine stress-test findings A1-A3, D1-D3 and R1-R3.

- **This is a plan only.** Nothing in it has been executed. No code, test, Terraform, or script has been run or changed.
- **Baseline:** branch `main` at commit `2c9496c`. All line references below were read at that commit.
- **Execution model:** each release is worked by swarm when it is picked up for execution. Section 5.1 describes the swarm shape. Every release section repeats the statement and names its workstreams.
- **Cut:** six releases in strict order. The team chose the cut. The user has not yet approved it. Section 9 lists the decisions that belong to the user.
- **No effort estimates or dates.** None were measured, so none are given.

## 2. ID note and relation to `docs/REVIEW_AND_ROADMAP.md`

In this plan, `A1`, `A2`, `A3`, `D1`, `D2`, `D3`, `R1`, `R2`, `R3` always mean the stress-test findings.

`docs/REVIEW_AND_ROADMAP.md` (dated 2026-11-03 at line 4) is an older review written against an earlier dirty tree. It reuses some of the same labels for other things: `R1`-`R4` are its own requirements (line 3185) and `A1`-`A4` are audit challenges (line 3243). To avoid confusion, this plan cites that document only by its `CODE-`, `DEPLOY-`, `DOC-` and `RM-` IDs.

That document's line numbers are stale. It describes `main.tf` as 760 lines and `scripts/test_red.py` as 2,651 lines (its lines 3117 and 3135). At the baseline they are 1,047 and 3,627 lines. Use it for design intent, not for locations.

Its roadmap items are numbered `RM-01` to `RM-12`, each with a numbered implementation list. This plan writes "`RM-05` item 3" for the third list entry of `RM-05`. The dotted form (for example `RM-05.3`) does not appear in that document.

Mapping, from the planning survey's spot-check:

| Finding | Related old-doc items | Status at baseline |
|---|---|---|
| A1 | `CODE-07`, `RM-07` item 1 | Open |
| A2 (fail-closed) | `CODE-10`, `DEPLOY-09`, `RM-04` item 1 | Open |
| A2 (isolation, backend) | `DEPLOY-09`, `RM-08` item 3 | Open |
| A3 (Stage 3) | `DEPLOY-08`, `RM-05` | Open |
| A3 (Stage 4) | `CODE-05`, `DEPLOY-05`, `RM-05` item 3 | Open |
| D1 | `CODE-08`, `DEPLOY-07`, `RM-06`, `CODE-14` | Open |
| D2 | `CODE-14` (publish errors only) | Open. The `configure.py` parts are not in the old doc. |
| D3 | `CODE-06`, `CODE-10`, `DEPLOY-04`, `DOC-05`, `RM-07` item 2 | Open |
| R1 | `CODE-03`, `CODE-11`, `DEPLOY-04`, `RM-03` | Mostly open |
| R2 | `CODE-09`, `CODE-13`, `RM-04` item 3 | Open |
| R3 (CLI/CI) | `DOC-03`, `DOC-09`, `DEPLOY-10`, `DEPLOY-13`, `DEPLOY-14`, `RM-02`, `RM-08` item 3 | Open |
| R3 (DWD) | `DOC-04` (documentation only) | Open. The old doc never proposes least privilege. |

The survey that built this mapping read about a third of the old document. Treat the `DEPLOY-*` and `DOC-*` entries as pointers to check, not as verified.

## 3. Core invariant

Every release is judged against this statement from the stress-test:

> At rest or after any mid-flight crash, Prism must never destroy or detach customer data stores without explicit authorisation, never report a stage complete while resources or seats remain half-configured, and never expose credentials in plaintext plans, world-readable files, or child-process environments.

## 4. Release summary and coverage

### 4.1 Releases

The version labels are names only. The repo has no git tags. The labels follow the prose convention already in the repo (`README.md:8` and `README.md:57` say `v1.5`, and `docs/CONNECTORS_ROADMAP.md:45` marks HubSpot as `v1.5.0`). The `Makefile:10` banner still says `v1.0`.

| # | Label | Name | Findings | Live GCP needed |
|---|---|---|---|---|
| 1 | v1.5.1 | Guardrails | R2, R3 (CLI/CI part), A2 (fail-closed part) | No |
| 2 | v1.5.2 | Secret hygiene | R1 | Sandbox `terraform plan` only |
| 3 | v1.6.0 | Honest verification | D1, D2 | Optional sandbox check |
| 4 | v1.7.0 | Stage 3 and 4 loop closure | A3, D3, R3 (DWD part) | Yes, sandbox reproduction |
| 5 | v2.0.0 | One config source | A1 | Sandbox `terraform plan` only |
| 6 | v2.1.0 | Isolation and remote state | A2 (namespacing and GCS backend part) | Yes, state migration |

Order is strict: 1, 2, 3, 4, 5, 6. Release 1 blocks all others because it makes the test suite safe to run.

### 4.2 Coverage matrix

| Finding | Summary | Release | Split |
|---|---|---|---|
| A1 | Replace duplicated regex HCL parsers with `terraform.tfvars.json` and one config module | 5 | Not split |
| A2 | Multi-customer isolation and fail-closed on corrupt state | 1 and 6 | Release 1: fail closed when `terraform.tfstate` is unreadable. Release 6: `deployments/<customer_id>/` namespacing and GCS remote backend. |
| A3 | Split-brain between REST calls and Terraform state | 4 | Not split. The Stage 3 and Stage 4 parts ship together. |
| D1 | False-green Stage 5 verification and wrong collection path | 3 | Not split |
| D2 | Swallowed partial failures | 3 | Not split |
| D3 | Stage 3 blind spot on Workspace connectors, nullable `workspace_admin_email` | 4 | Not split |
| R1 | Shell injection and plaintext secret exposure | 2 | Not split |
| R2 | `make test` can create live GitHub issues | 1 | Not split |
| R3 | Over-scoped DWD, Make exit-code collision, unguarded bootstrap | 1 and 4 | Release 1: CLI and CI part (`make status --json` wording, `--deep`, `bootstrap.sh`, CI parity). Release 4: DWD scopes derived from enabled connectors. |

All nine findings are assigned. None is deferred.

Release 6 is assigned, and it is also the deferral candidate. It needs decisions on bucket ownership and per-customer layout, and a migration approval for each deployment. Release 1 already removes the unsafe behaviour (corrupt state bypassing the foreign-project guard). Whether to defer Release 6 is an open decision for the user (section 9).

## 5. Rules for every release

### 5.1 Swarm at execution

**When a release is picked up for execution, it is worked by swarm.** This holds for all six releases.

Swarm shape:

- **One orchestrator.** It writes the release spec from this plan, re-checks the line references, assigns workstreams, and holds the human gates.
- **Parallel workstreams with exclusive file ownership.** No file belongs to two workstreams in the same release. A workstream that needs a change in another's file asks the owner.
- **One test-author workstream owns `scripts/test_red.py`.** It is separate from the implementers. It writes the failing tests from the release spec, not from the implementation. This gives the independent oracle and avoids merge conflicts in a single 3,627-line file that most findings are expected to touch. Nobody has mapped tests to findings yet (section 10).
- **At most one workstream owns `main.tf`** in any release.
- **An independent reviewer** who authored nothing in the release reads the full diff.
- **An independent verifier** runs the exit criteria and records the evidence.
- **Human gates** as listed in 5.5. The swarm stops at each gate and waits for the user.

### 5.2 Branch, commit and PR

- The branch name must start with `feat/`, `fix/` or `bugfix/`. `test_git_branch_contract` (`scripts/test_red.py:2632-2657`) fails `make test` for any other prefix, such as `release/` or `chore/`.
- One PR to `main` per release. Most of the history lands through GitHub PRs from feature branches (for example PRs #8, #10 and #11). The two newest commits, `4c64fc0` and `2c9496c`, are the exception. Each has a single parent and no merge commit above it, and the reflog records `2c9496c` reaching `main` as a local fast-forward of `feat/engine-assistant-tier-grounding`. Releases in this plan use the PR route.
- Conventional Commit titles with a scope, matching recent history (for example `fix(engine,verify): ...`).

### 5.3 Test command

- The gate is `make test` (`Makefile:124-128`): `package_marketing_assets.py --check`, `scripts/test_red.py`, `terraform fmt -check`, `terraform validate`.
- **Until Release 1 merges, `make test` is not safe on a workstation with GitHub credentials.** The issue script has two publish paths. It uses `gh` when `gh auth status` succeeds (`scripts/create_github_issues.sh:81`). Otherwise it uses `curl` when `GITHUB_TOKEN` or `GH_TOKEN` is set (`:71, 87-95`). Run the suite only with both of these in place:
  - Stub `gh` and stub `curl` executables first on `PATH`. Each records its arguments and exits non-zero. This blocks both paths without relying on how `gh` finds its credentials.
  - A scrubbed environment: `GH_TOKEN=` and `GITHUB_TOKEN=` set empty, and `GH_CONFIG_DIR` pointing at an empty directory outside the repo.
- Before the run, check with `command -v` that `gh` and `curl` resolve to the stubs. After it, check that the `gh` log holds only `auth status` calls and the `curl` log is empty. Never run the suite without the stubs.
- The environment pattern comes from `docs/REVIEW_AND_ROADMAP.md:59`. The stub rule is this plan's addition. Neither was run during planning.
- Add `PYTHONDONTWRITEBYTECODE=1` or `python3 -B` when a run must leave no `__pycache__`.

### 5.4 Test rule

- Each test asserts observable behaviour: exit code, stdout or JSON, file mode, HTTP calls received by a local fake server, or `terraform show -json` of a plan.
- The oracle is independent. It does not reuse the code under test, and the unit under test is not mocked. Expected values come from a table or fixture written by the test author.
- Each new test is shown failing on `main` before the fix, and passing on the branch after it. The verifier records both runs.
- Behaviours that this plan marks as source-inferred (section 10) must be reproduced as failing tests or sandbox observations before they are fixed. If a behaviour does not reproduce, the item is re-scoped, not fixed blind.
- Use stubs and fixtures, not live GCP or live GitHub, unless a release names a sandbox step under a human gate.

### 5.5 Approval gates

Explicit user approval is required before each of these:

- `git push`.
- Opening a PR, and merging a PR.
- Any destructive command.
- Any production mutation: any `terraform apply`, any `terraform import`, any state migration, any live licence distribution.
- Creating a tag.

A sandbox `terraform plan` is read-only but uses real credentials, so it is also gated.

### 5.6 Repo rules that stay in force

From `AGENTS.md:19-23`:

- Never run `terraform destroy`.
- Never apply a plan with deletions or replacements.
- Never edit `.tf` files to bypass guards or remove `deletion_policy = "PREVENT"`.
- Never commit `terraform.tfvars`, `terraform.tfstate`, or `config/license_allocations.json`.

Every plan goes through `scripts/plan_guard.py` before any apply.

### 5.7 Repo constraints the releases must respect

| Constraint | Evidence | Affects |
|---|---|---|
| `terraform.tfvars.json` is not gitignored. `.gitignore:5` is `*.tfvars`, which does not match it. | `git check-ignore` reports no match | Release 5 must add the ignore rule before any code writes the file. |
| `deployments/<customer_id>/config/license_allocations.json` is not gitignored. `.gitignore:27` is anchored at the root. | `git check-ignore` reports no match | Release 6 must fix the ignore rules first. |
| `AGENTS.md` is capped at 150 lines and is at 146. | `scripts/test_red.py:1930` | Every release that edits `AGENTS.md` shares the four spare lines. Releases 1, 2, 4, 5 and 6 list the file. Each of them carries the 150-line check as an exit criterion. |
| One test pins `google_people_directory` in the example file. The other four mentions in the test file are not pins of a Prism default. | `scripts/test_red.py:2052` asserts the string is in `terraform.tfvars.example` (line 139 of that file). `scripts/test_red.py:1151` and `scripts/test_red.py:1166` are fixture input and output of a parser round-trip test. `scripts/test_red.py:1869` and `scripts/test_red.py:1886` are a mocked API response echoed by the verify check. | Release 4 owns `terraform.tfvars.example`. If it changes line 139 of that file, it updates `scripts/test_red.py:2052` in the same PR, with the reason. It leaves the other four lines alone. |
| A test asserts five Directory scopes as substrings of `main.tf`. | `scripts/test_red.py:2070-2084` | Release 4 (DWD). |
| One test reads the real `terraform.tfstate` at the repo root and silently returns if it is absent. | `scripts/test_red.py:449-451` | Release 1 makes it use a fixture. |
| CI runs on push and PR to `main` and does not run `package_marketing_assets.py --check`. | `.github/workflows/terraform.yml:3-7, 28-40` | Release 1. |
| `docs/RELEASE_PLAN.md` is not in the list scanned by `test_relative_markdown_links`. | `scripts/test_red.py:1942` | This file cannot break the suite. |

### 5.8 Rework seams

Earlier releases touch code that Release 5 later rewrites. To keep that rework small:

- Release 2 moves credential writing and loading out of `update_tfvars()` into its own module.
- Release 4 writes `license_config_names` through one small function.
- Release 1 applies the fail-closed fix to both stage functions, because `determine_stage()` survives until Release 5.

Release 5 then re-points or replaces these seams without redoing the behaviour.

### 5.9 Rollback

Default rollback is a revert of the merge commit, which needs the same push approval as any other change. Each release section says what a revert does not undo.

## 6. Releases

### Release 1 - Guardrails (v1.5.1)

**Swarm:** when this release is picked up for execution, it is worked by swarm (section 5.1).

**Goal.** The tooling cannot cause side effects or mislead an agent.

**Findings.** R2, R3 (CLI/CI part), A2 (fail-closed part).

**Items.**

1. R2. `scripts/create_github_issues.sh` has two publish paths. It runs `gh issue create` (lines 45-49) when `gh auth status` succeeds (line 81). Otherwise it runs `curl -s -f -X POST` (line 71) when `GITHUB_TOKEN` or `GH_TOKEN` is set (lines 87-95). The repo is fixed at line 7. `test_create_github_issues_script_registration_and_args` (`scripts/test_red.py:2682-2714`) runs it with `05` and `5` and passes no `env=`. Change the script to default to dry-run and require an explicit `--publish`. Change the test to control `GH_TOKEN`, `GITHUB_TOKEN`, `GH_CONFIG_DIR` and `PATH` (the test approach sets the tokens to a dummy string for the `curl` case), and to put recording stubs for both `gh` and `curl` first on that `PATH`. The old doc (`RM-04` item 3) proposed an opt-in `--dry-run` flag instead. This plan follows the stress-test and makes dry-run the default, because an opt-in flag leaves the unsafe path as the default.
2. Make the legacy-state test use a temporary fixture instead of the root `terraform.tfstate` (`scripts/test_red.py:449-451`).
3. R3, status wording. `AGENTS.md:6, 29, 46` and `.agent/workflows/deploy.md:7, 11` tell agents to run `make status --json`. The working form is `make status ARGS="--json"`, already used at `RUNBOOK.md:62`. Exit code 2 is the Human Gate code in `scripts/status.py`, so a Make usage error with the same code is misleading. Replace the wrong form with `make status ARGS="--json"` in all five places.
4. R3, `--deep`. `scripts/status.py:1276` accepts the flag and `:1324` passes it, but `determine_status()` (`:234`) never reads it. Smallest honest fix: remove the flag or make it fail loudly. Implementing drift detection is new scope (open decision, section 9).
5. R3, bootstrap. `bootstrap.sh:41-42` runs `terraform init` and a plain `terraform apply` with no saved plan and no `plan_guard.py`. Line 53 prints bare `terraform apply` advice. Lines 54-55 advise `python3 scripts/allocate_licenses.py --distribute`, which skips the dry-run that `make licenses` runs first (`Makefile:103-107`). Point both at the Make targets. Route the apply through a saved plan and `scripts/plan_guard.py`. The script passes `sa_email` and `billing_project` as `-var` arguments, and `plan-foundation` (`Makefile:52-55`) has no way to pass them. The release spec chooses: the script runs its own `terraform plan -out` and `scripts/plan_guard.py`, which needs no `Makefile` change, or it calls the Make targets, in which case `Makefile` joins workstream d and the Files list.
6. R3, CI parity. Add `python3 scripts/package_marketing_assets.py --check` to `.github/workflows/terraform.yml`.
7. A2, fail closed. `parse_state()` returns `{"_error": ...}` for an unreadable state file (`scripts/status.py:164-172`). The foreign-project guard is skipped when `_error` is present (`:338`), outputs fall back to empty (`:364`), and Stage 1 is reported. A third skip sits at `:720`. `scripts/configure.py:509-510` returns stage 1 in the same case. Fix all of these. Reuse the contract in `RM-04` item 1: phase 0, `handoff_template: "state_mismatch"`, `exit_code: 1`. `state_mismatch` is already a required template name (`scripts/test_red.py:1935`).

**Files.** `scripts/create_github_issues.sh`, `scripts/test_red.py`, `scripts/status.py`, `scripts/configure.py` (the `_error` branch only), `AGENTS.md`, `.agent/workflows/deploy.md`, `bootstrap.sh`, `.github/workflows/terraform.yml`, `docs/CONNECTORS_ROADMAP.md` (lines 56-63 document the script and need the `--publish` flag), and `Makefile` only if item 5 routes `bootstrap.sh` through the Make targets.

**Dependencies.** None. Blocks Releases 2 to 6.

**Swarm workstreams.**

| Workstream | Owns |
|---|---|
| a. Test author | `scripts/test_red.py` |
| b. Issue script | `scripts/create_github_issues.sh`, `docs/CONNECTORS_ROADMAP.md` |
| c. State and flags | `scripts/status.py`, `scripts/configure.py` |
| d. Docs, bootstrap, CI | `AGENTS.md`, `.agent/workflows/deploy.md`, `bootstrap.sh`, `.github/workflows/terraform.yml`, and `Makefile` only if item 5 routes `bootstrap.sh` through the Make targets |

**Test approach.**

- Issue script, both paths. Build a stub directory that holds recording `gh` and `curl` executables and put it first on `PATH`, so the stubs shadow any real binary. Keep the rest of `PATH` to what `bash`, `python3` and the core utilities need. Assert with `command -v` that `gh` and `curl` resolve to the stubs before the script runs. Set `GITHUB_TOKEN` and `GH_TOKEN` to a dummy string that is not a real token. Run the script without `--publish` in two cases: the stub `gh auth status` exits 0 (the `gh` path), and it exits non-zero so the script falls through to the token branch (the `curl` path). Assert that the `gh` log holds no `issue create` and the `curl` log holds no `POST`. Then run both cases with `--publish` and assert that each stub records its publish call. That second half proves the stubs can see a publish, so the zero result is meaningful.
- The fail-on-`main` run that section 5.4 requires happens only inside this harness. On `main` the stubs record the publish attempt and nothing reaches GitHub. Section 5.3 applies to every other run.
- Feed a corrupt state fixture to `status.py --json`. Assert exit 1, phase 0, `state_mismatch`. Feed the same fixture to `configure.py --check --json`, which prints the result of `determine_stage()` as `stage` (`scripts/configure.py:1897-1903`). Assert the fail-closed result the release spec defines. At the least, the output no longer reports `"stage": 1`. On `main` it does (read from `scripts/configure.py:509-510`, not run). The exit code alone cannot show the change, because it follows the input audit (`scripts/configure.py:1915`).
- Check the documented status command with `make -n status ARGS="--json"`. That only shows Make parses the command, so also assert that `AGENTS.md`, `.agent/workflows/deploy.md`, `README.md`, `RUNBOOK.md`, `GEMINI.md`, `PRACTITIONERS_GUIDE.md` and `docs/CONNECTORS_ROADMAP.md` contain no `make status --json`. `docs/REVIEW_AND_ROADMAP.md` and this plan quote the wrong form on purpose and are excluded.
- Run `status.py --deep` and assert the chosen behaviour (rejected, or absent from help).
- Bootstrap guard. Run `bootstrap.sh` in a temporary directory with `BOOTSTRAP_PROJECT` set and recording stubs for `gcloud` and `terraform` first on `PATH`. Assert with `command -v` that both resolve to the stubs before the script runs. The script calls `gcloud` at lines 13-29, so that stub is needed. The `terraform` stub answers `show -json` from a plan fixture, because `scripts/plan_guard.py:36` reads plans that way. Case one, a fixture with no deletions: assert the recorded order is `init`, then `plan` with `-out`, then `apply` of that saved plan file, and that no `apply` call lacks a plan file. Case two, a fixture with one deletion: assert a non-zero exit and no recorded `apply`. Case two proves the guard sits between plan and apply. Also assert that the printed next steps no longer advise a bare `terraform apply`. The expected call order and exit codes come from the release spec, not from the script.

**Exit criteria.**

- The suite passes with and without tokens set, and with or without a root `terraform.tfstate`.
- No test can reach GitHub through `gh` or through `curl`. The verifier shows this with both recording stubs.
- `bootstrap.sh` cannot reach `terraform apply` without a saved plan that passed `plan_guard.py`. The verifier shows this with the two stub cases.
- No operator doc in the list above contains `make status --json`.
- `AGENTS.md` is still at most 150 lines.
- CI runs the marketing check.

**Approval gates.** Push, PR open, PR merge. No GCP access is needed.

**Rollback.** Revert. Nothing is left on operator disks.

### Release 2 - Secret hygiene (v1.5.2)

**Swarm:** when this release is picked up for execution, it is worked by swarm (section 5.1).

**Goal.** No credential appears in plan output, world-readable files, or unrelated child-process environments.

**Findings.** R1.

**Items.**

1. Credential files. `update_tfvars()` writes `export TF_VAR_jira_auth='...'` and `export TF_VAR_hubspot_auth='...'` with no escaping (`scripts/configure.py:1072` and `:1089`). It opens each file with default permissions and only then calls `os.chmod(..., 0o600)` inside a swallowed `try` (`:1071-1076`, `:1088-1093`). Create the files with mode `0600` from the first byte, write atomically, and stop evaluating their contents in a shell.
2. Loading. `Makefile:96` and `:101` source `.env.jira`, `.env.workspace` and `.env.hubspot` in `/bin/sh`. Replace shell sourcing with the approach chosen in section 9.
3. Parity. `.env.confluence` and `.env.slack` are not sourced, and no script writes them either. The docs only mention the `TF_VAR_confluence_auth` and `TF_VAR_slack_auth` environment variables (`AGENTS.md:84, 90`). `.env.workspace` is read (`scripts/configure.py:1666`, `scripts/status.py:566`) but no script writes it. So the gap is wider than "the Makefile ignores two files". Decide one supported path for all five credentials and implement it end to end.
4. Sensitivity in Terraform. `main.tf:154-162` and `:321-339` strip sensitivity with `nonsensitive()`. More calls sit at `:219`, `:316` and `:453`. No `.tf` file calls `sensitive()`. The values reach `params` (`main.tf:883`) and `action_params` (`:927`). Keep secret values sensitive through to those arguments.
5. Plan files. `.plans` is created with `mkdir -p` under the default umask (`Makefile:53, 86, 95`). Make the directory `0700` and plan files `0600`.
6. Token export. `Makefile:4` exports `GOOGLE_OAUTH_ACCESS_TOKEN` to every target. Scope it to the targets that need it.

**Files.** `main.tf`, possibly `outputs.tf`, `Makefile`, `scripts/configure.py` (writer at `:1066-1093` and the credential readers), a new credential module under `scripts/`, `scripts/status.py` (credential presence checks), `RUNBOOK.md`, `AGENTS.md` if handoff text changes, `scripts/test_red.py`, `.gitignore` if a new credential file name needs a rule, and `docs/CONNECTORS_ROADMAP.md` (line 44 names `.env.hubspot`) and `.github/issues/05_interactive_connector_onboarding.md` (line 23 names `.env.jira`) if the credential file names change.

**Dependencies.** Release 1. Seam for Release 5: credential code leaves `update_tfvars()` (section 5.8).

**Swarm workstreams.**

| Workstream | Owns |
|---|---|
| a. Test author | `scripts/test_red.py` |
| b. Terraform sensitivity | `main.tf`, `outputs.tf` |
| c. Credential module | new module, `scripts/configure.py`, `scripts/status.py` |
| d. Make and docs | `Makefile`, `RUNBOOK.md`, `AGENTS.md`, `.gitignore`, `docs/CONNECTORS_ROADMAP.md`, `.github/issues/05_interactive_connector_onboarding.md` |

**Test approach.**

- Write a credential containing `'`, `$`, a backtick and a newline. Read it back and assert it is byte-identical. Assert nothing was executed.
- Create the file under umask `000` and assert the mode is `0600` from creation.
- Run the plan target with a stub `terraform` first on `PATH` that dumps its environment. Assert which credential variables are present and which are absent. Use the stub `gcloud` from the next test, so the dump holds no live token.
- Token export. Put a recording stub `gcloud` first on `PATH` that prints a dummy token, and leave `GOOGLE_OAUTH_ACCESS_TOKEN` unset in the parent environment. `Makefile:4` then runs the stub and no live token exists in the test. Do not preset the variable: Make passes an inherited variable to every recipe, which would hide the defect (inferred from GNU Make's documented behaviour, not run). Run `plan-connectors` with a stub `terraform` that dumps its environment and assert the dummy token is present. Run `status` and `licenses-dryrun` with a stub `python3` that dumps its environment and assert the variable is absent. Their scripts fetch their own token (`scripts/status.py:194-197`, `scripts/allocate_licenses.py:16-20`). The second assertion is expected to fail on `main`, because `Makefile:4` exports the variable to every target.
- Plan directory and file modes. In a temporary directory, under umask `000`, run each plan target (`plan-foundation`, `plan-governance`, `plan-connectors`) with a stub `terraform` first on `PATH`. The stub writes its `-out` file and answers `show -json` from a clean plan fixture, because each target also runs `plan_guard.py`. Assert with `stat` that `.plans` is `0700` and every plan file is `0600`. The expected modes are literals from the release spec. The stub stands in for Terraform's own file creation, so the verifier repeats the `stat` check on the gated sandbox plan. Use the same stub `gcloud`, so `Makefile:4` fetches no live token.
- On a sandbox plan, assert `terraform show -json` shows sensitive markers and contains no secret literal.

**Exit criteria.**

- The tests above fail on `main` and pass on the branch.
- `terraform validate` passes.
- A sandbox plan against an existing deployment passes `plan_guard.py` with zero deletions and zero replacements.
- `.plans` is `0700` and plan files are `0600`, in the stub test and on the sandbox plan.
- `AGENTS.md` is still at most 150 lines, if this release edits it.
- If this release adds a credential file whose name `.gitignore:22-23` (`.env`, `.env.*`) does not match, the ignore rule lands first and `git check-ignore` matches the new name.

**Approval gates.** Push, PR open, PR merge, and the sandbox `terraform plan`. No apply.

**Rollback.** Revert. Existing `.env.*` files stay readable by the old code. The release spec must say whether new credential files remain on disk after a revert and how to remove them.

**Known uncertainty.**

- It is not confirmed that Terraform accepts `for_each` over `local.environment_connectors` (`main.tf:876`) once nested `params` values are sensitive. That may be why `nonsensitive()` was used. The release must prove its approach with `terraform validate` and a plan before committing to it.
- Keeping locals sensitive may force `sensitive = true` on outputs that use `nonsensitive()` on ids today (`outputs.tf:82, 132, 211`).
- Whether secrets show in plan output today depends on the provider schema for `params` and `action_params`. This is inferred, not observed.

### Release 3 - Honest verification (v1.6.0)

**Swarm:** when this release is picked up for execution, it is worked by swarm (section 5.1).

**Goal.** Stage 5 and the helper scripts exit non-zero when something is not ready or has failed.

**Findings.** D1, D2.

**Items.**

1. D1, wait loop. `scripts/verify.py:184-185` maps the `PAUSED` and `INITIALIZING` states to `WARN`. The wait loop at `:554-562` looks for `INITIALIZING` in the mapped status, so it never sees it, and `verify_project` only fails on `ERROR` or `FAIL` (`:433`). The script then exits 0 at `:601`. Poll on the raw state. States that pass through unchanged, such as `CREATING`, are already caught.
2. D1, seats. `expected_seats` is a parameter of `verify_project` (`scripts/verify.py:419`) and is passed at `scripts/verify.py:531`, but the body never reads it. Assert it.
3. D1, token. The token is fetched once at `scripts/verify.py:505`, before the loop at `scripts/verify.py:515`. Refresh it per poll.
4. D1, timeouts. `urlopen()` has no timeout at `scripts/verify.py:110`, `scripts/allocate_licenses.py:51` and `scripts/status.py:917`. The last one was found during planning and is not in the original finding. Pass an explicit timeout at all three.
5. D1, collection path. `scripts/deploy_marketing_assets.py:144-151` builds `dataStoreSpecs` under `default_collection` (`:148`). Connectors live in their own collections (`connector_meta` at `main.tf:19-64`, used at `:879`). Only the engine uses `default_collection` (`main.tf:955`). Resolve the real collection per data store.
6. D2, sync. `sync_workspace_actions()` prints `[WARN]` on a failed PATCH and returns a count (`scripts/configure.py:1851-1857`). The caller ignores it and runs `sys.exit(0)` (`:1884-1886`). Return failure.
7. D2, HubSpot. Two writers set `actionConfig.actionParams` on the HubSpot connector, and they disagree. Terraform sends `auth_type`, `auth_key = "ByoOAuth"`, `client_id` and `client_secret` when a BYO OAuth `client_id` is set, and an empty map otherwise (`main.tf:647-652`, applied at `main.tf:927`). `make apply-connectors` then runs the sync (`Makefile:101`), which PATCHes the same field with `updateMask=actionConfig` (`scripts/configure.py:1823`). The sync takes its params from `resolve_hubspot_auth()`: `schema = "HubSpotV3"`, `auth_type`, `client_id` and `client_secret` when a `client_id` is set, and `schema` alone otherwise (`scripts/configure.py:1690-1703`, `:1732`). So the defect is in the sync PATCH body: the last writer omits `auth_key`. The function writes no file. Fix: in the `client_id` branch, add `"auth_key": "ByoOAuth"`, so the sync sends every pair Terraform sends. The fix is additive. Keep `schema` in both branches. Commit `b41d105` added it with no explanation in the commit message, nothing else in the repo reads or explains it, and removing it would change a live PATCH body with no evidence either way. `main.tf` does not carry `schema` (it sets `auth_key = "ByoOAuth"` at `main.tf:649` only when `client_id` is set), and the credential inputs (`TF_VAR_hubspot_auth`, `.env.hubspot`, `variables.tf:462-476`) carry neither `schema` nor `auth_key`. None of those files need to change. What the source cannot settle is listed in section 10.
8. D2, publish. `_publish_and_enable_agent()` stores errors in `publish_note` (`scripts/deploy_marketing_assets.py:213-271`) and the script returns 0 (`:865`). Propagate the failure.
9. Make target. `apply-connectors` (`Makefile:101`) chains the apply and `configure.py --sync-workspace-actions`. After item 6, a failed sync fails the target after a successful apply. `RUNBOOK.md` must describe this as resumable.

**Files.** `scripts/verify.py`, `scripts/allocate_licenses.py`, `scripts/status.py` (line 917 only), `scripts/deploy_marketing_assets.py`, `scripts/configure.py`, `Makefile`, `RUNBOOK.md`, `scripts/test_red.py`.

**Dependencies.** Release 1. It shares `scripts/configure.py` with Release 2, so it follows Release 2.

**Swarm workstreams.**

| Workstream | Owns |
|---|---|
| a. Test author | `scripts/test_red.py` |
| b. Verification and timeouts | `scripts/verify.py`, `scripts/allocate_licenses.py`, `scripts/status.py` |
| c. Marketing deploy | `scripts/deploy_marketing_assets.py` |
| d. Sync, HubSpot, Make | `scripts/configure.py`, `Makefile`, `RUNBOOK.md` |

**Test approach.**

- A local `http.server` fake serves `INITIALIZING` twice, then `ACTIVE`. Assert the number of polls and the exit code.
- A fake that never answers. Assert the script exits within the timeout.
- A fake that returns 500 on PATCH. Assert a non-zero exit from the sync and from the publish path.
- A seat shortfall fixture. Assert exit 1.
- Assert the `dataStoreSpecs` paths the fake receives against a table written by the test author.
- Token refresh. Reuse the `INITIALIZING` fake and make it record the `Authorization` header of every request. Put a stub `gcloud` first on `PATH` that prints a different token on each call (`get_access_token()` shells out to `gcloud`, `scripts/verify.py:80-94`). Assert that the requests of each later poll carry a later token than the first poll. The expected sequence is the stub's own list, written by the test author.
- HubSpot `auth_key`. Fixtures: a tfvars file with `enable_hubspot_connector = true` and `hubspot_config.enable_actions = true`, and a state file with one `google_discovery_engine_data_connector` instance whose `data_source` is `hubspot` and whose `connector_modes` include `ACTIONS`. The instance carries a `project` and a `collection_id`, because the sync skips instances without them (`scripts/configure.py:1815-1819`). Run in a temporary working directory that holds only the fixtures, so no `.env.hubspot` is read, with `TF_VAR_hubspot_auth` set by the test. Run `configure.py --sync-workspace-actions` against a fake that records the PATCH body. Case one, the variable holds a `client_id` and a non-empty `client_secret`: assert that `actionConfig.actionParams` contains each pair in a table the test author copies from `main.tf:647-652` (`auth_type = OAUTH`, `auth_key = ByoOAuth`, the fixture `client_id` and `client_secret`), and that its only other key is `schema`. Case two, no `client_id`: assert that none of those four keys is sent, because `main.tf:652` sends none. The oracle is the Terraform map, not the script. The assertion is "contains", not equality, so it does not force a decision on `schema`. The `schema` check is not an oracle. It pins the decision in item 7, so a later removal is deliberate. Case one fails before the fix because `auth_key` is absent. Case two passes before and after and guards the other branch. A direct call to `resolve_hubspot_auth()` with the case one credential needs no seam, so it gives the failing run on unmodified `main`.
- These fakes need a seam that does not exist today. The API host is hard-coded in every script the fakes serve (`scripts/verify.py:125, 140`, `scripts/configure.py:1822`, `scripts/deploy_marketing_assets.py:37-38`, `scripts/allocate_licenses.py:81, 102, 109, 115`), the poll interval is fixed at 15 seconds (`scripts/verify.py:511`), and `scripts/verify.py` reads no environment variable. The release spec adds a way to point the scripts at a local server and to shorten the interval. The seam must not replace the function under test. The seam lands as the first commit with no behaviour change. For tests that need it, the failing run that section 5.4 requires is on that commit, not on `main`. Every run puts a stub `gcloud` first on `PATH`, because the scripts otherwise ask the real `gcloud` for a token (`scripts/verify.py:80-94`, and `scripts/configure.py:1770-1782` when `GOOGLE_OAUTH_ACCESS_TOKEN` is unset).

**Exit criteria.** Each test fails before its fix and passes on the branch. Tests that need the seam fail on the seam commit (see the seam note above). The rest fail on `main`. That includes the token refresh test and case one of the HubSpot test. After the fix, the HubSpot sync body holds every pair from `main.tf:647-652` plus `schema`, and the body sent without a `client_id` is unchanged. An optional sandbox `make verify` runs under a human gate. If it runs, it also records the HubSpot observations listed in section 10.

**Approval gates.** Push, PR open, PR merge, and the optional sandbox run.

**Rollback.** Revert. Nothing is left on disk. Announce the behaviour change: scripts that exited 0 now exit non-zero, which can stop automation that relied on the false green.

### Release 4 - Stage 3 and 4 loop closure (v1.7.0)

**Swarm:** when this release is picked up for execution, it is worked by swarm (section 5.1).

**Goal.** `make status` never reports a stage complete while connectors, the assistant, or seats are half-configured.

**Findings.** A3, D3, R3 (DWD part).

**Items.**

1. A3, Stage 3. Traced at `2c9496c`, the sequence is:
   - Stage 1. `make plan-foundation` forces every connector flag to false (`Makefile:54`), so the engine `for_each` is empty (`main.tf:951-952`). No engine and no assistant exist after Stage 1.
   - Stage 3 plan. `make plan-connectors` saves one plan with no `-target` (`Makefile:94-97`). It creates the connectors, the engine and `google_discovery_engine_assistant.default` together. The assistant has the same `for_each` as the engine and depends on it (`main.tf:997-998`, `main.tf:1001-1003`, `main.tf:1020-1022`). `plan_guard.py` passes, because it rejects only deletions and replacements (`scripts/plan_guard.py:74-86`).
   - Stage 3 apply. `make apply-connectors` applies that plan (`Makefile:99-101`). The engine is created with `search_add_ons = ["SEARCH_ADD_ON_LLM"]` (`main.tf:977`). The repo docs say the backend then creates `default_assistant` itself, and Terraform's own create fails with `400` / `409` (`RUNBOOK.md:260`, `PRACTITIONERS_GUIDE.md:662`, `AGENTS.md:134`).
   - After the failure. `assistant_names` is still empty, so `make status` reports Stage 3 with the same `next_action` and no blocker (`scripts/status.py:716`, `scripts/status.py:770-791`). The next plan tries the create again. Only the manual `terraform import` in `RUNBOOK.md:260` breaks the loop. No `import` block exists in any `.tf` file and no script runs an import.

   **The failure was not reproduced in this run.** Three things follow from the trace alone. A check before the first Stage 3 plan finds nothing, because the engine does not exist yet. The assistant can be adopted only once the engine exists: after an engine-only apply, or after the failed apply. An import must run before the plan is saved, never between `make plan-connectors` and `make apply-connectors`, because a state change makes a saved plan stale (documented Terraform behaviour, not run). `AGENTS.md:134` says "Import into state before `make apply-connectors`", which cannot work on a first apply.

   What ships:
   - (a) Recover and retry, in every case. An adoption step runs at the start of `make plan-connectors`, before `terraform plan`. For each environment it acts only when the engine is in state, the assistant is not, and a REST `GET` finds `default_assistant` (the URL `scripts/verify.py:271` already reads). It then imports the assistant using the address format in `RUNBOOK.md:260` and the environment's configured `location` (`projects/<PROJECT_ID>/locations/<LOCATION>/collections/default_collection/engines/<ENGINE_ID>/assistants/default_assistant`, noting that `RUNBOOK.md:260` hard-codes `locations/global`). In every other case it does nothing. On a REST error other than not-found it exits non-zero and imports nothing. `status.py` reports "engine present, assistant missing" as its own Stage 3 condition. With (a) alone, a fresh deployment can still fail its first apply once. The re-run then recovers with no manual step.
   - (b) Engine-first apply, only if the decision rule below selects it. Stage 3 gains a first guarded plan and apply limited to `-target=google_discovery_engine_search_engine.engines`. `make plan-governance` already uses `-target` under the guard (`Makefile:85-88`). The adoption step then runs before the full plan, so the full apply updates the assistant and does not create it.
   - Docs. Rewrite all three lines: `RUNBOOK.md:260`, `PRACTITIONERS_GUIDE.md:662`, `AGENTS.md:134`.

   The adoption uses `terraform import` unless the user picks another form (section 9, decision 7).

   First execution step, before any code, on `main`, in the sandbox, each command under a gate:
   1. Run Stage 3 unchanged on a fresh environment. Record whether the assistant create fails, the error text, and which resources are in state afterwards.
   2. Import with the command from `RUNBOOK.md:260`, then run `make plan-connectors`. Record the planned action for the assistant.
   3. On a second fresh environment, apply an engine-only targeted plan, then poll the assistant `GET`. Record what the targeted plan contains and how long `default_assistant` takes to appear. The release spec sets the polling limit.

   Decision rule (mutually exclusive):
   - Step 1 does not fail: ship (a) only. It does nothing when there is nothing to adopt. Dropping the item needs evidence that the documented failure can no longer occur (for example a provider or API change) and the user's agreement.
   - Step 1 fails, and step 2 shows a replacement or a deletion, or the import fails: stop. Neither (a) nor (b) is safe. Take section 9, decision 7 to the user.
   - Step 1 fails, step 2 is clean, and step 3 finds the assistant within the polling limit on every run: ship (a) and (b).
   - Step 1 fails, step 2 is clean, and step 3 finds the assistant late or not every time: ship (a) only. Document the one expected failed apply.
2. A3, Stage 4. `make licenses` (`Makefile:106-107`) runs only `allocate_licenses.py --distribute`. The `--distribute` branch returns at `scripts/allocate_licenses.py:554` and never calls `configure_auto_register` (defined at `:347`). The capabilities already exist as separate flags: `--configure-auto-register` (branch at `:556`) and `--emit-tfvars` (`:446`, `:485-487`). `--emit-tfvars` only prints a block for the operator to copy, and `RUNBOOK.md:306` documents that manual step. `scripts/status.py:809-825` holds Stage 4 until `license_config_names` covers every environment. So the loop is open by wiring, not by missing code. Wire the bind and a real writeback into `make licenses`, as `RM-05` item 3 specifies.
3. The two halves of item 2 ship together. Terraform manages the same user store fields from `var.license_config_names` (`main.tf:864-865`). A REST bind without the writeback would drift or be reverted on the next apply.
4. D3, Stage 3 checks. The Stage 3 block (`scripts/status.py:714-780`) has no check for Workspace connectors. `google_mail` does not appear in the file. Terraform keys them as `<env>-<connector>` (`main.tf:167`). Add a check that holds Stage 3 until every planned Workspace connector key is present in state.
5. D3, admin email. `main.tf:577` passes `var.workspace_admin_email`, which defaults to `null` (`variables.tf:44-48`). `scripts/configure.py:1575-1577` checks only the domain and customer ID. Extend that preflight to reject a missing or placeholder `workspace_admin_email` when People Directory is planned. A Terraform-side check is optional and has limits (known uncertainty below).
6. D3, data source. Terraform always provisions `native_cloud_identity` (`main.tf:549`). The variable default is also `native_cloud_identity` (`variables.tf:290`). `variables.tf:305` accepts `google_people_directory` and `people_directory` as aliases, and the comment at `main.tf:548` describes the mapping. `outputs.tf:188` echoes the alias the operator configured. Its `coalesce` fallback to `google_people_directory` is not reached through the variable default (reasoned from the `optional()` default at `variables.tf:290`, not run). `terraform.tfvars.example:139` sets the alias `google_people_directory`, so an operator who copies the example sees that name in the output. `scripts/status.py:1075` does default to `google_people_directory` when the key is absent. Make outputs and status report the provisioned value. The team view is to keep the aliases at `variables.tf:305` valid, because removing them would reject existing operator files. The release spec confirms that and decides whether the example file moves to the canonical name.
7. R3, DWD. `local.dwd_scopes` (`main.tf:668-681`) is a static list of 12 scopes. Derive it from the enabled connectors.

**Files.** `main.tf`, `variables.tf`, `outputs.tf`, `scripts/status.py`, `scripts/allocate_licenses.py`, `scripts/configure.py`, `Makefile`, `RUNBOOK.md`, `PRACTITIONERS_GUIDE.md`, `terraform.tfvars.example`, `AGENTS.md` (line 134 changes in every case), `scripts/test_red.py`, a new adoption script under `scripts/` (the release spec names it), `README.md` if the engine-first apply ships (`README.md:85`, `README.md:143`), and `versions.tf` and `scripts/plan_guard.py` only if section 9 decision 7 picks the `import` block.

**Dependencies.** Releases 1, 2 and 3. Release 2 edits `main.tf`, `scripts/configure.py`, `scripts/status.py` and `Makefile` first, so this release follows it. Release 3's non-zero sync exit must be in place before Stage 3 status logic is changed. The tfvars writeback goes through one function that Release 5 replaces (section 5.8).

**Swarm workstreams.**

| Workstream | Owns |
|---|---|
| a. Test author | `scripts/test_red.py` |
| b. Terraform | `main.tf`, `variables.tf`, `outputs.tf`, `versions.tf` |
| c. Status and adoption | `scripts/status.py`, the new adoption script, `scripts/plan_guard.py` |
| d. Licences | `scripts/allocate_licenses.py`, `Makefile` |
| e. Configure and docs | `scripts/configure.py`, `RUNBOOK.md`, `PRACTITIONERS_GUIDE.md`, `README.md`, `terraform.tfvars.example`, `AGENTS.md` |

The release spec places the writeback function in exactly one of workstreams d or e. The `Makefile` wiring for the adoption step and any engine-first target belongs to workstream d, which already owns `Makefile`. `versions.tf` and `scripts/plan_guard.py` change only if section 9 decision 7 picks the `import` block.

**Test approach.**

- State and tfvars fixtures drive `status.py --json`. Assert phase and `next_action` for each fixture, including a missing Workspace connector.
- Assistant adoption, decision table. State fixtures cover three cases per environment: no engine, engine without assistant, engine with assistant. A fake REST server answers the assistant `GET` with 200, 404, 403 or 500. A stub `terraform` first on `PATH` records its arguments. Assert an import is recorded only for "engine without assistant" plus 200. Assert the recorded address and ID equal an independent table in the test built from `projects/<PROJECT_ID>/locations/<LOCATION>/collections/default_collection/engines/<ENGINE_ID>/assistants/default_assistant` (parameterising the `locations/global` literal in `RUNBOOK.md:260` across both `global` and regional fixtures), not derived from the script. Assert 404 gives exit 0 and no import. Assert 403 and 500 give a non-zero exit and no import. On `main` the step does not exist, so the test fails.
- Assistant adoption, ordering. With the same stub, run the plan target. Assert the import is recorded before `plan -out`. Run the apply target. Assert it records no import.
- Assistant status. A state fixture with an engine and no assistant drives `status.py --json`. Assert the output names that condition. On `main` it returns the bare Stage 3 action (`scripts/status.py:782-791`), so the test fails.
- Engine-first, only if it ships. Assert the stub records `-target=google_discovery_engine_search_engine.engines` for the first plan and that `plan_guard.py` runs on it. A state fixture with no engine drives `status.py --json` to the engine-first action.
- A fake REST server answers the user store bind. Assert the calls and the file written.
- Admin email. Fixtures drive the `configure.py` preflight. People Directory planned with a null, empty or placeholder `workspace_admin_email` gives a non-zero exit and a named error. The same fixture with an email passes. `terraform validate` cannot provide this check (known uncertainty below). If the release adds a Terraform-side check, a gated sandbox `terraform plan` with a null email proves it, not `terraform validate`.
- The expected scope set for each connector combination comes from a table in the test, not from `main.tf`.
- If `terraform.tfvars.example:139` changes, update `scripts/test_red.py:2052` in the same PR and state why. Update the scope assertions at `scripts/test_red.py:2070-2084` in the same PR and state why the old assertion was wrong. Leave `:1151`, `:1166`, `:1869` and `:1886` alone. They do not pin a Prism default (section 5.7).

**Exit criteria.**

- Unit tests fail on `main` and pass on the branch.
- Sandbox evidence for the assistant. Before: the three recorded observations from item 1, on `main`. After: a fresh sandbox environment reaches Stage 3 complete with no manual `terraform import`. The evidence states which path it took. With (a) and (b), no apply fails. With (a) only, at most one apply fails and the re-run of `make plan-connectors && make apply-connectors` completes. The plan that follows the adoption shows no replacement and no deletion for the assistant.
- Sandbox evidence for the Stage 4 loop, before and after.
- All plans pass `plan_guard.py` with zero deletions and zero replacements.
- `AGENTS.md` is still at most 150 lines.

**Approval gates.** Push, PR open, PR merge, every sandbox `terraform plan`, `terraform import` and `terraform apply` (this includes the three-step reproduction in item 1 and any engine-only apply), live `make licenses` (it consumes real seats), and a Workspace admin's confirmation of the reduced scope list. Section 9 decision 8 settles whether the adoption step may import on a real deployment without a human gate.

**Rollback.** Revert the code. An adopted assistant stays in Terraform state. That matches what the manual step in `RUNBOOK.md:260` leaves behind, and the reverted code still manages it. If the engine-first apply shipped, a revert restores the single Stage 3 plan. A deployment that stopped between the two applies is then completed by the plain `make plan-connectors && make apply-connectors`, and the manual import applies again if the create fails. Distributed seats and an updated DWD grant are not undone by a revert. Announce the behaviour change: once the D3 check ships, a deployment that reported Stage 5 can report Stage 3 until its Workspace connectors are present in state.

**Known uncertainty.**

- The assistant create failure is documented in the repo (`RUNBOOK.md:260`, `PRACTITIONERS_GUIDE.md:662`, `AGENTS.md:134`) but was not reproduced. Known from source: the engine and the assistant are created in one apply, and no code path adopts the assistant. Not known: whether the failure occurs on every fresh apply.
- When the backend creates `default_assistant` (with the engine, shortly after, or later) is not known. It decides whether the engine-first apply helps. Step 3 of the reproduction measures it.
- What the plan shows after the import is inferred. The configuration sets a display name, a grounding type and an instruction (`main.tf:1004-1012`), so an in-place update is expected. A replacement would be stopped by `plan_guard.py` and would rule out both import-based options.
- That Terraform keeps the engine in state after the failed apply, and that a state change makes a saved plan stale, are documented Terraform behaviour. Neither was run.
- The engine depends on the connectors (`main.tf:980-982`), so an engine-only targeted plan is expected to include them. That is documented `-target` behaviour and was not run. Step 3 of the reproduction shows what the targeted plan contains.
- `plan_guard.py` reads only `change.actions` (`scripts/plan_guard.py:64-68`). It would not show an import carried inside a plan. This matters only if section 9 decision 7 picks the `import` block.
- `terraform validate` cannot reject a null `workspace_admin_email`. It runs without variable values, so a value-dependent rule does not fire. A `validation` block on that variable that reads `var.enable_people_directory_connector` needs cross-variable references, which need Terraform 1.9 or later, and `versions.tf:2` allows `>= 1.5.0`. No `validation` in `variables.tf` reads another variable today. The Terraform-side options are a `precondition` on the connector resource, or a cross-variable `validation` plus a raised `required_version`. The release spec picks one or neither. This is reasoned from documented Terraform behaviour. Terraform was not run.
- The effect of a null `impersonated_user_email_address` on the API call is inferred.
- `local.dwd_scopes` appears only in `outputs.tf:57-58`, so a change should not replace any resource. One survey flagged this as resting on a single search. It was re-checked while writing this plan: the name appears in no other `.tf` line. It still needs a plan as proof.
- Which scopes each connector needs must come from Google's documentation and the Workspace admin, not from the current list.

### Release 5 - One config source (v2.0.0)

**Swarm:** when this release is picked up for execution, it is worked by swarm (section 5.1).

**Goal.** One reader and writer for configuration, native JSON, and one stage function.

**Findings.** A1.

**Items.**

1. First commit: add `*.tfvars.json` to `.gitignore` and extend the `AGENTS.md:23` rule to cover it. No code that writes the file lands before this.
2. Add `scripts/_prism_config.py`. It reads and writes `terraform.tfvars.json` atomically.
3. Add a one-way importer for existing HCL `terraform.tfvars` files. The importer is the only place a correct HCL reader lives. This is how A1 fits with `RM-07` item 1, which proposed a shared character-wise parser: the parser exists, but only inside the importer.
4. Remove the duplicated parsers: `scripts/configure.py:358-473` (`_parse_flat_map`, `_extract_balanced_blocks`, `parse_tfvars`), `scripts/status.py:41-161` (the same three), and the mini-parser in `scripts/verify.py:39-53`.
5. Remove the regex rewriter `update_tfvars()` (`scripts/configure.py:827-1096`). It writes non-atomically (`:1095-1096`) and uses non-balanced `\{.*?\}` patterns (for example `:944` and `:1000`).
6. Delete `determine_stage()` (`scripts/configure.py:487-556`) and point its four callers (`:1539`, `:1897`, `:2006`, `:2022`) at `determine_status()` (`scripts/status.py:234`). The two disagree today: `determine_stage()` returns 5 once the licence and subscription IDs are set (`scripts/configure.py:551-556`), while `determine_status()` also requires `license_config_names`.
7. Re-point the Release 2 credential seam and the Release 4 writeback seam at the new module.

**Files.** New `scripts/_prism_config.py`, `scripts/configure.py`, `scripts/status.py`, `scripts/verify.py`, `scripts/allocate_licenses.py` if it holds the writeback, `.gitignore`, `terraform.tfvars.example` (or a JSON twin), `AGENTS.md`, `RUNBOOK.md`, `README.md`, `PRACTITIONERS_GUIDE.md`, `scripts/test_red.py`.

**Dependencies.** Releases 2 and 4.

**Swarm workstreams.**

| Workstream | Owns |
|---|---|
| a. Test author | `scripts/test_red.py` |
| b. Config module and importer | `scripts/_prism_config.py` |
| c. Configure migration | `scripts/configure.py` |
| d. Status and verify migration | `scripts/status.py`, `scripts/verify.py`, `scripts/allocate_licenses.py` |
| e. Docs and ignore rules | `.gitignore`, `terraform.tfvars.example`, `AGENTS.md`, `RUNBOOK.md`, `README.md`, `PRACTITIONERS_GUIDE.md` |

**Test approach.**

- Golden fixtures of legacy HCL, including `#` inside quoted strings and nested braces. Import each one. Compare the result with Terraform's own evaluation of the same file as the oracle. The oracle runs `terraform console` in a temporary directory outside the repo that holds the fixture and a copy of `variables.tf` only: no providers, the default local backend, no credentials. Six variables are `sensitive = true` (`variables.tf:122, 132, 244, 338, 405, 475`), so the oracle wraps them in `nonsensitive()` to print their values. That is from Terraform's documented behaviour and was not run. The author expects this to need no network or GCP access. That was not run or checked. If it does not hold, the oracle moves under the gated sandbox step and uses `terraform show -json` of a sandbox plan.
- Kill the writer mid-write and assert the previous file is intact.
- Before deleting `determine_stage()`, run both stage functions over a fixture matrix and record where they differ. `scripts/test_red.py` mentions `determine_status` on 41 lines and `determine_stage` on none, so the function being deleted has no direct test cover today.

**Exit criteria.**

- No regex tfvars parser remains outside the importer. Check: `git grep -n -E '_parse_flat_map|_extract_balanced_blocks|def parse_tfvars|def update_tfvars|def determine_stage' -- scripts` and `git grep -n -F "re.sub(r'#.*$'" -- scripts` match no file other than the importer and its tests.
- A sandbox `terraform plan` before and after import shows no changes.
- `git check-ignore` matches `terraform.tfvars.json`.
- `AGENTS.md` is still at most 150 lines.

**Approval gates.** Push, PR open, PR merge, the sandbox plan, and the first import on any real deployment. The import keeps the original file as a backup and never deletes it.

**Rollback.** Revert, then restore the backed-up `terraform.tfvars`.

**Known uncertainty.** How Terraform behaves when both `terraform.tfvars` and `terraform.tfvars.json` are present must be checked before the migration procedure is written. One survey inferred that Terraform errors if the two define a variable differently. The author's understanding of Terraform's documented loading order is that both load and the later file wins. Neither was tested. The release spec must settle it with a fixture and state which file is authoritative during migration.

### Release 6 - Isolation and remote state (v2.1.0)

**Swarm:** when this release is picked up for execution, it is worked by swarm (section 5.1).

**Status.** Assigned, and flagged as the deferral candidate (sections 4.2 and 9).

**Goal.** Per-customer isolation and locked remote state, opt-in.

**Findings.** A2 (namespacing and GCS backend part).

**Items.**

1. First commit: fix the ignore rules so every runtime artefact under `deployments/**` is ignored. `*.tfstate` and `.plans/` already match there. `config/license_allocations.json` does not.
2. `deployments/<customer_id>/` namespacing for tfvars, state, plans, credential files and licence allocations. Today these sit at the repo root, and `main.tf:1027` writes `${path.module}/config/license_allocations.json`.
3. An opt-in GCS remote backend with locking. `versions.tf:1-17` holds only `required_version` and `required_providers`, and no `.tf` file mentions a backend. `RM-08` item 3 proposed an opt-in `backend.tf.example`. That fits: opt-in first, and existing root-level deployments keep working unchanged.
4. A documented, rehearsed migration procedure.

**Files.** `versions.tf` or a new `backend.tf.example`, `Makefile`, `main.tf` (line 1027 path), `scripts/_prism_config.py`, script path defaults in `scripts/status.py`, `scripts/configure.py`, `scripts/verify.py` and `scripts/allocate_licenses.py`, `.gitignore`, `bootstrap.sh`, `RUNBOOK.md`, `AGENTS.md`, `scripts/test_red.py`.

**Dependencies.** Release 5. One config module is far easier to make path-aware than three parsers.

**Swarm workstreams.**

| Workstream | Owns |
|---|---|
| a. Test author | `scripts/test_red.py` |
| b. Backend and paths in Terraform and Make | backend template or `versions.tf`, `main.tf`, `Makefile` |
| c. Path awareness in scripts | `scripts/_prism_config.py`, `scripts/status.py`, `scripts/configure.py`, `scripts/verify.py`, `scripts/allocate_licenses.py` |
| d. Ignore rules and procedure | `.gitignore`, `RUNBOOK.md`, `AGENTS.md`, `bootstrap.sh` |

**Test approach.**

- Two fixture deployments side by side. Assert that status, plans, credentials and licence files never cross.
- `git check-ignore` assertions for every runtime artefact path under `deployments/`.
- A root-level fixture still produces the same status output as before the release.

**Exit criteria.**

- Root-level deployments work unchanged.
- The migration procedure has been rehearsed on a sandbox, with the state backed up first.
- Changing the `main.tf:1027` path shows no deletion or replacement in a sandbox plan, or the path change is dropped.
- `AGENTS.md` is still at most 150 lines.

**Approval gates.** Push, PR open, PR merge, bucket creation, and each `terraform init -migrate-state`. Approval is per deployment. State is backed up before each migration.

**Rollback.** Migrate state back from the backup. Never delete the local copy during migration. A code revert alone does not move state back.

## 7. Alternatives considered

| Alternative | Shape | For | Against |
|---|---|---|---|
| Three waves (the stress-test's suggestion) | Wave 1: R1, R2, R3 CLI/CI. Wave 2: A3, D1, D2, D3, R3 DWD. Wave 3: A1, A2. | Fewer PRs and approvals. Simple story. | The urgent R2 fix waits on `main.tf` sensitivity work that needs plan evidence. One live-reproduction gate blocks six unrelated fixes in Wave 2. The small fail-closed guard waits behind the remote-backend work. Large PRs are harder to review independently. |
| Architecture first | Guardrails, Secrets, A1, then D1+D2, then A3+D3+R3 DWD, then A2. | The tfvars writeback and Stage 3 checks are written once on the new module. `determine_stage()` is gone before stage logic changes. | Known false-green verification and silent failures stay live during the largest refactor. A1 would refactor code before the behavioural tests from Releases 3 and 4 exist. |
| Four releases | Merge Releases 1+2 and 5+6. | Fewer gates. | Same problem as Wave 1. It also forces the state-migration decision into the config release. |
| Guardrails including R1 | One safety release with R1, R2, R3 CLI/CI and A2 fail-closed. | One of the two planning surveys noted this group is separable from the rest. | R1 needs a real `terraform plan` as evidence and carries a design risk (Release 2, known uncertainty). Keeping it apart lets R2 land without waiting. |

Two smaller ordering points where the planning surveys differed or left a choice open:

- **A1 before or after A3.** Doing A1 first avoids rewriting the `license_config_names` writeback once. The chosen order keeps correctness fixes ahead of the refactor and limits the rework with a seam (section 5.8).
- **Releases 3 and 4 could swap.** They are kept in this order because Release 3 needs no live GCP gate and Release 4's status logic depends on Release 3's exit codes.

Running Release 3 in parallel with Release 2 is possible only by splitting `scripts/configure.py` ownership by function. That breaks the exclusive file ownership rule, so it is not planned.

## 8. Out of scope and backlog

These appear in `docs/REVIEW_AND_ROADMAP.md` or surfaced during planning. They are outside A1-R3 and are not in any release.

- Binding saved plans to a SHA-256 digest of the tfvars file (`RM-04` item 2). `scripts/plan_guard.py` and `Makefile` have no `sha256` today.
- Variable `validation {}` blocks (`RM-08` item 1), beyond any admin email check that Release 4 chooses to add in Terraform.
- Splitting `main.tf` into modules (`RM-09`).
- Splitting `scripts/test_red.py` into domain suites (`RM-10`). The single test-author rule in section 5.1 manages the contention until then.
- A declarative connector registry (`RM-11`).
- Catalogue expansion (`RM-12`).
- Partial seat retraction (`DEPLOY-12`).
- Implementing drift detection behind `--deep` (`RM-07` item 2), unless the user chooses it in section 9.
- The stale `v1.0` banner at `Makefile:10`.

Old-doc items that the planning survey found already fixed are not re-planned. Its `DOC-*` items were not all checked.

## 9. Open decisions for the user

| # | Decision | Options | Team view |
|---|---|---|---|
| 1 | Approve the six-release cut | Six releases as above, or one of the alternatives in section 7 | Six releases |
| 2 | Credential loading approach (Release 2) | (a) Python-managed loading with `0600` files and no shell sourcing, as the stress-test proposed. (b) Keep shell sourcing and add `shlex.quote`, `os.open(..., 0o600)` and sourcing for all `.env.*` files, as `RM-03` proposed. | (a). It removes the injection class and gives a natural place to scope the token export at `Makefile:4`. It needs a read path for existing `.env.*` files. |
| 3 | `--deep` (Release 1) | (a) Remove the flag or make it fail loudly. (b) Implement drift detection with `terraform plan -detailed-exitcode`, as `RM-07` item 2 proposed. | (a) now. (b) is new scope and goes to the backlog. |
| 4 | Tagging | (a) Labels stay as names only. (b) Create git tags per release. | No view. The repo has no tags today. Tagging needs approval each time. |
| 5 | Defer Release 6? | (a) Keep it as the last release. (b) Defer it until there is a multi-customer or shared-operator need. | Assigned, with deferral reasonable. It needs decisions on bucket ownership and per-customer layout, and a migration approval per deployment. Release 1 already closes the unsafe corrupt-state path. |
| 6 | Sandbox for Releases 2, 4, 5 and 6, and for the optional Release 3 check | Name the project and deployment. They serve the gated plan, import, apply and migration rehearsals. Release 4 needs two fresh environments for its reproduction. | Needed before Release 2 starts |
| 7 | How the assistant is adopted (Release 4) | (a) The adoption step runs `terraform import` before the plan is made. (b) A `for_each` `import` block driven by a variable, so the import is part of the saved, guarded plan. This is understood to need Terraform 1.7 or later (from Terraform's documentation, not checked here), and `versions.tf:2` allows `>= 1.5.0`. CI already runs `1.14.8` (`.github/workflows/terraform.yml:25`). `plan_guard.py` should then print imports. (c) Stop managing the assistant in Terraform and configure it by REST. | (a). It automates the step the docs already give and needs no `.tf` change. (b) is the follow-up if the user wants no state change outside a saved plan. (c) only if the sandbox shows the import is unusable. It widens the split that A3 describes, and existing deployments would need the assistant removed from state under a gate. |
| 8 | Who may run the adoption on a real deployment (Release 4) | (a) The agent, inside `make plan-connectors`. (b) A human gate: `status.py` exits 2 and prints the import command. | (a). The import changes state only, and the guarded plan that follows shows the result before any apply. The user decides. |

## 10. Caveats

**Line references.** Every reference was read at `2c9496c`. Any new commit on `main` can move them. The orchestrator of each release re-checks them before writing the release spec.

**Corrections to the original finding text.** These came from the line-by-line re-check and are used above.

| Original | Corrected |
|---|---|
| Connectors "live in their own collections (`main.tf:23-63`)" | `connector_meta` spans `main.tf:19-64` |
| `update_tfvars()` at `configure.py:827-1097` | `:827-1096` |
| Stage 3 block at `status.py:720-781` | `:714-780` |
| `configure.py:1575-1578` | `:1575-1577` |
| `.github/workflows/terraform.yml:28-41` | `:28-40` |
| `make licenses` "neither configures auto-register nor writes `license_config_names` back" | True of the Make target. The flags `--configure-auto-register` and `--emit-tfvars` exist and are not wired in. `--emit-tfvars` only prints. |
| The Makefile "ignores `.env.confluence` / `.env.slack`" | True, and no script writes those files. `.env.workspace` is read but never written by a script. |
| `#` truncation at `configure.py:443`, `status.py:127` | Also at `verify.py:46` |
| `_error` handling at `status.py:338-365`, `configure.py:508-510` | A third skip at `status.py:720` |
| `resolve_hubspot_auth()` "writes `{"schema": "HubSpotV3"}`" | It writes nothing. It returns the params that the sync PATCH sends as `actionConfig.actionParams` (`scripts/configure.py:1758`, `:1811`, `:1830`). The `return base_params` line is `:1732`. |
| "Idempotent pre-apply check/import for `default_assistant`" | A check before the first Stage 3 plan finds nothing. The engine and the assistant are created in the same apply (`main.tf:951-952`, `main.tf:997-998`, `Makefile:54`). Release 4 item 1 gives the traced design. |

**Where the two planning surveys cite different ranges for the same code.** Both are consistent with the file. The difference is whether a comment or a function header is counted.

| Code | Range A | Range B | At baseline |
|---|---|---|---|
| Auth checks in `create_github_issues.sh` | 80-95 | 81-95 | Line 80 is a comment. Code runs 81-95. |
| Issue-script test in `test_red.py` | 2682-2714 | 2692-2714 | The test starts at 2682. The first subprocess call starts at 2693. |
| `_publish_and_enable_agent()` | 213-271 | 220-271 | The function starts at 213. The body starts at 220. |

**Behaviours inferred from source and not reproduced.** No code was run for this plan or for the findings behind it. Each of these must be reproduced at execution time, as a failing test or a gated sandbox observation, before the fix is accepted.

- `400` / `409` on creating `google_discovery_engine_assistant.default`. Not reproduced. Unlike the other items here, the repo's own troubleshooting text documents it (`RUNBOOK.md:260`, `PRACTITIONERS_GUIDE.md:662`, `AGENTS.md:134`), and the first two give a manual import command. Three more points are not known from source and decide the Release 4 design: when the backend creates `default_assistant`, what the plan shows after the import, and whether the failure occurs on every fresh apply. Release 4 item 1 starts with a gated sandbox reproduction that records all three.
- `terraform validate` being unable to reject a null `workspace_admin_email`, and cross-variable `validation` needing Terraform 1.9 or later (Release 4). Reasoned from documented Terraform behaviour, not run.
- `verify.py --wait` exiting 0 on the first iteration with an `INITIALIZING` connector. Reproducible offline with a fake server.
- Plaintext secrets in `terraform plan` output.
- `make status --json` returning exit code 2. Standard GNU Make behaviour, not run here.
- Shell breakage or injection through a `'` in a credential value.
- `#` inside a quoted tfvars value being truncated, and nested braces breaking `update_tfvars()`.
- The effect of `workspace_admin_email = null` on the People Directory connector.
- Corrupt state reporting Stage 1 and skipping the foreign-project guard.
- HubSpot `actionParams`. Not known: whether the API needs, tolerates or ignores `schema` and `auth_key`, and whether a PATCH with `updateMask=actionConfig` replaces the map Terraform set or merges into it. A failed PATCH only prints `[WARN]` today (`scripts/configure.py:1851-1855`), so the repo holds no evidence that the HubSpot sync succeeds. Release 3 item 7 is safe either way: it adds a pair Terraform already sends and removes nothing. If the optional sandbox run happens, GET the connector after the apply and after the sync, and run a second `terraform plan` to look for drift. With an empty `client_secret`, Terraform sends `""` (`main.tf:651`) and the script omits the key (`scripts/configure.py:1701-1702`). That difference is left as it is.
- A state change after `terraform plan -out` making the saved plan stale, and a failed apply leaving the already created engine in state (Release 4 item 1). Both are documented Terraform behaviour, not run.
- Make passing an inherited `GOOGLE_OAUTH_ACCESS_TOKEN` to every recipe (Release 2 token export test). Inferred from GNU Make's documented handling of environment variables, not run.
- Live issue creation by the test suite when `gh` is authenticated. **Do not reproduce this against the real repository.** Use a recording stub.

**Other limits.**

- Import support for the assistant resource was not exercised. The repo docs give an import command (`RUNBOOK.md:260`). The provider version locked in `.terraform.lock.hcl:5` is `7.46.1`. A text search of that provider's cached binary (an ignored file, read and not executed) finds an ID pattern that ends in `engines/<engine_id>/assistants/<assistant_id>`, which matches the shape of the command. That the provider uses this pattern for import is inferred. No import was run. Provider documentation was not consulted for the sensitivity of `params`.
- Nobody mapped which of the 17 test classes in `scripts/test_red.py` covers which finding. The test author of each release does this first.
- The file lists per release are an estimate of blast radius, not a design.
- Whether GitHub Actions exposes a usable token to the CI test step was not checked.
- `docs/REVIEW_AND_ROADMAP.md` was read in part only (section 2).
