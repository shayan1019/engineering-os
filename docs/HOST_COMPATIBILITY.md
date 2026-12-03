# Host compatibility matrix

EOS carries adapters for six AI coding hosts. This table lists what each adapter targets; it is not a verification claim.
Live, end-to-end verification is recorded per release in the release evidence, and no host is asserted verified for an unreleased candidate.

| Host | Binary | Adapter | Capabilities |
| --- | --- | --- | --- |
| OpenCode | `opencode` | present, not asserted for this release | subagents, skills, permissions, MCP, skill_discovery, native_activation |
| Claude Code | `claude` | present, not asserted for this release | subagents, skills, permissions, MCP, skill_discovery, native_activation |
| Cursor | `cursor` | present, not asserted for this release | subagents, skills, MCP, skill_discovery, native_activation |
| BLACKBOX AI | `blackbox` | present, not asserted for this release | subagents, skills, MCP, skill_discovery, native_activation |
| Codex | `codex` | present, not asserted for this release | skills, MCP, skill_discovery |
| Gemini CLI | `gemini` | present, not asserted for this release | subagents, skills, MCP, skill_discovery, native_activation |

## Capability notes

- **Cursor** is documented to support Agent Skills (`.agents/skills/`, `.cursor/skills/`) and custom subagents.
- **BLACKBOX CLI** is documented to support skills, MCP and multi-agent execution (`/multi-agent`).
- **Codex** is documented to support skills and MCP; subagent support varies by version.
- **Gemini CLI** is documented to support `activate_skill` and subagent delegation.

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

## OpenCode
- Activation: `engine/host-plugins/opencode/eos-activation.js`
- Agents: `.opencode/agents/` (project) or `~/.config/opencode/agents/` (global)
- Skills: `.opencode/skills/`, `.agents/skills/`
- Permissions: enforced by OpenCode's permission model
- Verification: recorded per release; not asserted for this candidate

## Claude Code
- Activation: `engine/tools/claude_route_hook.py` (UserPromptSubmit hook)
- Agents: `~/.claude/agents/<id>.md`
- Skills: `~/.claude/skills/<name>/SKILL.md`
- Permissions: declared in agent frontmatter, enforcement by Claude runtime
- Adapter: `engine/tools/claude_host.py`
- Status: adapter present; live verification not asserted for this release

## Cursor
- Activation: `.cursor/rules/` (rules + gate commands)
- Agents: custom subagents supported
- Skills: `.agents/skills/`, `.cursor/skills/` (auto-discovered)
- Adapter: rules-based (no subagent fleet)
- Status: adapter present; live verification not asserted for this release

## BLACKBOX AI
- Activation: declared by the adapter's capabilities in the table above; not verified for this release
- Agents: multi-agent execution (`/multi-agent`) as documented by the vendor
- Skills: as documented by the vendor
- Status: adapter present; live verification not asserted for this release

## Codex
- Activation: `.codex/agents/*.toml`
- Agents: TOML definitions
- Skills: repo-scoped
- Status: adapter present; live verification not asserted for this release

## Gemini CLI
- Activation: `activate_skill` mechanism
- Agents: subagent support
- Skills: depth-1 discovery
- Status: adapter present; live verification not asserted for this release

## Detection
Run `python engine/tools/host_detect.py` to check which hosts are available.
