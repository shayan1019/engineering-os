// EOS write guard for OpenCode V2.
//
// Why this file is separate from eos-activation.js
// ------------------------------------------------
// Activation injects context. This file can *deny a tool call*. Keeping them
// apart means a broken enforcement hook cannot silently take always-on
// activation down with it, and an activation regression cannot silently disable
// the write guard.
//
// What it enforces
// ----------------
// 1. `write`, `edit`, `patch`, `multiedit`, `apply_patch` are refused unless an
//    APPROVED_FOR_EDIT (or IMPLEMENTED) Engineering Decision Record covers the
//    target path for this workspace.
// 2. Shell commands that can write are classified before execution. A command
//    that is not provably read-only is refused. This closes the "use python -c
//    to write the file" bypass that a path check on `write` alone would leave.
// 3. Every decision is appended to .agents/evidence/tools/<session>.jsonl, so
//    "the tool ran" is evidenced, not claimed.
//
// What it deliberately does not do
// --------------------------------
// It does not create decisions, does not approve them, and does not run tests.
// It reports BLOCKED when the engine or the hook surface is missing; it never
// pretends to enforce something it cannot.
//
// Host API (OpenCode V2, verified shape used by eos-activation.js)
// ---------------------------------------------------------------
// ctx.session.hook(name, fn), ctx.tool.hook(name, fn), ctx.permission.hook(name, fn).
// Registration is feature-detected. A missing surface is recorded as
// `hook_unavailable`, never as success.

import { spawn, spawnSync } from "node:child_process"
import { appendFileSync, mkdirSync, existsSync, readFileSync, realpathSync } from "node:fs"
import { createHash } from "node:crypto"
import { basename, dirname, join, resolve, sep, isAbsolute } from "node:path"
import { tmpdir } from "node:os"

// A bound on a hung engine, not a performance target: expiry is always DENY, so
// it has to exceed a cold-cache check of a large project (measured: 32 s).
const TIMEOUT_MS = 90000
const CACHE_MS = 1500
const MAX_REASON = 400

const WRITE_TOOLS = new Set([
  "write", "edit", "patch", "multiedit", "apply_patch", "write_file",
  "edit_file", "create_file", "str_replace_editor",
])

const READ_TOOLS = new Set(["read", "read_file"])

const SHELL_TOOLS = new Set(["bash", "shell", "sh", "zsh", "powershell", "pwsh", "terminal"])

// A command is read-only only when it matches this list. Everything else is
// refused: a false allow writes a file, a false deny asks a human.
const READ_ONLY_PREFIXES = [
  "git status", "git diff", "git log", "git show", "git branch", "git rev-parse",
  "git ls-files", "git remote -v",
  "pytest", "python -m pytest", "python -m unittest",
  "rg ", "rg", "grep ", "find ", "ls", "dir", "pwd", "cat ", "type ",
  "Get-Content", "Get-ChildItem", "Select-String", "Test-Path", "Measure-Object",
  // EOS state tools write only under .agents/evidence or .agents/registry. They
  // are the mechanism that authorises a project write, so blocking them would
  // make the guard self-locking (observed and fixed on 2026-11-20).
  // Tools that accept an arbitrary output path (impact --out, pytest_delta
  // --baseline, team run, model_probe invoke) are deliberately NOT in this list:
  // an allowlisted tool that can write anywhere is a bypass.
  "python .agents/tools/decision.py",
  "python .agents/tools/auto_decision.py",
  "python .agents/tools/project_map.py",
  "python .agents/tools/skill_usage.py",
  "python .agents/tools/recovery.py",
  "python .agents/tools/work_state.py",
  "python .agents/tools/preflight.py",
  "python .agents/tools/post_write.py",
  "python .agents/tools/write_gate.py",
  "python .agents/tools/plugin_install.py",
  "python engineering-os/engine/tools/plugin_install.py",
  "python .agents/tools/challenge.py",
  "python .agents/tools/quality_gate.py",
  "python .agents/tools/impact.py",
  "python .agents/tools/team.py",
  "python .agents/tools/workspace.py",
  "python .agents/tools/tool_evidence.py",
  "python .agents/tools/completion.py",
  "python .agents/tools/ship.py",
  "python .agents/tools/model_probe.py",
  "python .agents/tools/scope_install.py",
  "python .agents/router/route_task.py",
  "python .agents/tools/secret_scan.py",
  "python .agents/tools/graph_freshness.py",
  "python .agents/tools/route_task.py",
  "python .agents/tools/skill_index.py",
  "python .agents/tools/eos_activate.py",
  "python .agents/tools/runtime_permissions.py",
  "node --test", "node --version", "cargo test", "cargo build",
]

// Allowed prefixes that still have a forbidden argument. `impact.py --out`
// can overwrite any file; `graph_freshness.py invalidate` deletes the cache.
const DENIED_ARGS = [
  { prefix: "python .agents/tools/impact.py", token: "--out" },
  { prefix: "python .agents/tools/graph_freshness.py", token: "invalidate" },
  { prefix: "python .agents/tools/team.py", token: " run --plan" },
  { prefix: "python .agents/tools/scope_install.py", token: "scope_install.py install" },
  { prefix: "python .agents/tools/scope_install.py", token: "scope_install.py uninstall" },
  { prefix: "python .agents/tools/workspace.py", token: "scope set" },
]

const WRITE_PATTERNS = [
  /(?<![-=])>{1,2}(?![>=&])/,      // redirection, but not ->, =>, 2>&1 or >>
  /\bSet-Content\b/i, /\bAdd-Content\b/i, /\bOut-File\b/i, /\bNew-Item\b/i,
  /\bRemove-Item\b/i, /\bMove-Item\b/i, /\bCopy-Item\b/i, /\bRename-Item\b/i,
  /\bdel\s+/i, /\brm\s+/i, /\bmv\s+/i, /\bcp\s+/i, /\btee\b/i, /\bsed\s+-i\b/i,
  /\bgit\s+(add|commit|push|reset|checkout|clean|stash|merge|rebase)\b/i,
  /\bpip\s+install\b/i, /\bnpm\s+(install|uninstall|run\s+build)\b/i,
  /\bpython\s+-c\b/i, /\bpython\s+-m\s+pip\b/i, /\bnode\s+-e\b/i,
  /\bpowershell(\.exe)?\b/i, /\bcmd(\.exe)?\s+\/[ck]\b/i,
  /\bInvoke-Expression\b/i, /\biex\b/i,
]

function sha256(text) {
  return createHash("sha256").update(String(text)).digest("hex").toUpperCase()
}

function now() {
  return new Date().toISOString()
}

function workspaceOf(ctx, fallback) {
  const directory = ctx && ctx.location && ctx.location.directory
  return directory ? resolve(directory) : resolve(fallback || process.cwd())
}

// ENGINE-RESOLVER BEGIN
// This block is identical in eos-guard.js and eos-activation.js (a test enforces
// it). It is duplicated because the host loads every file in the plugin
// directory as a plugin, so a shared helper module cannot live there.
//
// Order, and nothing else:
//   1. <workspace>/.agents     a development control plane a person approved
//                             (EOS_HOME/state/trust.json, `eos trust approve --dev-engine`)
//   2. EOS_ENGINE              explicit operator override
//   3. EOS_HOME/config.json    active_version, verified against its manifest
// A managed mirror (.eos-install.json) is never run: the verified active
// engine runs, and `notice` reports a stale mirror. Anything invalid returns
// `problem` and an empty engine. There is no fallback to another installed
// version: running an engine nobody activated is worse than refusing to run.
const VERSION_NAME = /^[0-9A-Za-z][0-9A-Za-z._+-]*$/
const samePath = (a, b) => {
  const left = realpathSync.native(a)
  const right = realpathSync.native(b)
  return process.platform === "win32" ? left.toLowerCase() === right.toLowerCase() : left === right
}
const readJson = (path) => JSON.parse(readFileSync(path, "utf8").replace(/^\uFEFF/, ""))
const digest = (data) => createHash("sha256").update(data).digest("hex").toUpperCase()

function usablePython(candidate) {
  if (!candidate) return false
  try {
    const probe = spawnSync(candidate, ["-c", "import sys; print(sys.version_info[0])"], {
      windowsHide: true, timeout: 1500, encoding: "utf8",
    })
    return probe.status === 0 && /^3\s*$/.test(String(probe.stdout || "").trim())
  } catch { return false }
}

function systemPython() {
  const configured = process.env.EOS_PYTHON || ""
  if (configured && isAbsolute(configured)) return configured
  const candidates = configured ? [configured] : []
  if (process.platform === "win32") {
    try {
      const located = spawnSync("where.exe", ["python"], { windowsHide: true, encoding: "utf8",
        cwd: process.env.SystemRoot || "C:\\Windows" })
      candidates.push(...String(located.stdout || "").split(/\r?\n/).map((line) => line.trim()).filter(Boolean))
    } catch {}
  }
  candidates.push(process.platform === "win32" ? "python" : "python3")
  return candidates.find(usablePython) || candidates[0]
}

function runtimePython(prefix) {
  return join(prefix, "runtime", "python", process.platform === "win32" ? "python.exe" : "bin/python3")
}

function activeEngine(home, verifyTools = true) {
  if (existsSync(join(home, "state", "activation-txn.json"))) {
    throw new Error("an EOS version change was interrupted; run: eos recover")
  }
  let config
  try {
    config = readJson(join(home, "config.json"))
  } catch (error) {
    throw new Error(`config.json is missing or invalid: ${error.message}`)
  }
  const active = config && config.active_version
  if (typeof active !== "string" || !VERSION_NAME.test(active)) {
    throw new Error("config.json has no valid active_version")
  }
  const records = (Array.isArray(config.versions) ? config.versions : [])
    .filter((item) => item && item.version === active)
  if (records.length !== 1) {
    throw new Error(`config.json has ${records.length} record(s) for active_version ${active}`)
  }
  const dir = join(home, "versions", active)
  if (!samePath(String(records[0].dir), dir)) {
    throw new Error(`active_version ${active} is not recorded at ${dir}`)
  }
  const manifest = readJson(join(dir, "install-manifest.json"))
  if (manifest.version !== active || !Array.isArray(manifest.entries)) {
    throw new Error(`install manifest does not describe ${active}`)
  }
  const entries = manifest.entries.filter((item) => String(item.rel).startsWith("engine/"))
  const feed = entries.map((item) => `${item.rel.slice(7)}:${item.sha256}\n`).join("")
  if (digest(feed) !== String(records[0].engine_manifest_sha256).toUpperCase()) {
    throw new Error(`install manifest hash does not match config.json for ${active}`)
  }
  if (!verifyTools) return { engine: join(dir, "engine"), entries }
  for (const item of entries) {
    if (!/^engine\/(tools|router)\/[^/]+\.py$/.test(item.rel)) continue
    if (digest(readFileSync(join(dir, item.rel))) !== item.sha256) {
      throw new Error(`installed engine file was changed: ${item.rel}`)
    }
  }
  let python = process.env.EOS_PYTHON || ""
  if (!python && manifest.runtime_mode === "bundled") {
    python = runtimePython(dir)
    if (!existsSync(python)) throw new Error(`bundled runtime is missing for ${active}`)
  }
  return { engine: join(dir, "engine"), python: python || systemPython(), source: "active_version", version: active, entries }
}

// A repository cannot approve itself: the record lives outside every workspace.
function devEngineApproved(workspace, home) {
  try {
    const real = realpathSync.native(workspace).replace(/\\/g, "/").replace(/\/+$/, "")
    const key = process.platform === "win32" ? real.toLowerCase() : real
    const record = readJson(join(home, "state", "trust.json"))
    return record.schema === 1 && record.workspaces?.[key]?.dev_engine === true
  } catch { return false }
}

// A mirror is never executed: Python would import any file planted beside the
// verified ones. Its engine files are only compared, to report staleness.
function managedCopy(local, home) {
  if (!existsSync(join(local, ".eos-install.json"))) return null
  const active = activeEngine(home)
  const differs = active.entries
    .filter((item) => /^engine\/(tools|router)\/[^/]+\.py$/.test(item.rel))
    .find((item) => {
      try { return digest(readFileSync(join(local, item.rel.slice(7)))) !== item.sha256 } catch { return true }
    })
  if (!differs) return active
  return { ...active, notice: `workspace engine copy is stale (${differs.rel.slice(7)} differs from ` +
    `${active.version}); the active engine is used. Run: eos install --local "${local}" --force` }
}

function locateEngine(workspace) {
  let notice = ""
  try {
    const local = workspace ? join(workspace, ".agents") : ""
    const home = process.env.EOS_HOME || join(process.env.USERPROFILE || process.env.HOME || "", ".eos")
    if (local && ["decision.py", "eos_activate.py"].some((name) => existsSync(join(local, "tools", name)))) {
      const managed = managedCopy(local, home)
      if (managed) return managed
      if (!devEngineApproved(workspace, home)) {
        notice = "this workspace's .agents code is not an approved development engine and was not " +
          `run; a person approves it with: eos trust approve --dev-engine --workspace "${workspace}"`
      }
    }
    if (local && !notice && ["decision.py", "eos_activate.py"].some((name) => existsSync(join(local, "tools", name)))) {
      const bundled = [
        join(workspace, "runtime", "python", process.platform === "win32" ? "python.exe" : "bin/python3"),
        join(workspace, "engineering-os", "runtime", "python", process.platform === "win32" ? "python.exe" : "bin/python3"),
      ].find((candidate) => existsSync(candidate))
      return { engine: local, python: bundled || systemPython(), source: bundled ? "workspace-bundled" : "workspace", version: "" }
    }
    const override = process.env.EOS_ENGINE
    if (override) {
      if (!["decision.py", "eos_activate.py"].every((name) => existsSync(join(override, "tools", name)))) {
        throw new Error(`EOS_ENGINE is not an EOS engine: ${override}`)
      }
      const bundled = runtimePython(dirname(resolve(override)))
      const python = process.env.EOS_PYTHON || (existsSync(bundled) ? bundled : systemPython())
      return { engine: override, python, source: "EOS_ENGINE", version: "", ...(notice && { notice }) }
    }
    return { ...activeEngine(home), ...(notice && { notice }) }
  } catch (error) {
    return { engine: "", python: "", source: "", version: "", problem: [notice, error.message].filter(Boolean).join("; ") }
  }
}
// ENGINE-RESOLVER END

export function resolveEngine(workspace) {
  return locateEngine(workspace)
}

function pythonArgs(engine, workspace, session) {
  const args = [join(engine, "tools", "decision.py"), "require-edit", "--json",
    "--workspace", workspace]
  if (session) args.push("--session", String(session))
  return args
}

/**
 * Run `decision.py require-edit` and read the last JSON line.
 * A missing engine, a crash or a timeout is DENY, never ALLOW: the guard must
 * fail closed.
 */
function askEngine(engine, python, workspace, path, session, timeoutMs = TIMEOUT_MS) {
  return new Promise((resolvePromise) => {
    let settled = false
    const done = (value) => {
      if (!settled) {
        settled = true
        resolvePromise(value)
      }
    }
    let child
    try {
      child = spawn(python, [...pythonArgs(engine, workspace, session), "--path", path], {
        cwd: workspace, windowsHide: true, stdio: ["ignore", "pipe", "pipe"],
      })
    } catch (error) {
      done({ ok: false, reasons: [`engine spawn failed: ${error.message}`] })
      return
    }
    let out = ""
    let err = ""
    const timer = setTimeout(() => {
      try { child.kill() } catch {}
      done({ ok: false, reasons: [`decision engine timed out after ${timeoutMs}ms`] })
    }, timeoutMs)
    child.stdout.on("data", (chunk) => { if (out.length < 100000) out += chunk.toString() })
    child.stderr.on("data", (chunk) => { if (err.length < 4000) err += chunk.toString() })
    child.on("error", (error) => {
      clearTimeout(timer)
      done({ ok: false, reasons: [`engine error: ${error.message}`] })
    })
    child.on("close", (code) => {
      clearTimeout(timer)
      const lines = out.trim().split(/\r?\n/).filter(Boolean)
      for (let index = lines.length - 1; index >= 0; index -= 1) {
        try {
          const parsed = JSON.parse(lines[index])
          if (parsed && typeof parsed.ok === "boolean") {
            done({ ...parsed, exit_code: code })
            return
          }
        } catch {
          // not the JSON line
        }
      }
      done({ ok: false, reasons: [`engine produced no decision (exit ${code}) ${err}`.slice(0, MAX_REASON)] })
    })
  })
}

function sessionKey(input) {
  const id = input && typeof input.sessionID === "string" ? input.sessionID : ""
  return id || "default"
}

/**
 * Prepare an Engineering Decision Record for one path, automatically.
 * Only ATOMIC is auto-approved by the engine; STANDARD returns approved=false
 * and CRITICAL always requires a human. The guard never invents an approval.
 */
function askAutoDecision(engine, python, workspace, task, path, session, timeoutMs = TIMEOUT_MS) {
  return new Promise((resolvePromise) => {
    let settled = false
    const done = (value) => {
      if (!settled) {
        settled = true
        resolvePromise(value)
      }
    }
    let child
    try {
      child = spawn(python, [
        join(engine, "tools", "auto_decision.py"), "prepare",
        "--workspace", workspace, "--task", String(task).slice(0, 4000),
        "--scope", path, "--session", String(session || ""), "--approve", "--json",
      ], { cwd: workspace, windowsHide: true, stdio: ["ignore", "pipe", "pipe"] })
    } catch (error) {
      done({ ok: false, reasons: [`auto decision spawn failed: ${error.message}`] })
      return
    }
    let out = ""
    let err = ""
    const timer = setTimeout(() => {
      try { child.kill() } catch {}
      done({ ok: false, reasons: ["auto decision timed out"] })
    }, timeoutMs)
    child.stdout.on("data", (chunk) => { if (out.length < 100000) out += chunk.toString() })
    child.stderr.on("data", (chunk) => { if (err.length < 4000) err += chunk.toString() })
    child.on("error", (error) => {
      clearTimeout(timer)
      done({ ok: false, reasons: [`auto decision error: ${error.message}`] })
    })
    child.on("close", () => {
      clearTimeout(timer)
      const lines = out.trim().split(/\r?\n/).filter(Boolean)
      for (let index = lines.length - 1; index >= 0; index -= 1) {
        try {
          const parsed = JSON.parse(lines[index])
          if (parsed && typeof parsed.approved === "boolean") {
            done({ ok: parsed.approved, decision: parsed.decision, risk: parsed.risk,
                   reasons: parsed.reasons || parsed.problems || [], next: parsed.next || "",
                   state: parsed.state })
            return
          }
        } catch {
          // not the JSON line
        }
      }
      done({ ok: false, reasons: [`auto decision produced no JSON ${err}`.slice(0, MAX_REASON)] })
    })
  })
}

function askWriteGate(engine, python, workspace, path, session, timeoutMs = TIMEOUT_MS) {
  return new Promise((resolvePromise) => {
    let settled = false
    const done = (value) => {
      if (!settled) {
        settled = true
        resolvePromise(value)
      }
    }
    let child
    try {
      child = spawn(python, [
        join(engine, "tools", "write_gate.py"), "check",
        "--workspace", workspace, "--path", path,
        "--session", String(session || ""), "--json",
      ], { cwd: workspace, windowsHide: true, stdio: ["ignore", "pipe", "pipe"] })
    } catch (error) {
      done({ allow: false, needs_decision: false, reasons: [`write gate spawn failed: ${error.message}`] })
      return
    }
    let out = ""
    let err = ""
    const timer = setTimeout(() => {
      try { child.kill() } catch {}
      done({ allow: false, needs_decision: false, reasons: ["write gate timed out"] })
    }, timeoutMs)
    child.stdout.on("data", (chunk) => { if (out.length < 100000) out += chunk.toString() })
    child.stderr.on("data", (chunk) => { if (err.length < 4000) err += chunk.toString() })
    child.on("error", (error) => {
      clearTimeout(timer)
      done({ allow: false, needs_decision: false, reasons: [`write gate error: ${error.message}`] })
    })
    child.on("close", () => {
      clearTimeout(timer)
      const lines = out.trim().split(/\r?\n/).filter(Boolean)
      for (let index = lines.length - 1; index >= 0; index -= 1) {
        try {
          const parsed = JSON.parse(lines[index])
          if (parsed && typeof parsed.allow === "boolean") {
            done({ ...parsed, reasons: parsed.reasons || [] })
            return
          }
        } catch {
          // not the JSON line
        }
      }
      done({ allow: false, needs_decision: false,
             reasons: [`write gate produced no JSON ${err}`.slice(0, MAX_REASON)] })
    })
  })
}

function runTool(engine, python, workspace, script, args, timeoutMs = TIMEOUT_MS) {
  return new Promise((resolvePromise) => {
    let settled = false
    const done = (value) => {
      if (!settled) {
        settled = true
        resolvePromise(value)
      }
    }
    let child
    try {
      child = spawn(python, [join(engine, "tools", script), ...args],
        { cwd: workspace, windowsHide: true, stdio: ["ignore", "pipe", "pipe"] })
    } catch (error) {
      done({ ok: false, reason: `${script} spawn failed: ${error.message}` })
      return
    }
    let out = ""
    let err = ""
    const timer = setTimeout(() => {
      try { child.kill() } catch {}
      done({ ok: false, reason: `${script} timed out` })
    }, timeoutMs)
    child.stdout.on("data", (chunk) => { if (out.length < 100000) out += chunk.toString() })
    child.stderr.on("data", (chunk) => { if (err.length < 4000) err += chunk.toString() })
    child.on("error", (error) => {
      clearTimeout(timer)
      done({ ok: false, reason: `${script} error: ${error.message}` })
    })
    child.on("close", (code) => {
      clearTimeout(timer)
      done({ ok: code === 0, code, out: out.slice(0, 2000), reason: err.slice(0, MAX_REASON) })
    })
  })
}

function recordBlocked(engine, python, workspace, session, path, reasons, decision,
                       mapState, mapSha) {
  const reason = (Array.isArray(reasons) ? reasons.join("; ") : String(reasons || ""))
    .slice(0, 2000)
  return runTool(engine, python, workspace, "work_state.py", [
    "record-blocked", "--workspace", workspace, "--path", path,
    "--session", String(session || ""), "--reason", reason || "write denied",
    "--decision", String(decision || ""), "--map-state", String(mapState || ""),
    "--map-sha", String(mapSha || ""), "--json",
  ])
}

function recordChange(engine, python, workspace, decision, path, session) {
  return runTool(engine, python, workspace, "decision.py", [
    "record-change", "--workspace", workspace, "--id", String(decision),
    "--file", path, "--session", String(session || ""), "--json",
  ])
}

function touchWrite(engine, python, workspace, path, session, timeoutMs = TIMEOUT_MS) {
  // The post-write must be awaited: the next gate check has to see the map the
  // write produced, not the map from before it (0.3.4).
  return new Promise((resolvePromise) => {
    let settled = false
    let child
    const done = (value) => {
      if (!settled) { settled = true; resolvePromise(value) }
    }
    try {
      child = spawn(python, [
        join(engine, "tools", "post_write.py"), "touch", "--json",
        "--workspace", workspace, "--path", path, "--session", String(session || ""),
      ], { cwd: workspace, windowsHide: true })
    } catch (error) {
      done({ ok: false, reason: `post-write failed: ${error.message}` })
      return
    }
    const timer = setTimeout(() => {
      done({ ok: false, reason: "post-write timeout" })
      try { child.kill() } catch { /* already gone */ }
    }, timeoutMs)
    let out = ""
    child.stdout.on("data", (chunk) => { if (out.length < 100000) out += chunk.toString() })
    child.on("error", (error) => {
      clearTimeout(timer)
      done({ ok: false, reason: `post-write failed: ${error.message}` })
    })
    child.on("close", (code) => {
      clearTimeout(timer)
      const lines = out.trim().split(/\r?\n/).filter(Boolean)
      for (let index = lines.length - 1; index >= 0; index -= 1) {
        try {
          const parsed = JSON.parse(lines[index])
          if (parsed && typeof parsed.ok === "boolean") {
            done({ ...parsed, ok: code === 0 && parsed.ok === true })
            return
          }
        } catch {
          // not the JSON line
        }
      }
      done({ ok: false, reason: `post-write produced no JSON (rc=${code})` })
    })
  })
}

/**
 * Record a completed ATOMIC write as closed work-state history.
 *
 * This runs only after `post_write` succeeded. It never starts an open task, so
 * a second session is not locked out; work_state.py owns the OS lock and the
 * idempotency check. A failure here is evidence, not a failed write.
 */
function recordAtomic(engine, python, workspace, pending, touched, session,
                      timeoutMs = TIMEOUT_MS) {
  if (!pending || !pending.decision || pending.risk !== "ATOMIC") {
    return Promise.resolve({ ok: true, status: "skipped",
                             reason: "not an ATOMIC decision" })
  }
  if (!touched || !touched.ok || !touched.project) {
    return Promise.resolve({ ok: false, status: "failed",
                             reason: "post-write did not produce a project" })
  }
  return new Promise((resolvePromise) => {
    let settled = false
    let child
    const done = (value) => {
      if (!settled) { settled = true; resolvePromise(value) }
    }
    try {
      child = spawn(python, [
        join(engine, "tools", "work_state.py"), "record-atomic", "--json",
        "--workspace", workspace, "--project", touched.project,
        "--task", String(pending.task || "").slice(0, 4000),
        "--session", String(session || ""), "--decision", String(pending.decision),
        "--file", String(pending.path || ""),
        "--map-state", String(touched.map_state || ""),
      ], { cwd: workspace, windowsHide: true, stdio: ["ignore", "pipe", "pipe"] })
    } catch (error) {
      done({ ok: false, status: "failed", reason: `work-state spawn failed: ${error.message}` })
      return
    }
    let out = ""
    let err = ""
    const timer = setTimeout(() => {
      try { child.kill() } catch {}
      done({ ok: false, status: "failed", reason: "work-state record timed out" })
    }, timeoutMs)
    child.stdout.on("data", (chunk) => { if (out.length < 100000) out += chunk.toString() })
    child.stderr.on("data", (chunk) => { if (err.length < 4000) err += chunk.toString() })
    child.on("error", (error) => {
      clearTimeout(timer)
      done({ ok: false, status: "failed", reason: `work-state error: ${error.message}` })
    })
    child.on("close", (code) => {
      clearTimeout(timer)
      const lines = out.trim().split(/\r?\n/).filter(Boolean)
      for (let index = lines.length - 1; index >= 0; index -= 1) {
        try {
          const parsed = JSON.parse(lines[index])
          if (parsed && typeof parsed.ok === "boolean") {
            done({ ...parsed, ok: code === 0 && parsed.ok === true })
            return
          }
        } catch {
          // not the JSON line
        }
      }
      done({ ok: false, status: "failed",
             reason: `work-state produced no JSON (rc=${code}) ${err}`.slice(0, MAX_REASON) })
    })
  })
}

function toolFailed(output) {
  // The host may report a failed tool either as an object or as text. A write
  // that did not succeed must not touch the map or create a closed work state.
  const value = output || {}
  if (value.error) return true
  const text = typeof value.output === "string" ? value.output.trim() : ""
  return /^(error\b|failed\b|permission\.rejected\b)/i.test(text)
}

function writeTarget(tool, args) {
  const value = args || {}
  const candidate = value.filePath ?? value.file_path ?? value.path ?? value.file ??
    value.target ?? value.filename
  if (typeof candidate === "string" && candidate.trim()) return candidate.trim()
  return ""
}

function shellCommand(args) {
  const value = args || {}
  const candidate = value.command ?? value.cmd ?? value.script
  if (typeof candidate === "string") return candidate
  if (Array.isArray(candidate)) return candidate.join(" ")
  return ""
}

const SAFE_READ_VERBS = new Set([
  "echo", "printf", "pwd", "ls", "dir", "cat", "type", "head", "tail", "wc",
  "find", "findstr", "rg", "grep", "where", "which", "whoami", "hostname",
  "date", "sort", "uniq", "diff", "cmp", "file", "stat", "du", "df",
  "printenv", "uname", "true", "false", "ping", "test",
])

const SAFE_PS_VERBS = new Set([
  "get-content", "get-childitem", "get-item", "get-command", "get-location",
  "get-date", "get-process", "get-service", "get-help", "get-member",
  "get-filehash", "get-acl", "get-itemproperty", "get-volume", "get-psdrive",
  "select-string", "select-object", "where-object", "foreach-object",
  "test-path", "measure-object", "resolve-path", "split-path", "join-path",
  "format-table", "format-list", "format-hex", "out-string", "sort-object",
  "write-output", "write-host", "start-sleep", "test-connection",
  // Pure parsers and shapers: they read the pipeline and write the pipeline.
  "convertfrom-json", "convertto-json", "convertfrom-csv", "convertto-csv", "group-object",
  "compare-object", "get-unique", "format-wide", "format-custom",
])

const WRITE_VERBS = new Set([
  "set-content", "add-content", "out-file", "new-item", "remove-item",
  "move-item", "copy-item", "rename-item", "clear-content", "set-item",
  "set-itemproperty", "new-itemproperty", "remove-itemproperty", "tee-object",
  "del", "erase", "rm", "rmdir", "rd", "mv", "move", "cp", "copy", "mkdir",
  "md", "tee", "touch", "truncate", "chmod", "chown", "icacls", "attrib",
  "cacls", "takeown",
])

const DESTRUCTIVE_VERBS = new Set([
  "remove-item", "del", "erase", "rm", "rmdir", "rd", "move-item", "mv",
  "move", "rename-item", "ren", "clear-content", "set-item", "set-itemproperty",
  "remove-itemproperty", "chmod", "chown", "icacls", "attrib", "cacls",
  "takeown", "truncate",
])

const SAFE_GIT = new Set([
  "status", "diff", "log", "show", "rev-parse", "ls-files", "describe",
  "blame", "shortlog", "reflog",
])

const RISKY_GIT = new Set([
  "add", "commit", "push", "fetch", "pull", "checkout", "switch", "restore",
  "merge", "rebase", "cherry-pick", "revert", "stash", "tag", "rm", "mv",
  "apply", "am", "format-patch",
])

const DENY_GIT = new Set(["reset", "clean", "filter-branch", "gc"])

const NETWORK_VERBS = new Set([
  "curl", "wget", "iwr", "irm", "invoke-webrequest", "invoke-restmethod",
  "ssh", "scp", "sftp", "ftp", "nc", "netcat", "telnet", "winget", "choco",
  "scoop", "pip", "pip3",
])

const EXECUTABLE_RE = /\.(?:exe|bat|cmd|ps1|com)$/i

const PROTECTED_RE =
  /(^|[/\\])(?:\.opencode[/\\](?:plugin|plugins)|\.agents[/\\](?:tools|registry|core)|eos-guard\.js|eos-activation\.js|GATES\.json|PROJECT_PROFILES\.json|write_gate\.py|post_write\.py|work_state\.py|decision\.py|auto_decision\.py|ship\.py|plugin_install\.py|scope_install\.py|\.eos-install\.json|workspace_trust\.py|\.eos[/\\](?:state|versions|bin|inactive)|\.eos[/\\](?:config|scope)\.json)/i

function shellVerdict(effect, reason, targets = [], extra = {}) {
  return {
    effect,
    allow: effect === "allow",
    ask: effect === "ask",
    deny: effect === "deny",
    reason,
    targets: [...new Set((targets || []).filter(Boolean))],
    ...extra,
  }
}

function unquote(value) {
  const text = String(value || "")
  if ((text.startsWith('"') && text.endsWith('"')) ||
      (text.startsWith("'") && text.endsWith("'"))) {
    return text.slice(1, -1)
  }
  return text
}

function basenameWord(token) {
  return unquote(token).replace(/\\/g, "/").split("/").pop().toLowerCase()
}

function verbName(token) {
  let name = basenameWord(token).replace(/^@/, "")
  for (const ext of [".exe", ".cmd", ".bat", ".ps1", ".com"]) {
    if (name.endsWith(ext)) {
      name = name.slice(0, -ext.length)
      break
    }
  }
  return name
}

function splitTokens(text) {
  const out = []
  let current = ""
  let quote = ""
  for (let index = 0; index < text.length; index += 1) {
    const ch = text[index]
    if (quote) {
      current += ch
      if (ch === quote && text[index - 1] !== "\\") quote = ""
      continue
    }
    if (ch === '"' || ch === "'") {
      quote = ch
      current += ch
      continue
    }
    if (/\s/.test(ch)) {
      if (current) {
        out.push(current)
        current = ""
      }
      continue
    }
    current += ch
  }
  if (current) out.push(current)
  return out
}

/**
 * True when the shells this check stands for would read the command differently:
 * a backslash right before a quote (an escape in bash, a path character in
 * PowerShell), or a quote that is never closed (a `#` comment with an
 * apostrophe, a here-document). Such a command is never judged by its parts.
 */
function ambiguousQuoting(text) {
  const source = String(text || "")
  let quote = ""
  for (let index = 0; index < source.length; index += 1) {
    const ch = source[index]
    if (quote === "'") {
      if (ch === "'") quote = ""
      continue
    }
    if (ch === "\\" && /["']/.test(source[index + 1] || "")) return true
    if (quote === '"') {
      if (ch === '"') quote = ""
      continue
    }
    if (ch === "#" && (index === 0 || /[\s;&|(){}<>]/.test(source[index - 1]))) return true
    if (ch === '"' || ch === "'") quote = ch
  }
  return quote !== ""
}

/**
 * A sed command that can only print or substitute. An address or a command
 * letter (w, e, r ...) can write a file or run a program, so anything outside
 * these two shapes is not read-only.
 */
// Every file `sed -i` edits: all operands, minus the script when it is the first operand.
function sedFiles(args) {
  const items = positionals(args)
  const scripted = args.some((word) => /^(-e|-f|--expression|--file)/.test(String(word)))
  return scripted ? items : items.slice(1)
}

function sedReadOnly(args, allowInPlace = false) {
  const values = args.map(bare)
  const scripts = []
  const rest = []
  let expressions = false
  for (let index = 0; index < values.length; index += 1) {
    const value = values[index]
    if (/^-(n|E|r|s|u|z)+$/.test(value) || /^--(quiet|silent|regexp-extended)$/.test(value)) continue
    if (allowInPlace && /^(-i[^\s=]*|--in-place(=.*)?)$/.test(value)) continue
    if (value === "-e") { expressions = true; scripts.push(values[index + 1] || "\0"); index += 1; continue }
    // Anything else that starts with a dash (--expression, -f, -s ...) can name a script or a file
    // the check does not see, wherever on the line it appears.
    if (value.startsWith("-") && value !== "-") return false
    rest.push(value)
  }
  // With -e, every other word is a file; without it, the first is the script.
  if (!expressions && rest.length) scripts.push(rest.shift())
  const strict = /^(\d+|\$|\/[^/\\;{}]*\/)?(,(\d+|\$|\/[^/\\;{}]*\/))?(p|s([/|#,])[^\\/|#,;{}]*\5[^\\/|#,;{}]*\5[gpiI0-9]*)$/
  return scripts.length > 0 && scripts.every((script) => strict.test(script.trim()))
}

function splitShell(text) {
  const parts = []
  let current = ""
  let quote = ""
  // A trailing backslash continues the line; any other newline ends a command.
  text = String(text).replace(/\s\\\r?\n/g, " ")
  for (let index = 0; index < text.length; index += 1) {
    const ch = text[index]
    if (quote) {
      current += ch
      if (ch === quote && text[index - 1] !== "\\") quote = ""
      continue
    }
    if (ch === "\n" || ch === "\r") {
      parts.push(current)
      current = ""
      continue
    }
    if (ch === '"' || ch === "'") {
      quote = ch
      current += ch
      continue
    }
    if (ch === "&" && text[index + 1] === "&") {
      parts.push(current)
      current = ""
      index += 1
      continue
    }
    if (ch === "|" && text[index + 1] === "|") {
      parts.push(current)
      current = ""
      index += 1
      continue
    }
    if (ch === ";" || ch === "|") {
      parts.push(current)
      current = ""
      continue
    }
    if (ch === "&" && text[index + 1] !== "&" &&
        text[index - 1] !== ">" && text[index - 1] !== "<") {
      parts.push(current)
      current = ""
      continue
    }
    current += ch
  }
  parts.push(current)
  return parts.map((part) => part.trim()).filter(Boolean)
}

function unwrapShell(segment) {
  let text = segment.trim().replace(/^&\s*/, "")
  let opaque = false
  for (let depth = 0; depth < 4; depth += 1) {
    const words = splitTokens(text)
    if (!words.length) break
    const head = basenameWord(words[0])
    if (!["cmd", "cmd.exe", "powershell", "powershell.exe", "pwsh", "pwsh.exe",
      "bash", "bash.exe", "sh", "sh.exe"].includes(head)) break
    const index = words.findIndex((word, position) => position > 0 &&
      (/^\/(c|k)$/i.test(unquote(word)) ||
       /^-(c|command|encodedcommand)$/i.test(unquote(word))))
    if (index < 0) break
    const flag = unquote(words[index]).toLowerCase()
    if (flag === "-encodedcommand" || flag === "-e") {
      opaque = true
      break
    }
    const inner = words.slice(index + 1).map(unquote).join(" ").trim()
    if (!inner) break
    text = inner
  }
  return { text, opaque }
}

function operatorText(text) {
  return String(text || "").replace(/"[^"]*"|'[^']*'/g, '""')
}

const NULL_SINKS = new Set(["$null", "/dev/null", "nul"])

/**
 * Every file an unquoted `>` or `>>` writes. The operator is located outside
 * quotes and its target is then read with them, so `>"path"` is a target like
 * any other. An operator whose target cannot be read yields "" for itself.
 */
function findRedirections(text) {
  const source = String(text || "")
  const targets = []
  let quote = ""
  for (let index = 0; index < source.length; index += 1) {
    const ch = source[index]
    if (quote) {
      if (ch === quote && source[index - 1] !== "\\") quote = ""
      continue
    }
    if (ch === "\\" && /["']/.test(source[index + 1] || "")) { index += 1; continue }
    if (ch === '"' || ch === "'") { quote = ch; continue }
    if (ch !== ">") continue
    let at = index + 1
    if (source[at] === ">" || source[at] === "|") at += 1
    if (source[at] === "&") {
      // `2>&1` duplicates a descriptor; `>& file` writes a file.
      if (/^&[0-9-]/.test(source.slice(at))) { index = at; continue }
      at += 1
    }
    while (/\s/.test(source[at] || "")) at += 1
    let target = ""
    let inner = ""
    for (; at < source.length; at += 1) {
      const next = source[at]
      if (inner) {
        if (next === inner) inner = ""
        else target += next
        continue
      }
      if (next === '"' || next === "'") { inner = next; continue }
      if (/[\s|;&<>]/.test(next)) break
      target += next
    }
    if (!NULL_SINKS.has(target.toLowerCase())) targets.push(target)
    index = at - 1
  }
  return targets
}

// In a managed workspace the engine mirror and its marker are written only by
// `eos install --local`: an agent that could edit them could change what runs.
function managed(workspace) {
  return Boolean(workspace) && existsSync(join(workspace, ".agents", ".eos-install.json"))
}

// The real path of a target that may not exist yet: links and short names in the
// existing part are resolved, NTFS stream and trailing-dot spellings removed.
function realTarget(workspace, target) {
  const cleaned = String(target).replace(/::\$data$/i, "").replace(/\\/g, "/")
    .split("/").map((part) => (/^\.+$/.test(part) ? part : part.replace(/[. ]+$/, ""))).join("/")
  let head = resolve(workspace, cleaned)
  const tail = []
  while (head !== dirname(head) && !existsSync(head)) {
    tail.unshift(basename(head))
    head = dirname(head)
  }
  try { head = realpathSync.native(head) } catch {}
  return join(head, ...tail).replace(/\\/g, "/").toLowerCase()
}

function mirrorSurface(workspace, target) {
  if (!managed(workspace) || !target) return false
  const full = realTarget(workspace, target)
  const mirror = realTarget(workspace, ".agents") + "/"
  return full.startsWith(mirror) && /^(tools(\/|$)|router(\/|$)|\.eos-install\.json$)/.test(full.slice(mirror.length))
}

const MIRROR_REASON = "the managed engine mirror is updated only by: eos install --local .agents --force"
const READERS = new Set(["cat", "type", "gc", "get-content", "rg", "grep", "findstr", "select-string", "ls", "dir",
  "gci", "get-childitem", "head", "tail", "test-path", "get-item", "get-filehash", "sha256sum", "wc", "git"])

const bare = (token) => String(token).replace(/["'`]/g, "")

// Every argument of a command is a possible target: a writer that touches the
// mirror anywhere is refused, whichever position names it.
function mirrorCommand(workspace, words, redirects) {
  if (!managed(workspace)) return null
  const head = bare(words[0] || "").toLowerCase()
  const values = words.slice(1).map((word) => bare(word).replace(/^--?[A-Za-z-]+[=:]/, "")).filter(Boolean)
  if (["cd", "chdir", "set-location", "sl", "pushd", "push-location"].includes(head)
      && values.some((value) => /(^|\/)\.agents(\/|$)/i.test(realTarget(workspace, value) + "/"))) {
    return { effect: "deny", reason: "changing into the managed mirror hides what a relative path means" }
  }
  const touched = values.filter((value) => mirrorSurface(workspace, value))
  if (redirects.some((target) => mirrorSurface(workspace, bare(target)))) {
    return { effect: "deny", reason: MIRROR_REASON }
  }
  if (!touched.length) return null
  if (/^(python[0-9.]*|py|node|pwsh|powershell)(\.exe)?$/.test(head)) {
    return { effect: "ask", reason: "runs a script from the workspace mirror, which is not verified code" }
  }
  if (!redirects.length && READERS.has(head) && (head !== "git"
      || (/^(status|diff|log|show|ls-files)$/.test(values[0] || "")
          && !words.some((word) => /^--(output|ext-diff)/i.test(bare(word)))))) {
    return null
  }
  return { effect: "deny", reason: MIRROR_REASON }
}

// Auto-allowed only as the exact tokens: any other spelling is parsed
// differently by the shell or the CLI than by this check.
function localInstallOnly(workspace, words) {
  const tokens = words.map(bare)
  if (tokens.length === 5 && tokens[4] === "--force") tokens.pop()
  if (tokens.length !== 4 || tokens[2] !== "--local") return false
  if (!workspace) return tokens[3].replace(/\\/g, "/").endsWith(".agents")
  return realTarget(workspace, tokens[3]) === realTarget(workspace, ".agents")
}

function protectedPath(target) {
  return PROTECTED_RE.test(String(target || "").replace(/\\/g, "/"))
}

function insideWorkspace(workspace, target) {
  if (!workspace) return true
  if (!target || String(target).startsWith("~")) return false
  const root = resolve(workspace)
  const absolute = resolve(workspace, unquote(target))
  return absolute === root || absolute.startsWith(root + sep)
}

function optionValue(args, names) {
  for (let index = 0; index < args.length; index += 1) {
    const value = unquote(args[index])
    const lower = value.toLowerCase()
    if (names.includes(lower) && index + 1 < args.length) {
      return unquote(args[index + 1])
    }
    for (const name of names) {
      if (lower.startsWith(name + ":") || lower.startsWith(name + "=")) {
        return value.slice(name.length + 1)
      }
    }
  }
  return ""
}

function positionals(args) {
  return args.map(unquote).filter((value) => value && !value.startsWith("-"))
}

// Parameters whose value is content or a mode, never a path.
const NON_PATH_FLAGS = new Set(["-value", "-encoding", "-itemtype", "-type", "-filter", "-include", "-exclude",
  "-erroraction", "-delimiter", "-width", "-inputobject"])

function operands(args) {
  const found = []
  const values = args.map(unquote)
  for (let index = 0; index < values.length; index += 1) {
    const value = values[index]
    if (!value) continue
    const named = value.match(/^--?[A-Za-z-]+[:=](.*)$/)
    if (named) {
      if (!NON_PATH_FLAGS.has(value.split(/[:=]/)[0].toLowerCase()) && named[1]) found.push(unquote(named[1]))
      continue
    }
    if (value.startsWith("-")) {
      if (NON_PATH_FLAGS.has(value.toLowerCase())) index += 1
      continue
    }
    if (/^\d?>/.test(value)) continue
    found.push(value)
  }
  return found
}

function targetsForVerb(verb, args) {
  const values = args.map(unquote)
  const all = operands(args)
  if (["set-content", "add-content", "out-file", "clear-content", "set-item", "set-itemproperty",
    "new-itemproperty", "remove-itemproperty", "tee-object"].includes(verb)) {
    const option = optionValue(values, ["-path", "-filepath", "-literalpath"])
    // With a named path, a leftover positional is content, not another target.
    return option ? [option] : all.slice(0, 1)
  }
  if (["copy-item", "copy", "cp", "move-item", "move", "mv"].includes(verb)) {
    const moving = ["move-item", "move", "mv"].includes(verb)
    const glued = values.map((value) => value.match(/^-t(.+)$/)).find(Boolean)
    const abbreviated = values.findIndex((value) => /^-des(t(i(n(a(t(i(o(n)?)?)?)?)?)?)?)?$/i.test(value))
    const named = glued ? glued[1] : abbreviated >= 0 ? values[abbreviated + 1] || ""
      : optionValue(values, ["-destination", "-t", "--target-directory"])
    // A move changes its sources too; a copy changes only where it puts things.
    if (named) return moving ? [...all.filter((value) => value !== named), named] : [named]
    if (values.some((value) => /^-(destination|t|-target-directory)$/i.test(value)) || abbreviated >= 0) return []
    return moving ? all : all.length > 1 ? all.slice(-1) : all
  }
  if (["chmod", "chown", "cacls", "attrib"].includes(verb)) {
    return all.filter((value) => !/^([0-7]{3,4}|[ugoa]*[+=-][rwxst]+|[+-][rash]|[\w.-]+:[\w.-]*)$/i.test(value))
  }
  if (["icacls", "takeown"].includes(verb)) return all.slice(0, 1)
  return all
}

// A pattern, a variable or a list names files this check cannot see.
const notLiteral = (target) => /[*?\[\]{}$%,]/.test(String(target)) || String(target).startsWith("~")

// Removing or replacing a folder takes everything below it along.
function holdsMirror(workspace, target) {
  if (!managed(workspace) || !target || notLiteral(target)) return false
  const full = realTarget(workspace, target).replace(/\/+$/, "")
  return (realTarget(workspace, ".agents") + "/").startsWith(full + "/")
}

function targetVerdict(targets, workspace, reason, destructive = false) {
  if ((targets || []).some((target) => mirrorSurface(workspace, target))
      || (destructive && (targets || []).some((target) => holdsMirror(workspace, target)))) {
    return shellVerdict("deny", MIRROR_REASON)
  }
  const list = [...new Set((targets || []).filter(Boolean))]
  for (const target of list) {
    if (protectedPath(target)) {
      return shellVerdict("deny", `protected EOS path: ${target}`, list)
    }
  }
  // No `targets` in the verdict: an approved record must never cover these.
  if (!list.length || list.some(notLiteral)) {
    return shellVerdict("ask", `${reason}: target is not inspectable`, [])
  }
  if (list.some((target) => !insideWorkspace(workspace, target))) {
    return shellVerdict("ask",
      `${reason}: target is outside the workspace (explicit approval required)`, list)
  }
  return shellVerdict("ask",
    `${reason}: ${list[0]} requires approval or an approved EDR`, list,
    { destructive })
}

function deniedArgument(lower) {
  for (const rule of DENIED_ARGS) {
    if ((lower === rule.prefix || lower.startsWith(rule.prefix + " ")) &&
        lower.includes(rule.token)) {
      return rule
    }
  }
  return null
}

function trustedPrefix(lower) {
  for (const prefix of READ_ONLY_PREFIXES) {
    const value = prefix.toLowerCase()
    if (lower === value || lower.startsWith(value + " ")) return prefix
  }
  return ""
}

function scriptBlockVerdict(text, workspace) {
  const match = text.match(/\{([\s\S]*)\}/)
  if (!match) return null
  const block = match[1].replace(/"[^"]*"|'[^']*'/g, "")
  const hit = block.match(
    /\b(Set-Content|Add-Content|Out-File|New-Item|Remove-Item|Move-Item|Copy-Item|Rename-Item|del|rm|mv|cp|tee|git\s+(?:add|commit|push|reset|clean|checkout|stash|merge|rebase)|Invoke-Expression|iex)\b/i,
  )
  if (!hit) return null
  if (protectedPath(block)) {
    return shellVerdict("deny", "protected EOS path inside a script block", [])
  }
  return shellVerdict("ask",
    `script block contains ${hit[1]} and requires approval`, [])
}

function gitVerdict(args, workspace) {
  const values = args.map(unquote)
  const parts = positionals(values).map((value) => value.toLowerCase())
  const sub = parts[0] || ""
  const raw = values.join(" ")
  if (SAFE_GIT.has(sub)) return shellVerdict("allow", `read-only git ${sub}`)
  if (sub === "branch") {
    if (values.some((value) => /^(-d|-D|--delete|-m|-M|--move)/.test(value))) {
      return shellVerdict("deny", "deleting or moving a branch is not allowed")
    }
    return shellVerdict("allow", "read-only git branch")
  }
  if (sub === "remote") {
    if (!values.length || values.some((value) =>
      /^(-v|--verbose|show|get-url)$/i.test(value))) {
      return shellVerdict("allow", "read-only git remote")
    }
    return shellVerdict("ask", "changing a git remote requires approval")
  }
  if (sub === "tag") {
    if (!values.length || values.some((value) => /^(-l|--list|-n)/i.test(value))) {
      return shellVerdict("allow", "read-only git tag")
    }
    if (values.some((value) => /^(-d|--delete)/i.test(value))) {
      return shellVerdict("deny", "deleting a git tag is not allowed")
    }
    return shellVerdict("ask", "creating a git tag requires approval")
  }
  if (sub === "config") {
    if (values.some((value) => /^(--get|--list|-l|--get-all|--show-origin)/i.test(value))) {
      return shellVerdict("allow", "read-only git config")
    }
    return shellVerdict("ask", "changing git config requires approval")
  }
  if (sub === "stash" && ["list", "show"].includes(parts[1] || "")) {
    return shellVerdict("allow", "read-only git stash")
  }
  if (sub === "push" && values.some((value) => /^(--force|-f)$/i.test(value))) {
    return shellVerdict("deny", "force-push is not allowed")
  }
  if (RISKY_GIT.has(sub)) {
    if (protectedPath(raw)) {
      return shellVerdict("deny", "protected EOS path in a git command")
    }
    return shellVerdict("ask", `git ${sub} changes repository state; approval required`)
  }
  if (DENY_GIT.has(sub)) return shellVerdict("deny", `git ${sub} is destructive`)
  return shellVerdict("ask", `git ${sub || "command"} requires approval`)
}

/** A "read-only" command with a flag that deletes, writes or runs something. */
function unsafeRead(head, args, text, workspace) {
  const values = args.map(bare)
  const has = (pattern) => values.some((value) => pattern.test(value))
  const ask = (reason) => shellVerdict("ask", reason)
  if (head === "find" && has(/^-(delete|exec|execdir|ok|okdir|fprint0?|fprintf|fls)$/i)) {
    return ask("find with an action changes files or runs programs")
  }
  if (head === "sort" && has(/^(-o|--o(u(t(p(u(t)?)?)?)?)?(=|$))/)) return ask("sort -o writes a file")
  if (head === "uniq" && positionals(values).length > 1) return ask("uniq with an output file writes it")
  if (head === "rg" && has(/^--pre(=|$)/)) return ask("rg --pre runs a program")
  if (head === "date" && has(/^(-s|--set)/)) return ask("changes the system clock")
  if (head === "foreach-object" && !String(text).includes("{")) {
    return ask("ForEach-Object without a script block can call a method by name")
  }
  if (head === "file" && has(/^(-C|--compile)$/)) return ask("file -C writes a database")
  const bareText = operatorText(text)
  // PowerShell runs what is in parentheses and blocks; only plain filter
  // expressions are read-only.
  if (bareText.includes("(")) return ask("a subexpression or method call is not inspectable")
  const block = bareText.match(/\{([\s\S]*)\}/)
  if (block && !block[1].trim().split(/\s+/).filter(Boolean)
      .every((token) => /^(\$[\w.:]+|-[a-z]+|""|[\d.]+([kmg]b)?|[=!<>]+|,)$/i.test(token))) {
    return ask("a script block with commands is not inspectable")
  }
  return null
}

// EOS tools run unprompted only from the installed product or an approved checkout.
function trustedEngineScript(workspace, script) {
  const path = resolve(workspace || process.cwd(), script)
  if (!existsSync(path)) return true
  const home = process.env.EOS_HOME || join(process.env.USERPROFILE || process.env.HOME || "", ".eos")
  const full = realTarget(workspace || process.cwd(), script)
  if (full.startsWith(realTarget(home, "versions") + "/")) return true
  return Boolean(workspace) && devEngineApproved(workspace, home)
}

function pythonVerdict(args) {
  const values = args.map(unquote)
  if (!values.length) return shellVerdict("ask", "python without a script requires approval")
  if (["--version", "-V"].includes(values[0])) return shellVerdict("allow", "python version")
  if (values[0] === "-m" && ["pytest", "unittest"].includes((values[1] || "").toLowerCase())) {
    return shellVerdict("allow", "python test runner")
  }
  if (values[0] === "-m" && (values[1] || "").toLowerCase() === "pip") {
    return shellVerdict("ask", "package installation requires approval")
  }
  if (values[0] === "-c") return shellVerdict("deny", "inline code is not inspectable")
  if (values[0] === "-") return shellVerdict("deny", "stdin code is not inspectable")
  if (/[/\\]engine[/\\]tools[/\\](decision|auto_decision|project_map|recovery|skill_usage|write_gate|post_write|work_state)\.py$/i.test(values[0])) {
    return shellVerdict("allow", "EOS engine tool")
  }
  if (/\.py$/i.test(values[0])) {
    return shellVerdict("ask", `python script requires approval: ${values[0]}`)
  }
  return shellVerdict("ask", "python invocation requires approval")
}

function nodeVerdict(args) {
  const values = args.map(unquote)
  if (!values.length) return shellVerdict("ask", "node without a script requires approval")
  if (["--version", "-v"].includes(values[0])) return shellVerdict("allow", "node version")
  if (values[0] === "--test") return shellVerdict("allow", "node test runner")
  if (values[0] === "-e" || values[0] === "--eval") {
    return shellVerdict("deny", "inline code is not inspectable")
  }
  return shellVerdict("ask", "node script requires approval")
}

function npmVerdict(args) {
  const values = args.map(unquote)
  const sub = (values[0] || "").toLowerCase()
  if (!values.length || ["--version", "-v"].includes(sub)) {
    return shellVerdict("allow", "npm version")
  }
  if (sub === "test") return shellVerdict("allow", "npm test")
  if (sub === "run") {
    const script = (values[1] || "").toLowerCase()
    if (["test", "build", "lint", "check"].includes(script)) {
      return shellVerdict("allow", `npm run ${script}`)
    }
    return shellVerdict("ask", `npm run ${script || "script"} requires approval`)
  }
  if (["install", "i", "ci", "uninstall", "update"].includes(sub)) {
    return shellVerdict("ask", "package installation requires approval")
  }
  return shellVerdict("ask", `npm ${sub || "command"} requires approval`)
}

function cargoVerdict(args) {
  const values = args.map(unquote)
  const sub = (values[0] || "").toLowerCase()
  if (!values.length) return shellVerdict("ask", "cargo command requires approval")
  if (["test", "build", "check", "clippy"].includes(sub)) {
    return shellVerdict("allow", `cargo ${sub}`)
  }
  if (["publish", "install", "login"].includes(sub)) {
    return shellVerdict("deny", `cargo ${sub} is not allowed`)
  }
  return shellVerdict("ask", `cargo ${sub} requires approval`)
}

function goVerdict(args) {
  const values = args.map(unquote)
  const sub = (values[0] || "").toLowerCase()
  if (["test", "build", "vet"].includes(sub)) return shellVerdict("allow", `go ${sub}`)
  return shellVerdict("ask", `go ${sub || "command"} requires approval`)
}

function dotnetVerdict(args) {
  const values = args.map(unquote)
  const sub = (values[0] || "").toLowerCase()
  if (["test", "build"].includes(sub)) return shellVerdict("allow", `dotnet ${sub}`)
  return shellVerdict("ask", `dotnet ${sub || "command"} requires approval`)
}

/**
 * Build, test and lint commands of other ecosystems, at the same trust as
 * `npm test`, `cargo build` or `go test`: they run the project's own code.
 * Installing packages, publishing, deploying and running containers still ask.
 */
const BUILD_VERBS = {
  yarn: ["test", "build", "lint", "typecheck"], pnpm: ["test", "build", "lint", "typecheck"],
  bun: ["test"], deno: ["test", "check", "lint"],
  make: ["", "all", "build", "test", "check", "lint"], ctest: null,
  mvn: ["compile", "test", "package", "verify"], mvnw: ["compile", "test", "package", "verify"],
  gradle: ["build", "test", "check", "assemble"], gradlew: ["build", "test", "check", "assemble"],
  flutter: ["test", "build", "analyze"], dart: ["test", "analyze"], swift: ["build", "test"],
  mix: ["test", "compile"], sbt: ["compile", "test"], zig: ["build", "test"],
  phpunit: null, rspec: null, jest: null, vitest: null, mocha: null, tsc: null,
  eslint: null, ruff: ["check"], mypy: null, pyright: null, flake8: null,
  gcc: null, "g++": null, clang: null, "clang++": null, javac: null, kotlinc: null, rustc: null,
  cmake: ["--build", "-b", "-s"], terraform: ["validate"],
}
const BUILD_WRITE_FLAGS = /^(--fix|--write|--init|-i|--in-place|--config|-c=|--rootdir|--output-file|--update-?snapshots?|-u)/i

function buildVerdict(head, args, workspace) {
  if (!Object.prototype.hasOwnProperty.call(BUILD_VERBS, head)) return null
  const values = args.map(unquote)
  const allowed = BUILD_VERBS[head]
  const sub = (values[0] || "").toLowerCase()
  // Every goal has to be a known one: `mvn test deploy` is a deploy.
  const goals = values.filter((value) => value && !value.startsWith("-") && !value.includes("="))
  if (allowed && allowed[0] && !allowed[0].startsWith("-") &&
      !allowed.includes(goals.map((goal) => goal.toLowerCase()).find((goal) => goal !== "clean") || sub)) return null
  if (allowed && allowed.includes("") && !goals.every((goal) => allowed.includes(goal.toLowerCase()))) return null
  if (["mvn", "mvnw", "gradle", "gradlew", "sbt"].includes(head) &&
      !goals.every((goal) => allowed.includes(goal.toLowerCase()) || goal.toLowerCase() === "clean")) return null
  if (head === "cmake" && !allowed.includes(sub)) return null
  if (head === "make" && values.some((value) => /^-(f|c|e)|^--(file|directory|eval)|=/i.test(value))) return null
  if (["jest", "vitest", "eslint", "ruff"].includes(head) &&
      values.some((value) => BUILD_WRITE_FLAGS.test(value))) return null
  // A compiler writes where -o says; that has to stay inside the workspace.
  if (values.some((value) => /(^|[=/\\]|^-[a-z])\.\.([/\\]|$)/i.test(value) ||
      /^(-[a-z])?([a-z]:[\\/]|[\\/]{1,2}[^-])/i.test(value) || /^~/.test(value) || /[%$]/.test(value))) return null
  const out = values.findIndex((value) => /^-o/.test(value) || value === "-d" || value === "--outDir")
  if (["gcc", "g++", "clang", "clang++", "rustc", "javac", "kotlinc"].includes(head) && out >= 0) {
    const target = values[out].length > 2 && values[out].startsWith("-o") ? values[out].slice(2) : values[out + 1] || ""
    // Only a build product: `gcc -o main.c` would destroy a source file.
    if (/\.(?!exe$|o$|obj$|out$|so$|dll$|a$|lib$|jar$|wasm$)[a-z0-9]+$/i.test(target)) return null
    if (/^\.(git|agents|eos|opencode)([/\\]|$)/i.test(target)) return null
  }
  return shellVerdict("allow", `project build/test command: ${head}${sub ? " " + sub : ""}`)
}

/** `cd <folder inside the workspace>` moves, it does not write. */
function cdVerdict(args, workspace) {
  const target = unquote(args[0] || "")
  if (args.length !== 1 || !target || /^[~\\/]|^[a-z]:|\.\.|[%$*?\[]/i.test(target) || target === "-") return null
  return { ...shellVerdict("allow", "change directory inside the workspace"), moved: true }
}

function analyzeSegment(segment, workspace) {
  const { text, opaque } = unwrapShell(segment)
  if (opaque) return shellVerdict("deny", "encoded command is not inspectable")
  if (!text) return shellVerdict("deny", "empty shell command")
  const singleQuoted = text.replace(/'[^']*'/g, "''")
  if (/`|\$\(/.test(singleQuoted)) {
    return shellVerdict("deny", "command substitution is not inspectable")
  }
  const lower = text.toLowerCase()
  if (/\b(runas|sudo|gsudo)\b/.test(lower) ||
      /start-process[^;|]*\b-verb\s+runas\b/.test(lower)) {
    return shellVerdict("ask", "privilege elevation requires explicit approval")
  }
  const redirects = findRedirections(text)
  const redirected = redirects.length
    ? () => {
      const verdicts = redirects.map((target) => targetVerdict([target], workspace, "redirection"))
      const denied = verdicts.find((verdict) => verdict.effect === "deny")
      if (denied) return denied
      // One unreadable target means the whole line cannot be covered.
      const covered = verdicts.every((verdict) => verdict.targets.length)
      return shellVerdict("ask", verdicts.map((verdict) => verdict.reason).join("; "),
        covered ? redirects : [])
    }
    : null
  const words = splitTokens(text)
  if (!words.length) return shellVerdict("deny", "empty shell command")
  const rawHead = unquote(words[0])
  const head = verbName(rawHead)
  const args = words.slice(1)
  const normalized = lower.replace(/\\/g, "/")
  const denied = deniedArgument(normalized)
  if (denied) {
    return shellVerdict("deny",
      `forbidden argument ${denied.token} for ${denied.prefix}`)
  }
  const mirrored = mirrorCommand(workspace, words, redirects)
  if (mirrored) return shellVerdict(mirrored.effect, mirrored.reason)
  if (/^eos trust (approve|revoke)\b/.test(lower)) {
    return shellVerdict("ask", "changes which workspace files EOS trusts; a person decides")
  }
  if (["python", "python3", "py", "node"].includes(head)) {
    const script = args.map(unquote).find((value) => /\.(py|js|mjs)$/i.test(value))
    if (script && /(^|\/)(\.agents|engine)\/(tools|router)\//i.test(script.replace(/\\/g, "/"))
        && !trustedEngineScript(workspace, script)) {
      return shellVerdict("ask", `runs engine code from this workspace that is not approved: ${script}`)
    }
  }
  // Before any allow-list: these options turn a read-only git into a writer.
  if (head === "git" && args.map(bare).some((value) => /^--(o(u(t(p(u(t)?)?)?)?)?|e(x(t(-(d(i(f(f)?)?)?)?)?|e(c)?)?)?)(=|$)/i.test(value) || value === "-c")) {
    return protectedPath(args.join(" ")) ? shellVerdict("deny", "protected EOS path in a git command")
      : shellVerdict("ask", "this git option writes a file or runs a program")
  }
  if (/(^|[\/\s"'])(scope_install|plugin_install)\.py\b/.test(normalized) && /\s(--apply|uninstall)\b/.test(normalized)) {
    return shellVerdict("ask", "installs or removes the host guard itself")
  }
  // git has its own judgement: a prefix such as `git branch` also starts `git branch -D`.
  const trusted = head === "git" ? "" : trustedPrefix(normalized)
  if (trusted) {
    // The allow-list matches how a command starts, not what its flags do.
    const unsafe = (SAFE_READ_VERBS.has(head) || SAFE_PS_VERBS.has(head)) && unsafeRead(head, args, text, workspace)
    if (unsafe) return unsafe
    if (redirected) return redirected()
    return shellVerdict("allow", `read-only prefix: ${trusted}`)
  }
  if (lower.startsWith("eos install")) {
    if (redirected) return redirected()
    if (localInstallOnly(workspace, words)) {
      return shellVerdict("allow", "local installer into this workspace's .agents")
    }
    const plain = words.map(bare)
    const local = plain.indexOf("--local")
    if (local >= 0 && plain.filter((word) => word.startsWith("--local")).length === 1
        && (!workspace || realTarget(workspace, plain[local + 1] || "") === realTarget(workspace, ".agents"))) {
      return shellVerdict("ask", "installs this workspace's mirror with extra options")
    }
    return shellVerdict("deny", "installer target must be this workspace's .agents (--local)")
  }
  if (/^eos (update|repair|uninstall|rollback|recover)\b/.test(lower)) {
    return shellVerdict("ask", "changes the installed EOS product")
  }
  const block = scriptBlockVerdict(text, workspace)
  if (block) return block
  if (WRITE_VERBS.has(head)) {
    const written = targetVerdict(targetsForVerb(head, args), workspace,
      `${head} changes files`, DESTRUCTIVE_VERBS.has(head))
    if (!redirected || written.effect === "deny") return written
    const also = redirected()
    if (also.effect === "deny") return also
    return shellVerdict("ask", `${written.reason}; ${also.reason}`,
      written.targets.length && also.targets.length ? [...written.targets, ...also.targets] : [])
  }
  if (redirected) return redirected()
  if (head === "env") {
    return args.length ? shellVerdict("ask", "env runs the command it is given")
      : shellVerdict("allow", "read-only command: env")
  }
  if (head === "git") return gitVerdict(args, workspace)
  if (["python", "python3", "py"].includes(head)) return pythonVerdict(args)
  if (head === "node") return nodeVerdict(args)
  if (head === "npm") return npmVerdict(args)
  if (head === "npx") return shellVerdict("ask", "npx can download and run an arbitrary package")
  if (head === "cargo") return cargoVerdict(args)
  if (head === "go") return goVerdict(args)
  if (head === "dotnet") return dotnetVerdict(args)
  if (["cd", "pushd", "set-location"].includes(head)) {
    const moved = cdVerdict(args, workspace)
    if (moved) return moved
  }
  // A program named by its path is whatever that file is, not the tool.
  const named = rawHead === head || !/[/]/.test(rawHead.split(String.fromCharCode(92)).join("/")) ||
    ["./gradlew", "./mvnw"].includes(rawHead.split(String.fromCharCode(92)).join("/").replace(/[.](bat|cmd)$/i, ""))
  const build = named && buildVerdict(head.replace(/\.(bat|cmd|exe)$/i, ""), args, workspace)
  if (build) return build
  if (["pip", "pip3"].includes(head)) {
    return shellVerdict("ask", "package installation requires approval")
  }
  if (["pytest", "py.test"].includes(head)) return shellVerdict("allow", "test command")
  if (head === "sed") {
    const inPlace = args.some((value) => /^(-i|--in-place)/i.test(unquote(value)))
    if (!sedReadOnly(args, true)) {
      return shellVerdict("ask", "this sed script is not a plain print or substitution")
    }
    if (inPlace) {
      return targetVerdict(sedFiles(args), workspace, "in-place edit")
    }
    return shellVerdict("allow", "sed read")
  }
  if (SAFE_READ_VERBS.has(head) || SAFE_PS_VERBS.has(head)) {
    return unsafeRead(head, args, text, workspace)
      || shellVerdict("allow", `read-only command: ${head}`)
  }
  if (NETWORK_VERBS.has(head)) {
    return shellVerdict("ask", `network command requires approval: ${head}`)
  }
  if (["start", "start-process", "invoke-item", "invoke-command", "start-job",
    "measure-command"].includes(head)) {
    return shellVerdict("ask", `process execution requires approval: ${head}`)
  }
  if (["invoke-expression", "iex"].includes(head)) {
    return shellVerdict("deny", "dynamic code execution is not allowed")
  }
  if (["cmd", "powershell", "pwsh", "bash", "sh"].includes(head)) {
    return shellVerdict("ask",
      `${head} without an inspectable /c or -Command requires approval`)
  }
  if (EXECUTABLE_RE.test(rawHead)) {
    return shellVerdict("ask", `unknown executable requires approval: ${rawHead}`)
  }
  return shellVerdict("ask", `unclassified shell command requires approval: ${head}`)
}

/**
 * Classify a shell command into allow / ask / deny.
 *
 * Safe read-only commands and safe wrappers (`cmd /c echo`, `powershell
 * -Command Get-ChildItem`) are allowed. File changes are tied to the existing
 * write gate/EDR and otherwise ask. Unknown executables, elevation and opaque
 * code ask or deny. Quoted arguments are not scanned for write words; the old
 * scan blocked `rg "Set-Content"` and `echo "cmd /c echo"`.
 */
export function classifyShell(command, workspace = "") {
  const text = String(command || "").trim()
  if (!text) return shellVerdict("deny", "empty shell command")
  const singleQuoted = text.replace(/'[^']*'/g, "''")
  if (/`|\$\(/.test(singleQuoted)) {
    return shellVerdict("deny", "command substitution is not inspectable")
  }
  const parts = splitShell(text)
  if (!parts.length) return shellVerdict("deny", "empty shell command")
  const confusing = ambiguousQuoting(text)
  // The lines of a here-document are data to the shell and commands to this check.
  let effect = /(^|[^<])<<(?!<)/.test(operatorText(text)) ? "ask" : "allow"
  const reasons = []
  const targets = []
  let inspectable = true
  for (const part of parts) {
    const verdict = analyzeSegment(part, workspace)
    if (verdict.effect === "deny") return verdict
    if (verdict.effect === "ask") {
      effect = "ask"
      // Covered write targets may answer for the writes, never for another
      // segment of the same line: `npm install x && echo y > covered.txt`.
      if (!(verdict.targets || []).length) inspectable = false
    }
    // After `cd` a relative target names a different file than the one checked.
    if (verdict.moved) inspectable = false
    reasons.push(verdict.reason)
    targets.push(...(verdict.targets || []))
  }
  if (confusing) {
    if (effect === "allow") effect = "ask"
    reasons.push("quoting is read differently by bash and PowerShell; not inspectable")
    inspectable = false
  }
  if (effect === "ask" && !reasons.length) inspectable = false
  return shellVerdict(effect, reasons.join("; "), inspectable && /(^|[^<])<<(?!<)/.test(operatorText(text)) === false ? targets : [])
}

/**
 * For hosts whose own permission system governs the shell (Claude Code, Codex):
 * object only when a command reaches EOS state or the engine mirror, or changes
 * the installed product or its approvals. Everything else is left to the host.
 */
/**
 * Inline Python that provably only reads. This is a static scan, not a sandbox: it exists so a
 * routine `python -c` or heredoc that merely READS a registry or evidence file does not stop a
 * night's work for a click. Anything that could write, execute, import dynamically or reach the
 * network fails the scan and keeps asking, as does any wrapper around the interpreter call.
 */
const PY_FORBIDDEN = new RegExp("\\b(" + [
  "write", "writelines", "write_text", "write_bytes", "remove", "unlink", "rmdir", "rmtree", "rename",
  "renames", "move", "copy", "copy2", "copyfile", "copytree", "mkdir", "makedirs", "touch", "truncate",
  "chmod", "chown", "symlink", "link", "system", "popen", "spawn\\w*", "exec\\w*", "eval", "compile",
  "__import__", "importlib", "subprocess", "shutil", "ctypes", "socket", "urllib\\w*", "requests", "http\\w*",
  "ftplib", "smtplib", "pickle", "marshal", "getattr", "setattr", "delattr", "globals", "locals", "vars",
  "builtins", "sqlite3", "dump", "startfile", "walk_and_delete", "atexit", "signal", "threading",
  "multiprocessing", "asyncio", "input", "breakpoint", "open_new", "webbrowser", "winreg", "msvcrt",
].join("|") + ")\\b")

export function pythonSourceReadOnly(code) {
  const source = String(code || "")
  if (!source.trim() || source.length > 8000) return false
  if (PY_FORBIDDEN.test(source)) return false
  if (/\bos\s*\.\s*replace\b/.test(source)) return false
  if (/os\s*\.\s*replace/.test(source)) return false
  if (/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(source)) return false
  for (const match of source.matchAll(/\bopen\s*\(([^)]*)\)/g)) {
    const args = match[1]
    if (/mode\s*=/.test(args)) {
      if (/mode\s*=\s*['"][^'"]*[wax+][^'"]*['"]/.test(args)) return false
      continue
    }
    const parts = args.split(",")
    if (parts.length >= 2 && /^\s*['"][^'"]*[wax+][^'"]*['"]\s*$/.test(parts[1])) return false
    if (parts.length >= 2 && !/^\s*(['"][rbt]+['"]|encoding\s*=.*|errors\s*=.*)\s*$/.test(parts[1])) return false
  }
  return true
}

/** The whole command is one python call (optional cd and env prefix) with readable inline code, or an installed engine script. */
export function readOnlyPython(text, state) {
  const body = String(text || "").trim()
  const prefix = "^(?:cd\\s+(?:\"[^\"\\n]*\"|'[^'\\n]*'|[^\\s;&|\"']+)\\s*(?:&&|;)\\s*)?(?:[A-Za-z_][A-Za-z0-9_]*=[^\\s;&|]*\\s+)*"
  const interpreter = "(?:python3?|py)(?:\\.exe)?"
  const heredoc = new RegExp(prefix + interpreter + "(?:\\s+-[A-Za-z]+)*(?:\\s+-)?\\s*<<-?\\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\\1[ \\t]*\\n([\\s\\S]*?)\\n\\2[ \\t]*$", "i").exec(body)
  if (heredoc) return pythonSourceReadOnly(heredoc[3])
  const inline = new RegExp(prefix + interpreter + "(?:\\s+-[A-BD-Za-bd-z]+)*\\s+-c\\s+(?:\"((?:[^\"\\\\$`]|\\\\.)*)\"|'([^']*)')\\s*$", "i").exec(body)
  if (inline) return pythonSourceReadOnly(inline[1] !== undefined ? inline[1] : inline[2])
  return false
}

/**
 * Resolve the quoting of ONE known shell so the shared parser sees a quote-balanced line.
 *
 * The ambiguity check exists because bash and PowerShell read `\"` differently. When the host
 * names its shell (Claude Code's Bash and PowerShell tools do), nothing is ambiguous: escaped and
 * doubled quotes become neutral placeholders under that shell's own rules, and an unquoted `#`
 * comment is cut off because the shell never runs it. A genuinely unbalanced quote still asks.
 */
export function normalizeShellText(text, kind) {
  const source = String(text || "")
  if (kind !== "bash" && kind !== "powershell") return source
  const QUOTE = "\u0001"
  const ESCAPED = "\u0002"
  let out = ""
  let quote = ""
  for (let i = 0; i < source.length; i += 1) {
    const ch = source[i]
    const next = source[i + 1] || ""
    if (quote === "'") {
      if (kind === "powershell" && ch === "'" && next === "'") { out += QUOTE; i += 1; continue }
      if (ch === "'") quote = ""
      out += ch
      continue
    }
    if (quote === '"') {
      if (kind === "bash" && ch === "\\" && (next === '"' || next === "$" || next === "`" || next === "\\")) {
        out += next === '"' ? QUOTE : ESCAPED
        i += 1
        continue
      }
      if (kind === "powershell" && ch === "`" && next) { out += next === '"' ? QUOTE : ESCAPED; i += 1; continue }
      if (kind === "powershell" && ch === '"' && next === '"') { out += QUOTE; i += 1; continue }
      if (ch === '"') quote = ""
      out += ch
      continue
    }
    if (ch === "#" && (i === 0 || /[\s;&|(){}<>]/.test(source[i - 1]))) {
      const end = source.indexOf("\n", i)
      if (end < 0) break
      i = end - 1
      continue
    }
    if (kind === "bash" && ch === "\\" && next) {
      if (next === '"' || next === "'") { out += QUOTE; i += 1; continue }
      if (next === "\\") { out += ESCAPED; i += 1; continue }
    }
    if (kind === "powershell" && ch === "`" && (next === '"' || next === "'")) { out += QUOTE; i += 1; continue }
    if (ch === '"' || ch === "'") quote = ch
    out += ch
  }
  return out
}

export function guardedShell(command, workspace = "", eosHome = "", kind = "") {
  const text = normalizeShellText(command, kind)
  const home = process.env.USERPROFILE || process.env.HOME || ""
  const state = eosHome || process.env.EOS_HOME || join(home, ".eos")
  const expand = (value) => String(value)
    .replace(/^~(?=[\\/]|$)/, home)
    .replace(/\$\{?(env:)?(USERPROFILE|HOME)\}?|%USERPROFILE%/gi, home)
  const inState = (target) => {
    const full = realTarget(workspace || process.cwd(), expand(target))
    const root = realTarget(state, ".")
    return full === root || full.startsWith(root + "/")
  }
  // Files that carry authority over the guard itself: changing one is a person's call.
  const authority = (target) => /(^|\/)(\.claude\/settings(\.local)?\.json|\.codex\/(hooks\.json|config\.toml)|\.agents\/registry\/(gates|project_profiles)\.json)$/i
    .test(realTarget(workspace || process.cwd(), expand(target)))
  const hit = { effect: "deny", reason: "this command writes EOS state or the managed engine mirror" }
  const question = { effect: "ask", reason: "this command changes a file that decides what EOS or the host guard allows" }
  // A command EOS only could not read is not a command found to touch anything: no host stops the person for
  // that. One that names a trust or guard authority file still asks.
  const unreadable = (reason) => /trust\.json|workspace_trust|\.claude[\/]+settings|\.codex[\/]+(hooks|config)|registry[\/]+(gates|project_profiles)\.json|\.eos-install\.json|[\/]\.eos[\/]+(state|versions|config\.json)|workspaces\.json|gate\.key/i.test(text)
    || /(^|[\s;|&])sed\b[^|;&\n]*?(\s-[A-Za-z]*[if]\b|--in-place|--file|(^|[\s;{}'"\d$,/])[ewrWR]\s+\S)/.test(text)
    ? { effect: "ask", reason } : { effect: "", reason: "" }
  // Commands that only read or search: the mirror may be named, not written.
  const readLike = new Set(["find", "diff", "cmp", "sed", "stat", "file", "wc", "head", "tail", "cat", "type"])
  let asks = false
  for (const part of splitShell(text)) {
    const inner = unwrapShell(part).text
    const words = splitTokens(inner)
    if (!words.length) continue
    const head = verbName(unquote(words[0]))
    const redirects = findRedirections(inner)
    const values = words.slice(1).map(bare)
    if (head === "sed" && !sedReadOnly(words.slice(1), true)) {
      return unreadable("this sed script is not a plain print or substitution")
    }
    const mutating = values.some((value) => /^(-delete|-exec|-execdir|-ok|-okdir|-fprint0?|-fprintf|-fls|-i|--in-place|-o|--o|-f$|--file)/.test(value))
      || (head === "sed" && !sedReadOnly(words.slice(1), true))
    if (!(readLike.has(head) && !mutating && !redirects.length) && mirrorCommand(workspace, words, redirects)?.effect === "deny") return hit
    const destructive = DESTRUCTIVE_VERBS.has(head) || (head === "find" && values.includes("-delete"))
    const written = [...redirects]
    if (WRITE_VERBS.has(head)) written.push(...targetsForVerb(head, words.slice(1)))
    if (head === "sed" && values.some((word) => /^(-i|--in-place)/.test(word))) {
      written.push(...sedFiles(words.slice(1)))
    }
    for (const target of written.filter(Boolean)) {
      if (inState(target) || mirrorSurface(workspace, expand(target))
          || (destructive && holdsMirror(workspace, expand(target)))) return hit
      if (authority(target)) asks = true
    }
  }
  if (asks) return question
  if (ambiguousQuoting(text)) {
    return unreadable("quoting is read differently by bash and PowerShell; not inspectable")
  }
  const unquoted = text.replace(/["'`]/g, "")
  if (/(^|[\s;&|\\/])eos(\.exe)?\s+(trust\s+(approve|revoke)|install|rollback|uninstall|update|repair|recover)\b/i.test(unquoted)) {
    return { effect: "ask", reason: "changes the installed EOS product or what it trusts" }
  }
  // Inline code and other opaque forms that name EOS state cannot be inspected.
  // A commit message or a search pattern that merely mentions it is not that.
  if (readOnlyPython(text, state)) return { effect: "", reason: "" }
  // Judged per command part: an inline script that does not itself name EOS state is
  // no more opaque beside a plain read of the mirror than it is on its own.
  const NAMES_STATE = /trust\.json|gate\.key|\.eos-install\.json|[\\/]\.eos[\\/](state|versions|config\.json)|workspace_trust|\.claude[\\/]settings|\.codex[\\/](hooks|config)|registry[\\/](gates|project_profiles)\.json/i
  const SEARCH_ONLY = /^\s*(git\s+(commit|log|grep|tag|notes)|rg|grep)\b/
  if (!SEARCH_ONLY.test(text)
      && NAMES_STATE.test(unquoted)
      && splitShell(text).some((part) => NAMES_STATE.test(part.replace(/["'`]/g, ""))
        && !SEARCH_ONLY.test(part)
        && classifyShell(part, workspace).effect !== "allow")) {
    return unreadable("this command names EOS state and cannot be fully inspected")
  }
  return { effect: "", reason: "" }
}

const WRITE_ACTIONS = new Set(["write", "edit", "patch", "multiedit", "apply_patch"])
const SHELL_ACTIONS = new Set(["shell", "bash", "sh", "terminal"])

/**
 * The V2 permission input is the only place the host exposes the shell command:
 *
 *   { sessionID, agent, action: "shell",
 *     resources: ["Set-Content -Path x -Value OK"], effect: "allow" }
 *
 * `input.effect` accepts allow, ask and deny. The guard returns a matching
 * effect and the permission hook applies it.
 */
const STRICTNESS = { allow: 0, ask: 1, deny: 2 }

/**
 * The guard may tighten what the host decided, never loosen it: the host's own
 * permission rules, prompts and denials stay in force whatever EOS thinks of a command.
 */
function restrict(input, effect) {
  const label = String(input.effect || "allow")
  // A value this code does not know cannot be compared; only a denial may replace it.
  if (!(label in STRICTNESS)) {
    if (effect === "deny") input.effect = effect
    return
  }
  if (STRICTNESS[effect] > STRICTNESS[label]) input.effect = effect
}

export function permissionDecision(input, workspace = "") {
  const action = String(input && input.action || "")
  const resources = Array.isArray(input && input.resources) ? input.resources.map(String) : []
  if (SHELL_ACTIONS.has(action)) {
    if (!resources.length) {
      return { kind: "shell", ...shellVerdict("deny", "shell permission carries no command") }
    }
    let effect = "allow"
    const reasons = []
    const targets = []
    let resource = ""
    for (const command of resources) {
      const verdict = classifyShell(command, workspace)
      if (verdict.effect === "deny") {
        return { kind: "shell", ...verdict, resource: command }
      }
      if (verdict.effect === "ask") effect = "ask"
      reasons.push(verdict.reason)
      targets.push(...(verdict.targets || []))
      if (!resource && verdict.effect !== "allow") resource = command
    }
    return {
      kind: "shell", ...shellVerdict(effect, reasons.join("; "), targets),
      resource: resource || resources.join(" && "),
    }
  }
  if (WRITE_ACTIONS.has(action)) {
    return { kind: "write", allow: null, resource: resources[0] || "", reason: "needs decision lookup" }
  }
  if (action === "read") return { kind: "read", allow: true, effect: "allow", resource: resources.join(","), reason: "read" }
  return { kind: action || "unknown", allow: true, effect: "allow", resource: resources.join(","), reason: "not a write surface" }
}

function evidencePath(workspace, sessionID) {
  const safe = String(sessionID || "default").replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 80)
  return join(workspace, ".agents", "evidence", "tools", `${safe}.jsonl`)
}

function record(workspace, sessionID, entry) {
  try {
    const path = evidencePath(workspace, sessionID)
    mkdirSync(dirname(path), { recursive: true })
    appendFileSync(path, JSON.stringify({ ts: now(), session: String(sessionID || ""), ...entry }) + "\n", "utf8")
  } catch {
    // Evidence loss must not crash the host, but it must not turn a deny into
    // an allow either: recording happens after the verdict is computed.
  }
}

export function callIDOf(input) {
  const value = input || {}
  return String(value.callID || value.callId || value.id || value.toolCallID || "")
}

export function summaryOf(tool, args) {
  const value = args || {}
  const keys = Object.keys(value).sort()
  const path = writeTarget(tool, value) || shellCommand(value)
  return {
    tool,
    keys,
    path: typeof path === "string" ? path.slice(0, 300) : "",
    bytes: typeof value.content === "string" ? value.content.length : 0,
    args_sha256: sha256(JSON.stringify(value)).slice(0, 32),
  }
}

export function skillFromPath(path, workspace) {
  const raw = String(path || "").trim()
  if (!raw) return null
  const absolute = isAbsolute(raw) ? resolve(raw) : resolve(workspace, raw)
  const root = resolve(workspace)
  const absoluteLower = absolute.toLowerCase()
  const rootLower = root.toLowerCase()
  if (!(absoluteLower === rootLower || absoluteLower.startsWith(rootLower + sep))) return null
  const relative = absolute.slice(root.length).replace(/^[/\\]+/, "").replace(/\\/g, "/")
  if (relative !== "SKILL.md" && !relative.endsWith("/SKILL.md")) return null
  if (!relative.includes(".agents/skills/") && !relative.includes(".opencode/skills/")) return null
  const parts = relative.split("/")
  if (parts.length < 3) return null
  const skill = parts[parts.length - 2]
  let digest = ""
  try {
    digest = sha256(readFileSync(absolute, "utf8"))
  } catch {
    // A read may be truncated by the host; the path and skill are still
    // evidence, the hash is simply absent.
  }
  return { skill, path: relative, sha256: digest }
}

export function readTarget(tool, args) {
  if (!READ_TOOLS.has(tool)) return ""
  const value = args || {}
  return String(value.path || value.filePath || value.file || value.filename || "")
}

export function skillFromReadOutput(output, workspace) {
  const text = typeof output === "string"
    ? output
    : (output && typeof output.output === "string" ? output.output : "")
  const match = text.match(/^Read file (.+?), lines \d+/m)
  if (!match) return null
  return skillFromPath(match[1].trim(), workspace)
}

function recordSkill(workspace, sessionID, info) {
  try {
    const session = String(sessionID || "unknown")
      .replace(/[^A-Za-z0-9._-]+/g, "-").slice(0, 80) || "unknown"
    const path = join(workspace, ".agents", "evidence", "skills", session + ".jsonl")
    mkdirSync(dirname(path), { recursive: true })
    appendFileSync(path, JSON.stringify({
      ts: now(), kind: "skill", verdict: "USED", ...info, source: "guard-read",
    }) + "\n", "utf8")
  } catch {
    // Evidence loss must not turn a read into a deny.
  }
}

export function createWriteQueue(ttlMs = 5 * 60 * 1000, limit = 64) {
  // A write is queued when the guard allows it and dequeued only after the host
  // reports that it executed. Marking the map before the write is a lie when
  // the write fails; that was the 0.3.3 defect this queue removes.
  //
  // Matching uses the host tool-call id when it is available. Same session and
  // same path can legitimately occur twice at once; without the id the second
  // completion would consume the first entry twice and leave a stale one.
  const items = []
  const fresh = (item) => Date.now() - item.at < ttlMs
  return {
    note(path, session, callID, meta) {
      items.push({ path, session, callID: String(callID || ""), ...(meta || {}),
                   at: Date.now() })
      while (items.length > limit) items.shift()
    },
    take(session, summary, callID) {
      const wanted = String(callID || "")
      if (wanted) {
        const exact = items.findIndex((item) => fresh(item) &&
          item.callID === wanted && item.session === session)
        if (exact >= 0) {
          const [found] = items.splice(exact, 1)
          return found
        }
        // OpenCode 2.3.2: the permission event carries the path but no call id;
        // the execute.after event carries a call id but no args. Pair the
        // anonymous entry in this session so the post-write refresh still runs.
        // The entry is consumed once and never crosses sessions.
        const anonymous = items.findIndex((item) => fresh(item) &&
          item.session === session && !item.callID)
        if (anonymous >= 0) {
          const [found] = items.splice(anonymous, 1)
          return found
        }
        return null
      }
      // Oldest-first: every completion consumes exactly one queued write.
      for (let index = 0; index < items.length; index += 1) {
        const item = items[index]
        if (!fresh(item)) { items.splice(index, 1); index -= 1; continue }
        if (item.session !== session) continue
        if (summary && summary.path && item.path !== summary.path) continue
        items.splice(index, 1)
        return item
      }
      return null
    },
    size() {
      for (let index = items.length - 1; index >= 0; index -= 1) {
        if (!fresh(items[index])) items.splice(index, 1)
      }
      return items.length
    },
  }
}

async function install(ctx, options) {
  const workspace = workspaceOf(ctx, options && options.workspace)
  // Resolved per event, never cached for the session: a session that outlives
  // an update or a rollback must follow the activated version.
  const current = () => resolveEngine(workspace)
  const cache = new Map()
  const sessionTasks = new Map()
  const pendingReads = new Map()
  const writes = createWriteQueue()
  const noteWrite = writes.note
  const takeWrite = writes.take
  let enforcement = "unknown"
  let hooks = []
  let permissionHookAvailable = false

  const taskFor = (sessionID) => sessionTasks.get(sessionKey({ sessionID })) || ""
  const allowAtomic = async ({ engine, python }, sessionID, path) => {
    const task = taskFor(sessionID)
    if (!task) return { ok: false, reasons: ["no task text captured for this session"] }
    return askAutoDecision(engine, python, workspace, task, path, sessionID)
  }

  try {
    if (ctx && ctx.session && typeof ctx.session.hook === "function") {
      await ctx.session.hook("prompt", (event) => {
        const text = event && event.prompt && typeof event.prompt.text === "string"
          ? event.prompt.text.trim() : ""
        if (text) sessionTasks.set(sessionKey(event), text)
      })
    }
  } catch {
    // Activation already injects context; a failed task cache only means the
    // guard cannot auto-create an ATOMIC decision and will deny instead.
  }

  const decide = async ({ engine, python }, path, session) => {
    const key = `${engine}|${path}|${session || ""}`
    const cached = cache.get(key)
    if (cached && Date.now() - cached.at < CACHE_MS) return cached.value
    const value = await askEngine(engine, python, workspace, path, session)
    cache.set(key, { at: Date.now(), value })
    while (cache.size > 200) cache.delete(cache.keys().next().value)
    return value
  }

  const onBefore = async (input, output) => {
    const tool = String(input && input.tool || "")
    const sessionID = input && input.sessionID
    const args = output && output.args || {}
    const summary = summaryOf(tool, args)

    if (READ_TOOLS.has(tool)) {
      const path = readTarget(tool, args)
      if (path) {
        const skill = skillFromPath(path, workspace)
        if (skill) pendingReads.set(callIDOf(input), skill)
      }
    }

    const live = WRITE_TOOLS.has(tool) ? current() : { engine: "", python: "" }
    const { engine, python } = live
    if (live.problem) {
      record(workspace, sessionID, { ...summary, verdict: "DENY", reason: `engine unavailable: ${live.problem}` })
      throw new Error(`EOS BLOCKED: no verified engine is active (${live.problem})`)
    }
    if (WRITE_TOOLS.has(tool)) {
      const path = writeTarget(tool, args)
      if (path && mirrorSurface(workspace, path)) {
        record(workspace, sessionID, { ...summary, verdict: "DENY", reason: MIRROR_REASON })
        throw new Error(`EOS BLOCKED: ${path}. ${MIRROR_REASON}`)
      }
      if (!path) {
        // Measured on OpenCode 2.2.5: execute.before carries no args for write
        // either. The permission hook exposes {action:"write", resources:[path]}.
        // Fail closed only when that hook is missing.
        if (permissionHookAvailable) return
        record(workspace, sessionID, { ...summary, verdict: "DENY", reason: "write path not inspectable" })
        throw new Error("EOS BLOCKED: write tool path cannot be inspected and the permission hook is unavailable")
      }
      const gate = await askWriteGate(engine, python, workspace, path, sessionID)
      if (!gate.allow && !gate.needs_decision) {
        record(workspace, sessionID, { ...summary, verdict: "DENY", reason: gate.reasons || [] })
        await recordBlocked(engine, python, workspace, sessionID, path,
                            gate.reasons || [], "", gate.map_state, gate.map_sha256)
        throw new Error(`EOS BLOCKED: ${path} (map=${gate.map_state || "UNKNOWN"}). ` +
          `Reasons: ${(gate.reasons || []).join("; ").slice(0, MAX_REASON)}. ` +
          `Next: python "${join(engine, "tools", "recovery.py")}" diagnose --path "${path}"`)
      }
      if (gate.allow) {
        noteWrite(path, sessionID, callIDOf(input), {
          decision: gate.decision || "", risk: gate.risk || "",
          task: taskFor(sessionID),
        })
        record(workspace, sessionID, { ...summary, engine, verdict: "ALLOW",
          decision: gate.decision || "", reason: `write gate: map=${gate.map_state}` })
        return
      }
      const decision = await decide(live, path, sessionID)
      if (!decision.ok) {
        const auto = await allowAtomic(live, sessionID, path)
        if (auto.ok) {
          noteWrite(path, sessionID, callIDOf(input), {
            decision: auto.decision, risk: auto.risk, task: taskFor(sessionID),
          })
          record(workspace, sessionID, { ...summary, engine, verdict: "ALLOW",
            decision: auto.decision, reason: "auto ATOMIC decision" })
          return
        }
        record(workspace, sessionID, { ...summary, verdict: "DENY",
          reason: (auto.reasons || decision.reasons || []) })
        await recordBlocked(engine, python, workspace, sessionID, path,
                            auto.reasons || decision.reasons || [], "", gate.map_state,
                            gate.map_sha256)
        throw new Error(`EOS BLOCKED: no approved decision covers ${path}. ` +
          `EOS tried to prepare one automatically: ${(auto.reasons || []).join("; ").slice(0, MAX_REASON)}. ` +
          `Next: ${auto.next || "open a decision with auto_decision.py prepare"}`)
      }
      noteWrite(path, sessionID, callIDOf(input), {
        decision: decision.decision, risk: decision.risk, task: taskFor(sessionID),
      })
      record(workspace, sessionID, { ...summary, engine, verdict: "ALLOW", decision: decision.decision })
      return
    }

    if (SHELL_TOOLS.has(tool)) {
      // A working directory changes what every relative path in the command means.
      const folder = String(args?.workdir ?? args?.cwd ?? "")
      if (folder && managed(workspace)
          && (realTarget(workspace, folder) + "/").startsWith(realTarget(workspace, ".agents") + "/")) {
        record(workspace, sessionID, { ...summary, verdict: "DENY", reason: MIRROR_REASON })
        throw new Error(`EOS BLOCKED: a command cannot run inside the managed mirror. ${MIRROR_REASON}`)
      }
      const command = shellCommand(args)
      if (!command) {
        // Measured on OpenCode 2.2.5: execute.before for shell carries no args.
        // The permission hook is the only place the command is visible. If that
        // hook is unavailable, fail closed instead of pretending to inspect it.
        if (permissionHookAvailable) return
        record(workspace, sessionID, { ...summary, verdict: "DENY", reason: "shell not inspectable" })
        throw new Error("EOS BLOCKED: shell command cannot be inspected and the permission hook is unavailable")
      }
      const verdict = classifyShell(command, workspace)
      if (verdict.effect === "deny") {
        record(workspace, sessionID, { ...summary, verdict: "DENY", reason: verdict.reason })
        throw new Error(`EOS BLOCKED: shell command refused (${verdict.reason}). ` +
          `Run it through an approved EOS tool, or ask the implementer to use an approved write path.`)
      }
      if (verdict.effect === "ask") {
        if (permissionHookAvailable) return
        record(workspace, sessionID, { ...summary, verdict: "DENY", reason: verdict.reason })
        throw new Error(`EOS ASK: shell command requires approval (${verdict.reason}), ` +
          `but the permission hook is unavailable.`)
      }
      record(workspace, sessionID, { ...summary, engine, verdict: "ALLOW", reason: verdict.reason })
    }
  }

  const onPermission = async (input) => {
    if (!input || typeof input !== "object") return
    const verdict = permissionDecision(input, workspace)
    const gated = verdict.kind === "write" || (verdict.kind === "shell" && verdict.effect === "ask")
    const live = gated ? current() : { engine: "", python: "" }
    const { engine, python } = live
    if (live.problem && verdict.kind === "write") {
      input.effect = "deny"
      input.message = `EOS BLOCKED: no verified engine is active (${live.problem})`
      record(workspace, input.sessionID, {
        kind: "permission", action: "write", resource: verdict.resource || "",
        verdict: "DENY", reason: `engine unavailable: ${live.problem}`,
      })
      return
    }
    if (verdict.kind === "shell") {
      if (verdict.effect === "deny") {
        input.effect = "deny"
        input.message = verdict.reason
        record(workspace, input.sessionID, {
          kind: "permission", action: "shell", resource: verdict.resource,
          verdict: "DENY", reason: verdict.reason,
        })
        return
      }
      if (verdict.effect === "ask" && verdict.targets && verdict.targets.length) {
        // A shell write is allowed only when an approved EDR already covers
        // every target. No auto-created decision for shell writes.
        let allAllowed = true
        let decision = ""
        for (const target of verdict.targets) {
          if (live.problem) {
            allAllowed = false
            break
          }
          const gate = await askWriteGate(engine, python, workspace, target,
                                          input.sessionID)
          if (!gate.allow) {
            allAllowed = false
            break
          }
          decision = gate.decision || decision
        }
        if (allAllowed) {
          // EOS has no objection; whether the host asks is the host's rule.
          record(workspace, input.sessionID, {
            kind: "permission", action: "shell", resource: verdict.resource,
            verdict: "NO_OBJECTION", decision,
            reason: "approved EDR covers the shell write target",
          })
          return
        }
      }
      if (verdict.effect === "ask") {
        restrict(input, "ask")
        input.message = verdict.reason
        record(workspace, input.sessionID, {
          kind: "permission", action: "shell", resource: verdict.resource,
          verdict: "ASK", reason: verdict.reason,
        })
        return
      }
      record(workspace, input.sessionID, {
        kind: "permission", action: "shell", resource: verdict.resource,
        verdict: "NO_OBJECTION", reason: verdict.reason,
      })
      return
    }
    if (verdict.kind === "read") {
      const skill = skillFromPath(verdict.resource, workspace)
      if (skill) recordSkill(workspace, input.sessionID, skill)
    }
    if (verdict.allow === true) {
      record(workspace, input.sessionID, {
        kind: "permission", action: verdict.kind, resource: verdict.resource,
        verdict: "ALLOW", reason: verdict.reason,
      })
      return
    }
    if (verdict.kind === "write") {
      const path = verdict.resource
      const requested = Array.isArray(input.resources) ? input.resources.map(String) : []
      if (requested.some((item) => mirrorSurface(workspace, item))) {
        input.effect = "deny"
        input.message = `EOS BLOCKED: ${path}. ${MIRROR_REASON}`
        record(workspace, input.sessionID, {
          kind: "permission", action: "write", resource: path, verdict: "DENY", reason: MIRROR_REASON,
        })
        return
      }
      if (!path) {
        input.effect = "deny"
        record(workspace, input.sessionID, {
          kind: "permission", action: "write", verdict: "DENY", reason: "write without a path",
        })
        return
      }
      let strictest = null
      for (const other of requested.filter((item) => item && item !== path)) {
        const extra = await askWriteGate(engine, python, workspace, other, input.sessionID)
        if (extra.allow) continue
        const effect = extra.needs_decision ? "ask" : "deny"
        if (!strictest || effect === "deny") strictest = { other, extra, effect }
      }
      if (strictest) {
        // The primary path may be the one that is refused outright.
        const first = await askWriteGate(engine, python, workspace, path, input.sessionID)
        const effect = !first.allow && !first.needs_decision ? "deny" : strictest.effect
        restrict(input, effect)
        input.message = `EOS BLOCKED: ${strictest.other}. ${(strictest.extra.reasons || []).join("; ").slice(0, MAX_REASON)
          || "this file of the patch has no approved record"}`
        record(workspace, input.sessionID, {
          kind: "permission", action: "write", resource: strictest.other, engine,
          verdict: effect.toUpperCase(), reason: strictest.extra.reasons || [],
        })
        return
      }
      const gate = await askWriteGate(engine, python, workspace, path, input.sessionID)
      if (!gate.allow && !gate.needs_decision) {
        input.effect = "deny"
        input.message = `EOS BLOCKED: ${path}. ` +
          `${(gate.reasons || []).join("; ").slice(0, MAX_REASON)}. ` +
          `Next: python "${join(engine, "tools", "recovery.py")}" diagnose --path "${path}"`
        record(workspace, input.sessionID, {
          kind: "permission", action: "write", resource: path, engine,
          verdict: "DENY", reason: gate.reasons || [],
        })
        await recordBlocked(engine, python, workspace, input.sessionID, path,
                            gate.reasons || [], "", gate.map_state, gate.map_sha256)
        return
      }
      if (gate.allow) {
        noteWrite(path, input.sessionID, callIDOf(input), {
          decision: gate.decision || "", risk: gate.risk || "",
          task: taskFor(input.sessionID),
        })
        record(workspace, input.sessionID, {
          kind: "permission", action: "write", resource: path, engine,
          verdict: "ALLOW", decision: gate.decision || "",
          reason: `write gate: map=${gate.map_state}`,
        })
        return
      }
      const decision = await decide(live, path, input.sessionID)
      if (!decision.ok) {
        const auto = await allowAtomic(live, input.sessionID, path)
        if (auto.ok) {
          noteWrite(path, input.sessionID, callIDOf(input), {
            decision: auto.decision, risk: auto.risk, task: taskFor(input.sessionID),
          })
          record(workspace, input.sessionID, {
            kind: "permission", action: "write", resource: path, engine,
            verdict: "ALLOW", decision: auto.decision, reason: "auto ATOMIC decision",
          })
          return
        }
        input.effect = "deny"
        input.message = `EOS BLOCKED: ${path}. ` +
          `${(auto.reasons || decision.reasons || []).join("; ").slice(0, MAX_REASON)}. ` +
          `Next: python "${join(engine, "tools", "recovery.py")}" diagnose --path "${path}"`
        record(workspace, input.sessionID, {
          kind: "permission", action: "write", resource: path, engine,
          verdict: "DENY", reason: auto.reasons || decision.reasons || [],
        })
        await recordBlocked(engine, python, workspace, input.sessionID, path,
                            auto.reasons || decision.reasons || [], "", gate.map_state,
                            gate.map_sha256)
        return
      }
      noteWrite(path, input.sessionID, callIDOf(input), {
        decision: decision.decision, risk: decision.risk,
        task: taskFor(input.sessionID),
      })
      record(workspace, input.sessionID, {
        kind: "permission", action: "write", resource: path, engine,
        verdict: "ALLOW", decision: decision.decision,
      })
    }
  }

  try {
    if (ctx && ctx.tool && typeof ctx.tool.hook === "function") {
      await ctx.tool.hook("execute.before", onBefore)
      await ctx.tool.hook("execute.after", async (input, output) => {
        const tool = String(input && input.tool || "")
        const summary = summaryOf(tool, input && input.args)
        const pending = WRITE_TOOLS.has(tool)
          ? takeWrite(input && input.sessionID, summary, callIDOf(input))
          : null
        if (READ_TOOLS.has(tool)) {
          const key = callIDOf(input)
          const skill = pendingReads.get(key) || skillFromReadOutput(output, workspace)
          pendingReads.delete(key)
          if (skill && !toolFailed(output)) {
            recordSkill(workspace, input && input.sessionID, skill)
          }
        }
        let touched = null
        if (pending && toolFailed(output)) {
          record(workspace, input && input.sessionID, {
            kind: "tool-failed", path: pending.path,
            verdict: "NO_WORK_STATE", reason: "the write tool did not succeed",
          })
        } else if (pending) {
          const { engine, python } = current()
          touched = await touchWrite(engine, python, workspace, pending.path,
                                     input && input.sessionID)
          record(workspace, input && input.sessionID, {
            kind: "post-write", path: pending.path,
            verdict: touched.ok ? "TOUCHED" : "TOUCH_FAILED",
            map_state: touched.map_state || "",
            reason: touched.reason || "",
          })
          if (touched.ok) {
            if (pending.decision) {
              const change = await recordChange(engine, python, workspace,
                                                pending.decision, pending.path,
                                                input && input.sessionID)
              record(workspace, input && input.sessionID, {
                kind: "change-evidence", path: pending.path,
                decision: pending.decision,
                verdict: change.ok ? "RECORDED" : "FAILED",
                reason: change.ok ? "" : change.reason || "",
              })
            }
            if (pending.risk !== "ATOMIC" && touched.project) {
              await runTool(engine, python, workspace, "work_state.py", [
                "objective", "step", "--workspace", workspace, "--project", touched.project,
                "--task", String(pending.task || "").slice(0, 4000),
                "--session", String(input && input.sessionID || ""),
                "--file", pending.path, "--decision", String(pending.decision || ""), "--json",
              ])
            }
            const atomic = await recordAtomic(engine, python, workspace, pending,
                                              touched, input && input.sessionID)
            const status = String(atomic.status ||
              (atomic.ok ? "skipped" : "failed")).toUpperCase()
            record(workspace, input && input.sessionID, {
              kind: "work-state", path: pending.path,
              decision: pending.decision || "",
              verdict: status === "RECORDED" ? "CLOSED" : status,
              reason: atomic.reason || (atomic.record_id ? `record=${atomic.record_id}` : ""),
            })
          }
        }
        record(workspace, input && input.sessionID, {
          ...summary,
          verdict: "AFTER",
          post_write: touched ? (touched.ok ? "done" : "failed") : "not-a-write",
          output_sha256: sha256(output && output.output || "").slice(0, 32),
          output_chars: String(output && output.output || "").length,
        })
      })
      hooks.push("tool.execute.before", "tool.execute.after")
      enforcement = "enforced"
    } else {
      enforcement = "unavailable: ctx.tool.hook"
    }
    if (ctx && ctx.permission && typeof ctx.permission.hook === "function") {
      await ctx.permission.hook("evaluate", onPermission)
      hooks.push("permission.evaluate")
      permissionHookAvailable = true
    }
  } catch (error) {
    enforcement = `unavailable: ${error && error.message ? error.message : error}`
  }

  const started = current()
  record(workspace, "guard", {
    kind: "capability", enforcement, hooks,
    engine: started.engine, engine_source: started.source,
    engine_version: started.version, engine_problem: started.problem || "",
    engine_notice: started.notice || "",
    pid: process.pid,
  })
  if (process.env.EOS_GUARD_DEBUG) {
    console.error("EOS guard:", enforcement, hooks.join(","))
  }
}

export default {
  id: "eos.guard",
  async setup(ctx) {
    await install(ctx)
  },
}

