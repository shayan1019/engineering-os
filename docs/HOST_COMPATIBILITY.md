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
| Completion gate: the turn is held while a fresh objective has unticked, unblocked items | **enforcing** (Stop hook `decision: block`, once per stop via `stop_hook_active`) | **enforcing** (same contract) | **advisory only**: the plugin has no way to refuse the end of a turn |

The gate is bounded: it ignores an objective older than four hours, never blocks twice in a row,
and fails open on any error. A real blocker (a person's approval, a security boundary, a quota, an
external dependency) is recorded with `work_state.py objective block --reason`, which releases the
gate; `abandon --reason` and `done --evidence` also release it. A host may stop calling the hook
or cap continuations on its own; EOS does not claim coordination it cannot force.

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
