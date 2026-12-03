# Host compatibility matrix

EOS supports six AI coding hosts. Each host has a versioned adapter contract.

| Host | Binary | Status | Capabilities |
| --- | --- | --- | --- |
| OpenCode | `opencode` | LIVE_VERIFIED | subagents, skills, permissions, MCP, skill_discovery, native_activation |
| Claude Code | `claude` | ADAPTER_READY | subagents, skills, permissions, MCP, skill_discovery, native_activation |
| Cursor | `cursor` | BLOCKED (not installed) | subagents, skills, MCP, skill_discovery, native_activation |
| BLACKBOX AI | `blackbox` | BLOCKED (not installed) | subagents, skills, MCP, skill_discovery, native_activation |
| Codex | `codex` | BLOCKED (not installed) | skills, MCP, skill_discovery |
| Gemini CLI | `gemini` | BLOCKED (not installed) | subagents, skills, MCP, skill_discovery, native_activation |

## Capability notes

- **Cursor** now supports Agent Skills (`.agents/skills/`, `.cursor/skills/`) and custom subagents.
- **BLACKBOX CLI** supports skills, MCP and multi-agent execution (`/multi-agent`).
- **Codex** supports skills and MCP; subagent support varies by version.
- **Gemini CLI** supports `activate_skill` and subagent delegation.

## Known limits of the shell write guard (Claude Code, Codex)

Ownership of a work task is enforced for Edit/Write and, since 1.0.10-rc.13, for shell
commands. The shell part reads the command text; it is not a sandbox.

| Case | Result |
| --- | --- |
| Command names a file in an owned workspace (redirect, cp, mv, tee, sed -i, Copy-Item) | questioned (Codex: denied) |
| Effects cannot be named (inline code, scripts, git checkout, curl -o, robocopy, here-documents) | questioned when the working directory or the text names an owned workspace |
| Script writes into the workspace without the cwd or text naming it | not seen |
| Build/test runners writing where their flags say | not seen |
| Run-time built paths, environment variables, 8.3 names, junctions | not resolved |
| Session sharing the owner's id (sub-agents) | treated as the owner |
| Owner idle longer than the stale limit | no longer blocks shell writes (recovery path) |
| Node.js missing | only a single plain read command passes unquestioned |
| Unreadable work-state record | counts as owned |

The prompt shows only the start of the owning session id.

## Long-horizon continuity and the completion gate

| Mechanism | Claude Code | Codex | OpenCode |
| --- | --- | --- | --- |
| Open objective and recently delivered work offered at session start, resume, compaction, model switch | yes (SessionStart hook) | yes (SessionStart hook) | context only, per activation block |
| Same ledger on every prompt (no "continue" needed) | yes | yes | context only |
| Completion gate: a stop is answered with the pending items while a fresh objective has unticked, unblocked items | **progress-aware continuation** (Stop hook `decision: block`; repeated while each round ticks items, writes files or records decisions) | **progress-aware continuation** (same contract) | **opt-in continuation** (`EOS_OPENCODE_CONTINUE=1`): on `session.idle` the plugin asks the same engine check and sends the reason back with `client.session.promptAsync`; no way to refuse the end of a turn |

The gate is bounded. It applies only to the session that owns the objective (another session in the
same project is never held), ignores an objective not touched for four hours, does not override a
short user message that says stop (OpenCode: a user abort is final until the next user message), and
fails open on any error or unreadable or future timestamp. A continuation repeats only while it makes
progress: two rounds in a row with nothing ticked, written or decided, or the same closing message
again, end the chain and the stall is reported to NEXUS (`completion.gate_stalled`). The second round
tells the agent not to repeat the same analysis and to change approach, delegate to a specialist or
record the real blocker. A real blocker (a person's approval, a security boundary, a quota, an external
dependency) is recorded with `work_state.py objective block --reason`; it releases the gate for four
hours and is shown in the ledger, so an invented blocker stays visible. `abandon --reason` and
`done --evidence` also release it. A broken objective record is reported (`completion.gate_unavailable`)
instead of being skipped silently. A host may stop calling the hook or cap continuations itself (Claude
Code stops after eight blocks in a row); EOS does not claim coordination it cannot force. The objective
is owned by the session that last wrote it; after a host assigns a new session id the gate stays off
until that session writes to the objective.

OpenCode continuation is **not verified in a live OpenCode session** and is therefore off by default:
OpenCode's own reports describe `session.idle` firing while the loop is still busy and `promptAsync`
being best-effort. It is covered by a mocked-client test only (`eos-activation.test.mjs`, case 9).

## Skill acquisition

`engine/tools/skill_acquire.py` extends Skill Intelligence; it does not add a second catalog. The local
catalog is asked first and a skill that already covers the task is never downloaded. Search matches
public repository listings locally (`anthropics/skills`, `obra/superpowers`, `vercel-labs/skills`,
`openai/plugins`), so no task text or project detail leaves the machine. A candidate is pinned to one
commit SHA, staged, hashed per file and vetted (license, frontmatter, size, binaries, scripts and
dependency files, hidden or UTF-16 text, prompt-injection and EOS-override wording, secrets). The
fetch record is written beside the staged tree, not inside it, and pins the file hashes: a skill cannot
vouch for itself, files changed after fetch or after vetting are rejected, and `.eos-*` files shipped by
a skill are rejected. `PASS` installs by itself;
scripts, an unverified license or an unlisted source need the user's approval; anything else is
rejected. Existing skills are never overwritten, and `remove` only rolls back skills it installed. The
installed skill lands in `.agents/skills` with a provenance record; the host loads it from there and may
need a new session if it caches its skill list.

`PASS` means the checks found nothing; it does not mean the content is safe. The checks are pattern
based and a skill is text the model will follow, so third-party skills stay a trust decision.

## OpenCode
- Activation: `engine/host-plugins/opencode/eos-activation.js`
- Agents: `.opencode/agents/` (project) or `~/.config/opencode/agents/` (global)
- Skills: `.opencode/skills/`, `.agents/skills/`
- Permissions: enforced by OpenCode's permission model
- Verified: 11/11 live permission tests, nested delegation fixture

## Claude Code
- Activation: `engine/tools/claude_route_hook.py` (UserPromptSubmit hook)
- Agents: `~/.claude/agents/<id>.md`
- Skills: `~/.claude/skills/<name>/SKILL.md`
- Permissions: declared in agent frontmatter, enforcement by Claude runtime
- Adapter: `engine/tools/claude_host.py`
- Status: adapter installed, live verification pending

## Cursor
- Activation: `.cursor/rules/` (rules + gate commands)
- Agents: custom subagents supported
- Skills: `.agents/skills/`, `.cursor/skills/` (auto-discovered)
- Adapter: rules-based (no subagent fleet)
- Status: BLOCKED (Cursor not installed)

## BLACKBOX AI
- Activation: TBD (skill/MCP support confirmed)
- Agents: `/multi-agent` support
- Skills: supported
- Status: BLOCKED (BLACKBOX not installed)

## Codex
- Activation: `.codex/agents/*.toml`
- Agents: TOML definitions
- Skills: repo-scoped
- Status: BLOCKED (Codex not installed)

## Gemini CLI
- Activation: `activate_skill` mechanism
- Agents: subagent support
- Skills: depth-1 discovery
- Status: BLOCKED (Gemini not installed)

## Detection
Run `python engine/tools/host_detect.py` to check which hosts are available.
