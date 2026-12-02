# Changelog

All notable public changes are recorded here. EOS uses pre-1.0 alpha versions
while the CLI, registry format, and package layout are still stabilizing.

## 1.0.10-rc.4 - unreleased candidate

- Use the workspace as the project-discovery starting point when the caller does not supply `--cwd`.

## 1.0.10-rc.3 - historical candidate

- Accept Unicode hook input and keep prompt text out of subprocess arguments.
- Keep routing relevance separate from workspace preferences and restore explicit invention routing.
- Show a bound quality-gate receipt only after verification. Keep native agent stop signals separate from completed results.
- Check unrelated Python, JavaScript and Rust projects with the installed CLI during Windows setup acceptance.

## 1.0.10-rc.2 - historical candidate

Source candidate only. No release, tag or installer has been published for this version.

### Changed
- NEXUS Mission Control: eight inventory cards with labelled scope, searchable Skill Intelligence with lifecycle filters, Project Brain / Work Ledger, Quality Gate / Evidence and Promotion / Recovery panels, and a measured runtime footer. Host-reported gate PASS counts only when its digest matches an on-disk PASS artifact.
- Workspace `GATES.json` and `PROJECT_PROFILES.json` carry authority only after a human approves them
  (`eos trust approve`); gate artifacts are signed and bound to workspace, session, objective and a tree digest.
- PreToolUse guard for Claude Code and Codex; the OpenCode permission hook only tightens the host decision.
- Install transaction journal with undo of partial moves; `eos recover` no longer wedges after a double failure.
- The public registry ships the `eos` project only, with suites a public checkout can run.
- `agent_install.py` also generates four specialists (researcher, dependency-analyst, logic-reviewer, bug-hunter)
  beyond the nine roles in `AGENT_REGISTRY.json`.
- Releases 1.0.x between 0.2.6-alpha and this candidate are listed on the GitHub releases page.

## 0.2.6-alpha — first public release

This is the first source release intended for public distribution. Earlier alpha
builds were private and are not part of this repository's history.

### Added

- Apache License 2.0, `NOTICE`, and a third-party license inventory.
- Public architecture, security, acceptance, and contribution documentation.
- A generic project-registry template and sanitized gate authority.
- Clean-room replacements for the four shipped methodology skills:
  `fable-5-1`, `fable5-thinking`, `graph-engineering`, and `ai-inventor`.
- A provider-agnostic runtime adapter document that replaces vendor-specific
  adapter notes.
- macOS arm64 and Intel packaging paths in the release workflow, in addition to
  the Windows installer and portable archive.

### Changed

- Version bumped from the private 0.2.5 line to `0.2.6-alpha`.
- The project registry ships empty. Add your own projects with
  `eos workspace add` or the `new_project` router helper.
- Example tasks and tests use generic fixture projects instead of private ones.
- The public agent registry now lists all nine shipped specialist roles.
- The CLI package metadata now declares `Apache-2.0` and the public repository.

### Removed

- Vendor system-prompt text and both packaged copies of it.
- Course-derived reference files that could not be redistributed.
- Vendor-specific and internal adapter notes.
- Private project profiles, private gate interpreters, internal acceptance
  evidence, and old release notes.

### Preserved

- The mechanical quality gate and its command authority model.
- Gate artifacts, promotion checks, rollback, and install manifests.
- Deterministic routing, skill selection, and the nine specialist definitions.
- Nested orchestrator contracts, secret scanning, and host activation.
- FABLE/GRAPHIFY-compatible methodology concepts, rewritten as EOS material.
