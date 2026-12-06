# Acceptance record — 0.2.6-alpha

This file records the checks behind the public readiness claims. A claim is only
as good as the command and the artifact next to it. The release workflow re-runs
the core checks on the exact tagged commit; the run URL is recorded below once
the release is published.

## Readiness

| Claim | Verdict | Basis |
| --- | --- | --- |
| `CORE_READY` | **YES** | Release gate on commit `a5a7b9b` (run 39956508938) |
| `HOST_READY` | **YES** | Windows 11 + OpenCode 2.0.32 live permission harness (unchanged from 0.2.5) |
| `DISTRIBUTION_READY` | **YES** | Windows installer/portable and macOS arm64/Intel packages built in run 39956508938 |
| `PRODUCTION_READY` | **NO** | Alpha, unsigned, no notarization |

## Core checks

| Check | Command | Expected |
| --- | --- | --- |
| Routing regression | `python engine/router/route_tests.py` | 14 scenarios, registry scope, index dedupe, badge tamper PASS |
| Skill index | `python engine/tools/skill_index.py discover` | index and catalog written, no duplicate names |
| Activation plugin | `node engine/host-plugins/opencode/eos-activation.test.mjs` | all plugin cases PASS |
| Secret scan | `python engine/tools/secret_scan.py engine docs` | no findings; planted token detected in its own test |
| Gate self-test | `python engine/tools/release_gate.py selftest` | PASS and FAIL fixtures classified correctly |
| Orchestrator contracts | `python engine/tools/orchestrator_runtime.py selftest` | ADAPTER_ONLY and bounded execution cases PASS |
| Permission contracts | `python engine/tools/runtime_permissions.py check-contracts` | every role contract PASS |
| Agent dispatch | `python engine/tools/agent_dispatch_test.py` | nine roles resolve and dispatch |
| CLI build | `cargo build --release --manifest-path cli/Cargo.toml` | binary builds |
| CLI tests | `cargo test --manifest-path cli/Cargo.toml` | PASS |

## Distribution checks

| Check | Platform | Expected |
| --- | --- | --- |
| NSIS silent install | Windows | install, `eos doctor`, uninstall PASS |
| Portable archive | Windows | `eos.exe install --source .` PASS |
| Install manifest | Windows | every installed file hashed; uninstall removes only manifest files |
| Rollback | Windows | previous version restored after a forced update |
| Hash verification | All | `SHA256SUMS.txt` matches every asset |
| macOS arm64 archive | macOS | archive builds and contains the CLI, engine, and runtime |
| macOS Intel archive | macOS | archive builds when an Intel runner is available |

## Host checks

| Check | Environment | Expected |
| --- | --- | --- |
| OpenCode activation | Windows 11, OpenCode 2.0.32 | block injected once per user turn; no block on an empty session |
| Plan/Build permission harness | Windows 11, OpenCode 2.0.32 | 11/11 cases; implementer edits, verifier cannot |

The 0.2.6 release changes documentation, registry data, and skill content. It
does not change the host plugin's activation contract or the Rust permission
model. The live host transcript from the 0.2.5 build remains the evidence for
`HOST_READY`; a fresh 0.2.6 transcript is recorded when the release environment
is available.

## Release evidence

- Release run: https://github.com/shayan1019/engineering-os/actions/runs/39956508938
- Windows assets: EngineeringOS-Setup-0.2.6-alpha.exe, EngineeringOS-0.2.6-alpha-portable.zip, eos-0.2.6-alpha.exe
- macOS assets: built in the same run (arm64 and Intel)
- SHA-256 manifest: SHA256SUMS.txt on the release page
- Gate artifact: release-gate.json in the run artifacts

## Known limitations

- The packages are unsigned and macOS is not notarized.
- macOS Intel depends on GitHub-hosted Intel runner availability.
- The optional Ruflo provider remains `ADAPTER_ONLY`; no live third-party
  orchestrator execution is claimed.
- The secret scanner is a heuristic, not a guarantee.
- No desktop UI is included.

## Long-horizon scenarios

These run in `engine/tools/test_ceo.py` and are part of CI. None names a project.

| Scenario | What must hold |
| --- | --- |
| Task drift | An agent repeats earlier research and offers a keep-current decision without the comparison the item asks for. The message touches no open item, so the gate classes it `off_objective` and the CEO delegates; the decision alone cannot tick the item. |
| Wrong closure | Evidence about the EOS product (install, doctor, manifest) cannot tick or close an objective that is not about EOS. Evidence for one item cannot tick another. A session that does not own the objective cannot tick, close, block or abandon it. |
| Correction | A wrong tick or closure is undone with `objective reopen --reason`; the earlier evidence, author and time stay in `reopened` and in the append-only log. A resumed session takes over with `objective claim --reason`. |
| Progress | An item ticked with evidence that belongs to it is progress. Research, edits, test runs and recorded decisions are not progress on their own. |
| Stop | A short message that starts with a stop word ends the chain and abandons the owner's objective; a stop word inside a work request does not. |

## Accepted limitations (rc.31)

Each one is known, measured or reasoned about, and does not block delivery.

| Limit | Why it stays |
| --- | --- |
| Codex Stop gate needs the user's `/hooks` approval | The host requires it; EOS does not bypass it. The gate is wired and tested against the hook contract, not seen firing in Codex. |
| OpenCode real-model run | Quota-blocked. Continuation and repeat detection are verified against a real OpenCode server and a stub engine. |
| A paste with no words of the user's own opens an objective when it reads as a request | The user's own pasted request is a request. A paste that reads as a finished report opens nothing. A host that wraps pastes in another tag defeats the split. |
| `installs.jsonl`, approval files and the install lock sit in the user's EOS home | An agent that can write there outside the guard can reset the budget; the shell guard and runtime permissions deny agent writes to it, but this is not an OS boundary. |
| Pre-release versions sort after their final release in `state_prune.py` | Active and previous versions are always kept; only the extra versions retained can differ. |
| NEXUS frame rate under a real model session | Measured on the demo scene and under six idle-priority CPU burners (rc.49 below); not measured while a live host streams events for hours. |
| No automatic deletion of old versions | `state_prune.py` runs only when the user asks, dry run first. |

## User authority (rc.34)

The user's own prompt authorises the objective it opens. The grant is signed with the product's gate key and stored in the objective ledger, so it holds in a new session and after compaction. An agent-made objective carries none, a rewritten `objective.json` cannot forge one, and a reopened finished or abandoned objective loses it.

| Limit | Why it stays |
| --- | --- |
| Authority is per project, not per file | Any file of the project is judged by what the edit can do. Secrets, deploy and production configuration, and glob or folder scopes that reach them stay human-gated. |
| `objective block` is a nudge | It needs three words of evidence and refuses a bare risk class, but cannot prove a command ran. The Stop gate releases a blocked objective for a short time only; the agent can still abandon it, which drops the authority. |
| Permission-seeking is detected from the closing words | A question about a real account, a secret, a deploy or a security boundary is left alone on purpose; wording in other languages may be missed. |
| A claim moves the grant with the objective | `objective claim` needs a reason and keeps the authority, because the user's request is the same. |

### Authority limits found by the independent re-audit (rc.36)

| Limit | Status |
| --- | --- |
| The grant is signed with a key file in the user's EOS home | Claude/Codex shell calls that name the key, the grant writers or the prompt hook are denied (host_guard). The OpenCode plugin shell policy is regex analysis and does not yet carry the same deny; any process running as the same OS user can still read the key. Treat the signature as protection against hand-edited ledger files, not against code the agent runs as the user. |
| `objective.json` integrity is an unkeyed hash | A shell write to the evidence folder is not stopped by the Edit/Write gate; `done` and `abandon` now remove the grant, so a revived file carries none. |
| A short instruction grants six hours, per project | Removed by a stop message, `abandon` or `done`. It carries no file scope. |
| Permission-seeking nudge | Reads the last 3000 characters and stays silent when real accounts, secrets, deploy, merge/push/release, `rm -rf`, VPS or broker words appear. |

## Real-use defects found after rc.41 (rc.42 - rc.46)

Each row: the defect seen in real use, the root cause proven from real data, the fix and the regression that keeps it fixed.

| Defect (real use) | Root cause | Fix | Regression |
| --- | --- | --- | --- |
| Claude, Codex and OpenCode stopped the user with a prompt on commands EOS only could not read (sed script, quoting, "names EOS state") | The shell classifier answered `ask` for opacity alone | rc.42/43: no prompt for opacity unless the text names a trust or guard authority file; install, trust, ownership and write-gate asks stay | `test_host_guard` (opaque passes in every host, authority file still asks), `shell-policy.test.mjs` |
| Every write in a long BigHero session asked for an approved decision ("high-risk wording; critical never auto-approves") | The user's master directive was longer than 8000 characters, so no signed authority was recorded and the CRITICAL class was never lowered | rc.44: cap raised to 400000; a long directive carries the same signed 6 h authority | `test_ceo.UserAuthority.test_a_long_master_directive_carries_the_users_authority_too` |
| A Turkish website-design prompt selected debugging, code-review and brand skills | Turkish vocabulary map had 44 trading words; the dotless i split "tasarimi" into "tasar"+"m"; ranking was lexical so API/e2e skills outranked front-end skills; one front-end skill per need | rc.45: Turkish stem matching, dotless-i folding, UI-intent ranking, build + design skill pair, "page" alone no longer pulls docx | `test_skill_routing_turkish` (skipped where the skills are not installed) |
| `eos state prune` crashed reading the process list | `text=True` without an encoding decoded a non-cp1252 command line as cp1252 | rc.45: utf-8 with replacement, empty output tolerated | `test_state_prune` |
| NEXUS showed "catalog 6" for a session whose workspace holds 211 skills | NEXUS described the newest-by-time file in `state/skill-index`; the installed engine keeps one index per (version, workspace), so a scratch workspace with 6 skills hid the real one | rc.46: this engine version and observed workspaces first, largest index wins | `nexus/test_observer.InstalledIndexChoiceTest` |
| Unstable cargo test `a_failed_update_restores_every_byte` | Not reproduced in 52 runs; the snapshot helper could panic on a directory deleted in the background (known Windows transient) | rc.41+: helper skips vanishing directories | 6 full cargo runs 21/21 |

### Not proven (stated, not claimed)

| Item | Status |
| --- | --- |
| A selected skill is applied by the model | NOT_PROVEN as a guarantee (a model can still load a skill and ignore it). rc.49: the Stop hook asks once per request for selected skills that were neither loaded nor skipped with a reason; loading is the host Skill tool or a verified Read of a real SKILL.md (`mechanism=read-fallback`) |
| Interactive OpenCode TUI continuation | NOT_PROVEN in a driven TUI; 20 real `completion.gate_blocked` events exist in recorded OpenCode streams |
| Remote CI and release dry-run | NOT_PROVEN: GitHub Actions jobs do not start (account billing); local regression is complete |
| NEXUS 60 FPS under load, p95/p99 frame time | MEASURED in rc.49 (see below) |
| Acceptance matrix A-J on real projects with the three hosts | NOT_PROVEN as a full matrix; only the scenarios named in this table were exercised on real data |


### Independent review of rc.42 - rc.46 (rc.47 fixes)

A read-only reviewer found these in the rc.42-46 changes; each is closed in rc.47 with a test.

| Finding | Fix | Test |
| --- | --- | --- |
| The opacity waiver dropped the older list of EOS state paths (state, versions, config, workspaces registry, signing key) | The waiver never applies when the text names any of them | `test_host_guard` |
| A sed script with e, w, r, W, R, a script file or in-place editing (runs commands, writes files) was waived | Those sed forms keep the ask | `test_host_guard`, `shell-policy.test.mjs` |
| An unrelated ask joined by `;` with an opacity reason (`pip install ...; sed ...`) was swallowed | Waived only when every part of the reason is an opacity reason | `test_host_guard` |
| Long generated text (continuation summary, task notification, system reminder, hook feedback, subagent report) could mint signed authority or open an objective once the 8000 cap rose | Long text counts only when the host marked it as the user's paste; generated markers anywhere are refused; the dead 400000 constant is gone; objective opening uses the same rule | `test_ceo` |
| Turkish stems matched unrelated words (tasarruf, yazilim, hatirla, temas) | Explicit exception prefixes | `test_skill_routing_turkish` |
| UI-intent ranking penalised QA skills and boosted UI for backend prompts | Needs two UI core words; a task word that is a prefix of a plumbing skill name cancels the penalty | `test_skill_routing_turkish` |

Known and accepted: the JS and Python authority-file lists are still two copies (kept in step by this table and the tests); the unreadable-command waiver is a convenience, not a sandbox.


## Real-use acceptance and fixes (rc.48 - rc.50)

Real `claude -p` runs in isolated projects registered as EOS workspaces (p1 debug, p2 frontend design plus a follow-up request, p4 security), hooks from the installed engine.

| Observation (real data) | Root cause | Fix | Regression |
| --- | --- | --- | --- |
| 54 `skill.selected`, 0 `skill.loaded` across real Claude sessions | Selection was advice only; nothing asked the model again | Stop hook asks once per request (marker written first, so a failed write cannot cause an unbounded block) | `test_skill_gate` (gap, skip, namespace, no-stamp, marker) |
| Real p4 run: `skill.selected` -> `skill.load_requested` -> `Skill` call -> `skill.loaded code-review`; 1 of 2 selected skills loaded | The gate asks once per request | Documented limit | n/a |
| Real p2 run: `Skill` answered "Unknown skill" for `.agents/skills` content; the model could not satisfy the gate; the suggested `skill_usage.py skipped` command was blocked by host_guard | Host skill list does not include workspace `.agents/skills`; the command text named the engine `versions` path | Read of a real `SKILL.md` counts (`read-fallback`); `eos skills skipped\|used` launcher command; real run afterwards: both skills `skill.loaded` | `test_skill_gate.ReadFallback` |
| Installing from a source without `runtime/python` locked every guarded host tool (Bash, PowerShell, Write, Edit) | The installer accepted a system-Python version; host_guard fails closed without a bundled interpreter | Installer refuses to replace a bundled active version with one lacking `python.exe`; rollback verified | cargo `bundled_runtime_guard_tests` |
| Independent review and security audit of rc.49 | Forgeable evidence: any file named `skills/x/SKILL.md`, `--workspace` and `--path` unchecked, old evidence cleared the gate without a routed marker, `plugin:name` skills never matched | Read evidence only inside this workspace, user or engine skills folders; CLI confined to the current workspace and real skill folders; namespace stripped | `test_skill_gate` (forged and foreign files, scope, edges) |

### NEXUS measurement (rc.49 build, Windows, 12 logical CPUs)

| Scenario | FPS | Frame gap p50/p95/p99 | Paint cost p50/p95/p99 | CPU of machine | RAM |
| --- | --- | --- | --- | --- | --- |
| Animated demo, 27 s | 63.2 | 16.0 / 17.8 / 19.6 ms | 1.15 / 1.71 / 1.95 ms | 0.11% | 61 MB |
| Animated demo with six idle-priority CPU burners, 22 s | 64.0 | 16.2 / 17.8 / 19.2 ms | 1.10 / 1.57 / 1.84 ms | 0.01% | 58 MB |

Heartbeat gap maximum 254 ms is the 250 ms timer, not a freeze. The disconnected and live scenes do not animate by design.

### Still not proven

| Item | Status |
| --- | --- |
| Remote CI and release dry-run | NOT_PROVEN (GitHub Actions billing) |
| Full A-J matrix with Codex and OpenCode real model runs | NOT_PROVEN; only Claude Code ran the scenarios above |
| Data-analysis, long-running-task, recovery and missing-skill acquisition scenarios as real model runs | NOT_PROVEN |
| Headless runs could not execute tests (permission prompts), so p1/p2/p4 verification was static | Host limitation |
| A new project has an empty skill catalog until skills are placed in its `.agents/skills` | Design: the catalog is per workspace |

## rc.51–rc.55: non-blocking reform (2026-12-05)

Skills are advice. The Stop hook only observes: it writes `skill.not_used` / `completion.pending` telemetry and never prints a decision, continues a turn or demands evidence. OpenCode continuation is off unless `EOS_OPENCODE_CONTINUE=1`.

| Item | Result | Evidence |
|---|---|---|
| Stop hook never blocks (4 recommended skills unused, open ledger, broken record) | PASS | `test_skill_gate.py` StopNeverBlocks, `test_completion_gate.py` |
| Activation preflight refuses a candidate without NEXUS/runtime; install keeps last healthy version | PASS | `eos install` BLOCKED on a stripped candidate; cargo 25/25 |
| rc.55 installed, `doctor --product` PRODUCT READY | PASS | `eos version` = 1.0.10-rc.55 |
| Real Claude session, empty new project, library skills discovered without copying | PASS | p5: fixed bug, no Stop-hook text, events recorded |
| Real OpenCode session | PASS | fixed `app/calc.py`, test ok |
| Skill in another registered folder (scenario B) | PASS after router fix | description-corroborated short names now selected |
| Skill missing locally, acquired from internet (scenario C) | PARTIAL | search/fetch/vet ran against openai/plugins; verdict NEEDS_APPROVAL (license not verified); not installed without approval |
| Real Codex session | NOT_PROVEN | account usage limit reached |
| Guard crash on a vanished workspace path | FIXED | `test_host_guard.py` MissingWorkspace |
| Remote CI, A–J matrix remainder, resume/compaction, NEXUS low-resource smoke root cause | NOT_PROVEN | not run |

## rc.56–rc.60: acceptance runs and independent audit (2026-12-06)

Installed and active: 1.0.10-rc.60 (`eos doctor --product` PRODUCT READY). The running NEXUS is the rc.60 binary from the installed version.

| Scenario (real Claude Code session unless noted) | Result | Evidence |
|---|---|---|
| A premium responsive site | PASS (files written; not opened in a browser) | a_site, no Stop-hook text |
| B animated dashboard | PASS (files written; not opened in a browser) | b_dash |
| C backend/API (Flask) | PARTIAL | tests written, not run: active `python` has no Flask/pytest |
| C backend/API (stdlib, OpenCode) | PASS | 5 tests ran OK |
| D debugging (Claude, OpenCode) | PASS | tests green in both hosts |
| E data analysis | PASS | `csv-profiling` selected by the new `data` need, loaded by Read fallback (`skill.loaded`) |
| F security review and fix | PASS (fix not executed) | independent reviewer subagent started via the Agent tool |
| G missing skill from the internet | PASS | `react-best-practices` from vercel-labs/agent-skills@5a37a6329fba: frontmatter MIT + README MIT, verdict PASS, hash recorded; loaded by native Skill tool; rule `rerender-derived-state-no-effect` applied |
| H long multi-stage task | PASS | DESIGN.md, notes.py, tests (14 OK), README.md |
| I failed-test recovery | PASS | 3/3 tests green |
| J new request after delivery (`--resume`) | PASS | `search` added, 23 tests green, earlier tests still green |
| Skill scenarios 1, 2, 3 (local, other registered folder, internet) | PASS | p6/z_final, e_data, p8 |
| Real Codex session | NOT_PROVEN | account usage limit |

Behaviour observed, not a defect of the gate design: models seldom load a recommended skill on their own (loaded in 2 of ~10 sessions without an explicit request); specialists were started only when the prompt asked for independent review (`agent.started` seen in F, not in A/B/C/E/H).

NEXUS (smoke, 12 variants, isolated windows): idle default-size 64 FPS, p50 1.9 ms, p95 2.2 ms, p99 15.8 ms (frame-gap), CPU <=0.2 %, RAM 62-71 MB; low-resource 16 FPS by design (p99 62 ms). Under a bounded load (6 of 12 cores, BelowNormal): 64 FPS, p99 15.6-16 ms, CPU ~0 %. All variants PASS in both runs. Earlier smoke failures: the WindowsApps python stub was used as the interpreter (observed rc.48); with the real interpreter no run failed. One first-frame outlier at 150 % scale (up to 5.3 s on one idle run, 0.29 s on another) is unexplained.

Independent audit of rc.59 (reviewer, security-auditor, verifier subagents): verifier items 1-8 PASS (206 engine files identical to the installed copy, cargo 25/25); item 9 blocked by the guard. Fixed after the audit: blurb markup/instruction injection into `<eos-route>`, Turkish coverage in `catalog_cover`, unsupported `completion.pending` telemetry, UNC and unbounded library roots, broader privacy markers, smoke path passed via argv and `-B`, BOMs in VERSION/Cargo files. Not changed (accepted risk): the cross-workspace library shares unmarked skills by default; a skill declaring its own license in frontmatter passes vetting when the repository README agrees only if a human checked it (checked by hand for the one skill installed); preflight is Windows-only.

Still NOT_PROVEN: Codex runs, remote CI and main merge (billing block), session compaction, macOS/Linux preflight, OpenCode telemetry for the OpenCode runs.

## rc.61–rc.64: skill delivery, routing precision and remaining acceptance (2026-12-06)

Fixed: (1) skill text now reaches the model through the host's own channel (`UserPromptSubmit` additionalContext, `<eos-skill>` blocks, sanitised, top 2) and a stated need (`task-need:*`) is delivered before a phrase-map suggestion (a security task got `debugging-and-error-recovery` first; `security-and-hardening` is now first and was applied: the real run fixed all four planted flaws and ran the app with Flask). (2) The advice now carries a delegation plan (consult planners before building, a fresh reviewer/verifier after, fold findings in); it stays advice, the Stop hook never blocks. (3) `task-relevance` ignores words most catalog skills use (document frequency over the catalog), so `claude-api` no longer matches every REST task and `meeting-notes` no longer matches a notes application; two matched words still select (`vercel-react-best-practices`). Three new regression tests. (4) The weak Rust test is replaced by `smoke_with` tests that use a real interpreter (skipped, with a message, when none is found): a good tools dir passes (also with a quote in the path), a missing hook module is refused, a non-interpreter binary is refused. cargo 29/29.

Real runs (natural prompts, no skill or specialist names): A (landing page) and B (dashboard) checked in headless Chrome at 1440 px and 390/768 px (no horizontal overflow, readable, charts render after their animation); C/F in an isolated venv (Flask 3.1.3, pytest 9.2.0): todo API 11/11 tests, security task fixed SQL injection, `shell=True`, md5 and the hard-coded key and ran the app; resume: a second prompt in a resumed session kept one NEXUS stream (`session.resumed`, two `query.routed`), tests still green (8/8) and the CLI worked (J). OpenCode in a registered workspace: bug fixed and verified; NEXUS stream has real `agent.started/completed`, 5 tool pairs, no invented `skill.loaded` (no skill tool was used).

NEXUS first frame at 150 %: three smoke runs (run in parallel, so under load) did not reproduce the 5.3 s outlier; worst heartbeat gap 367 ms at 150 %, 255-290 ms elsewhere. The earlier outlier stays unexplained and is documented, not fixed.

Still NOT_PROVEN: Codex NEXUS telemetry (a real Codex task succeeded, but the global `~/.codex/hooks.json` is not in Codex's `hooks.state` trust list, so no hook ran and no stream was written; trusting hooks is the user's Codex setting and was not changed), specialists do not start in natural-prompt Claude runs (`agent.selected` only, no `agent.started`: the model decides; advice is given, not forced), `skill.used` is not produced automatically, session compaction (`/compact`) not run, remote CI and main merge (billing block), macOS/Linux preflight (Windows-only; Windows tests are not counted for other systems).

### rc.65: fixes from the independent review of rc.64
Reviewer, security-auditor and verifier ran on rc.64. Fixed in rc.65: registry lock is now an OS-level exclusive lock (the lock-file stale takeover could let two writers in); registry tests share one env mutex (they raced on `EOS_HOME`); `load_registry` retries read errors and only sets a file aside when it was read and does not parse; library skills marked private/internal/confidential are never delivered or pointed to (index and hook share `marked_private`); delivered skill text neutralises every `<`/`>`, strips control and invisible characters and validates the name; frontmatter is split on its closing `---` line, not the first `---`; the delegation plan only says "build it yourself" for building tasks; two matched words must both be non-generic; a failed catalog-frequency read is not cached. Regression: 0 failures (doctor run without the user's library, cargo 29/29 three times at 8 threads); installed rc.65 engine is hash-identical to the worktree; NEXUS restarted from rc.65.
Accepted, not changed: approval of a queued skill install is given by any later short "yes"; the fetch record is unsigned; README licence parsing accepts mixed statements; frequency filter is inactive for catalogs under 40 skills. The reviewer/auditor were not re-run on rc.65.



## rc.66-68 final closeout

Closed: a skill install is approved only by a typed yes that names the skill (vetted frontmatter name, 4+ letters, not an answer word) or quotes its 8-character code, in the same session, with no other words; the approval record carries an HMAC made with a key derived from the product signing key, is bound to manifest, skill and workspace, and is consumed on every attempt. Fetch records are signed. An unrecognised license file is UNKNOWN whatever the frontmatter says; mixed, restricted (commons clause, GPL family, non-commercial, dual) texts, several disagreeing license files and README statements with conditions are never accepted; a README cannot overrule a mixed repository LICENSE. fetch --ref must be on the default branch (compare API, fail closed). Small catalogs (under 40 skills) use a ubiquitous-word list and a quarter-of-catalog rule against name coincidences. One project identity per session: the workspace identity is used before the project a prompt happens to name, which had split one session across two ledgers ("no open objective" on closing). Context continuity: the real session transcript shows three automatic compactions; each was followed by a SessionStart resume event and the same discipline hash, and a hook-level test now proves the open objective and discipline text survive a compaction. Test-order pollution (module reload in test_gate_binding) fixed.

Accepted limits, stated plainly: the shell guard is a text check, not a sandbox. An agent that runs arbitrary code as the same OS user can call the approval or signing functions without naming them; the HMAC and the guard stop file forgery and the obvious paths only. A hard boundary needs an OS ACL or a separate process, which is outside this release. The Read tool is not covered by the write guard. Any ancestor commit of the default branch is accepted for fetch --ref. Specialists are started by the model; the hook only plans and records. Codex hooks stay untrusted until the user trusts them in Codex (not changed). macOS and Linux remain unverified. Remote CI is billing-blocked.

## rc.69 final fixes

- Two open objectives of one workspace (a routed project id and the workspace identity id) are folded with
  `work_state.py objective merge --from-project`: unfinished items are carried, the source's task, session and signed
  authority stay in `merged_from`, its log is untouched, a live foreign owner is refused. Applied once to the user's
  ledgers (backup in C:\tmp\ledger_backup_20261206).
- The shell guard lets strict read-only pipelines name tool functions; evaluation syntax, `sort`/`git`/pagers, escaped or
  unbalanced quotes, and any EOS state path or key glob stay refused. Still a text guard, not a sandbox.
- Natural prompt run (claude -p in an integrated scratch workspace): route, skill select/load, agent selected/started/
  stopped and an honest `skill.not_used` were recorded; the model dispatched the reviewer. Specialists remain model-started.
