// EOS automatic activation for OpenCode.
//
// Why this file exists
// --------------------
// The user should not have to pick "Chief Architect" for every engineering
// task. This plugin hooks the host's own session lifecycle and injects a
// bounded EOS context block: the project, the rules in effect, the skills that
// are relevant, the smallest competent specialist set and the gate that will
// judge the result.
//
// What it deliberately does NOT do
// --------------------------------
// * It never adds a tool, never grants a permission and never changes the
//   host's mode. Plan stays read-only and Build stays authorised-bounded
//   because the *host* decides that, not EOS.
// * It never overwrites an existing plugin, an MCP configuration or a hook.
// * It never loads a skill body. The context block names skills; the model
//   reads a skill file only when the task actually needs it.
// * If the EOS engine is missing, the plugin does nothing. A missing engine
//   must not break the host.
//
// The block is produced by `eos activate --task "<text>"`, which is the same
// router the rest of EOS uses, so the activation cannot disagree with the
// gate or the router.
//
// Host API
// --------
// OpenCode 2 default-exports a plugin definition with an `id` and `setup(ctx)`.
// The task is captured once per prompt (`prompt` hook) and injected right
// before the agent's model request (`context` hook), so one user turn activates
// EOS once instead of once per model step. A V1 host calls `server()`; both
// shapes share the same core, and neither imports anything the host has to
// provide.

import { spawn, spawnSync } from "node:child_process"
import { mkdtempSync, writeFileSync, rmSync, readFileSync, realpathSync, statSync, existsSync } from "node:fs"
import { appendFile, mkdir, readFile, realpath, rename, stat } from "node:fs/promises"
import { createHash, randomUUID } from "node:crypto"
import { homedir, tmpdir } from "node:os"
import { join, dirname, resolve, isAbsolute } from "node:path"

const MAX_BLOCK_CHARS = 8000
const MAX_TASK_CHARS = 4000
const TIMEOUT_MS = 60000
const CACHE_LIMIT = 32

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

/**
 * The command that produces the context block.
 *
 * The engine is invoked directly (python + the engine script) instead of
 * through a shell: a task can contain quotes, ampersands and pipes, and none
 * of them may reach a command interpreter. `EOS_ACTIVATE_COMMAND` (a JSON
 * array) exists so the test can substitute a fake engine.
 */
function activateCommand(cwd) {
  const override = process.env.EOS_ACTIVATE_COMMAND
  if (override) {
    try {
      const parsed = JSON.parse(override)
      if (Array.isArray(parsed) && parsed.length) return parsed.map(String)
    } catch {
      // A broken override is ignored; the normal resolution continues.
    }
  }
  const live = locateEngine(cwd)
  if (live.problem) throw new Error(live.problem)
  return [live.python, join(live.engine, "tools", "eos_activate.py")]
}

function run(args, cwd) {
  return new Promise((resolvePromise) => {
    let settled = false
    const done = (value) => {
      if (settled) return
      settled = true
      resolvePromise(value)
    }
    let child
    try {
      child = spawn(args[0], args.slice(1), { cwd, windowsHide: true })
    } catch (error) {
      debug(error)
      done(null)
      return
    }
    let out = ""
    let err = ""
    child.stdout?.on("data", (d) => {
      if (out.length < MAX_BLOCK_CHARS * 2) out += d.toString()
    })
    child.stderr?.on("data", (d) => {
      if (err.length < 2000) err += d.toString()
    })
    child.on("error", (error) => {
      debug(error)
      done(null)
    })
    const timer = setTimeout(() => {
      try {
        child.kill()
      } catch {}
      done(null)
    }, TIMEOUT_MS)
    child.on("close", (code) => {
      clearTimeout(timer)
      if (code === 0 && out.trim()) done(out.trim())
      else {
        debug(new Error(`EOS activation subprocess exited ${code}; stdout=${out.length} bytes, stderr=${err.length} bytes`))
        done(null)
      }
    })
  })
}

/**
 * Activation is an enhancement. It must never break the host session: the
 * failure is silent by default and loud when it is being debugged.
 */
function debug(error) {
  if (!process.env.EOS_ACTIVATION_DEBUG) return
  console.error("EOS activation error:", error && error.stack ? error.stack : error)
}

function debugStatus(message) {
  if (process.env.EOS_ACTIVATION_DEBUG) console.error("EOS activation:", message)
}

async function activateBlock(task, cwd, session) {
  let taskFile = null
  const bootstrap = installedDiscipline()
  try {
    // The task is handed over in a file, never on a command line: a task may
    // contain quotes, ampersands and pipes, and none of them may be
    // interpreted by anything.
    const dir = mkdtempSync(join(tmpdir(), "eos-task-"))
    taskFile = join(dir, "task.txt")
    writeFileSync(taskFile, task, "utf8")
    const args = [...activateCommand(cwd), "--task-file", taskFile]
    const metadataSupported = args[1] && await stat(join(dirname(args[1]), "eos_discipline.py"))
      .then((file) => file.isFile(), () => false)
    debugStatus(`request received; observation metadata ${metadataSupported ? "available" : "unavailable"}`)
    if (metadataSupported) args.push("--nexus-metadata")
    if (session) args.push("--session", String(session))
    let block = await run(args, cwd)
    if (!block) block = unavailableBlock("the engine returned no context")
    if (metadataSupported && block.startsWith("EOS_NEXUS_V1 ")) {
      const newline = block.indexOf("\n")
      if (newline > 0) {
        const metadata = JSON.parse(block.slice(13, newline))
        block = block.slice(newline + 1)
        nexusActivated(cwd, session, metadata)
      }
    } else {
      // Older workspace engines return the rendered context without the metadata envelope.
      const resolved = /^<eos-context>\r?\nproject: [^\r\n]+ \(matched by [^\r\n]+\) \| risk: /u.test(block)
      nexusActivated(cwd, session, { resolved, routed: resolved })
    }
    debugStatus("context rendered")
    const live = locateEngine(cwd)
    if (live.version) {
      nexusEvent(cwd, session, "engine.reported", { version: live.version, mechanism: live.source })
    }
    if (live.notice) block += `\n<eos-engine>${live.notice}</eos-engine>`
    return withDiscipline(block, bootstrap)
  } catch (error) {
    debug(error)
    return withDiscipline(unavailableBlock(error && error.message ? error.message : "unknown error"), bootstrap)
  } finally {
    if (taskFile) {
      try {
        rmSync(dirname(taskFile), { recursive: true, force: true })
      } catch {}
    }
  }
}

function installedDiscipline() {
  const home = nexusHome()
  if (!existsSync(join(home, "config.json"))) return null
  try {
    const active = activeEngine(home, false)
    const rel = "skills/fable-5-1/core/activation-discipline.md"
    const path = join(active.engine, rel)
    const entry = active.entries.find((item) => item.rel === "engine/" + rel)
    if (entry && statSync(path).size <= 1601) {
      const bytes = readFileSync(path)
      const parsed = /^<!-- eos-discipline revision=([1-9][0-9]{0,3}) -->\n([\s\S]+)$/
        .exec(bytes.toString("utf8").replace(/\r\n/g, "\n").trim())
      const body = parsed?.[2].trim() || ""
      const components = /^EOS Unified Engineering Discipline\n\n## Fable 5\.2\n\n\S[\s\S]*?\n\n## GPT-6\.2 Astra\n\n\S[\s\S]*$/
      if (parsed && body && digest(bytes) === entry.sha256 && body.length <= 1500 &&
          (Number(parsed[1]) < 3 || components.test(body))) {
        return `<eos-discipline revision="${parsed[1]}" sha256="${digest(body).toLowerCase()}">\n${body}\n</eos-discipline>\n`
      }
    }
  } catch (error) { debug(error) }
  return ""
}

function withDiscipline(block, bootstrap = installedDiscipline()) {
  const envelope = /^<eos-discipline(?: [^>\r\n]*)?>\r?\n?[\s\S]*?<\/eos-discipline>\r?\n?/
  const original = block.match(envelope)?.[0]
  const policy = bootstrap ?? original?.replace(/\r\n/g, "\n")
  const receipt = /^<eos-discipline revision="([1-9][0-9]{0,3})" sha256="([0-9a-f]{64})">\n([\s\S]+)\n<\/eos-discipline>/
    .exec(policy || "")
  const fields = receipt && digest(receipt[3]).toLowerCase() === receipt[2]
    ? { version: "revision-" + receipt[1], content_sha256: receipt[2] } : null
  const text = ((policy || "") + (original ? block.slice(original.length) : block)).slice(0, MAX_BLOCK_CHARS)
  return { text, fields, observed: false }
}

function observeDiscipline(cwd, event, block) {
  if (block.observed) return
  block.observed = true
  const model = safeIdentifier(event?.model?.id || event?.model?.modelID || event?.model)
  nexusEvent(cwd, sessionKey(event), block.fields ? "discipline.injected" : "discipline.unavailable",
    { ...block.fields, model, mechanism: "opencode-system-context" })
}

function unavailableBlock(reason) {
  const text = String(reason || "unknown").slice(0, 300)
  return "<eos-context status=\"UNAVAILABLE\">EOS activation failed: " + text +
    ". Do not assume EOS is active. The write guard still enforces decisions.</eos-context>"
}

function contextEpoch(cwd) {
  try {
    const path = join(cwd, ".agents", "state", "context.epoch")
    if (!existsSync(path)) return "0"
    return String(statSync(path).mtimeMs) + ":" + readFileSync(path, "utf8").trim()
  } catch {
    return "0"
  }
}

/**
 * One activation per session and task.
 *
 * The host asks for the context once per model step, and a task that calls
 * tools has many steps. Running the router again for every step would cost a
 * subprocess per step and let the block drift mid-turn, so the result is
 * cached by the task text and reused until the user says something else.
 * The `prompt` hook warms the entry; `context` consumes it.
 */
const activations = new Map()

function activationFor(key, task, cwd, session) {
  const live = locateEngine(cwd)
  const epoch = `${contextEpoch(cwd)}|${live.engine}|${live.problem || ""}`
  const known = activations.get(key)
  if (known && known.task === task && known.epoch === epoch) return known.block
  const block = task ? activateBlock(task, cwd, session || key) : withDiscipline("")
  activations.delete(key)
  activations.set(key, { task, epoch, block })
  while (activations.size > CACHE_LIMIT) {
    const oldest = activations.keys().next().value
    if (oldest === undefined) break
    activations.delete(oldest)
  }
  return block
}

/**
 * A task text, or "" when the turn carries nothing the router can resolve.
 */
function taskText(value) {
  if (typeof value !== "string") return ""
  // A long request is still a request: dropping it left exactly the biggest tasks
  // without EOS context. The router needs its beginning, so it is cut, not skipped.
  return value.trim().slice(0, MAX_TASK_CHARS)
}

function partText(part) {
  if (!part || typeof part.text !== "string") return ""
  if (typeof part.type === "string" && part.type !== "text") return ""
  return part.text.trim()
}

/**
 * The text of one message, read defensively: a host may hand over parts,
 * content or plain text, and this must survive a shape it does not expect.
 */
function messageText(message) {
  if (!message) return ""
  if (typeof message.text === "string") return message.text.trim()
  const content = message.parts ?? message.content
  if (typeof content === "string") return content.trim()
  if (!Array.isArray(content)) return ""
  const texts = []
  for (const part of content) {
    const text = partText(part)
    if (text) texts.push(text)
  }
  return texts.join("\n").trim()
}

function latestUserTask(messages) {
  if (!Array.isArray(messages)) return ""
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index]
    if (message && typeof message.role === "string" && message.role !== "user") continue
    const text = taskText(messageText(message))
    if (text) return text
  }
  return ""
}

/** V1 delivered the turn as `input.message.parts`. */
function lastUserText(input) {
  const messages = input?.message?.parts || input?.parts || []
  const texts = []
  for (const part of messages) {
    if (typeof part?.text === "string" && part.text.trim()) texts.push(part.text.trim())
  }
  if (!texts.length && typeof input?.message?.text === "string") texts.push(input.message.text)
  return texts.length ? texts[texts.length - 1] : ""
}

function sessionKey(event) {
  const id = event && typeof event.sessionID === "string" ? event.sessionID : ""
  return id || "default"
}

const NEXUS_STREAM_BYTES = 2 * 1024 * 1024
const nexusSinks = new Map()

function safeIdentifier(value) {
  return typeof value === "string" && /^[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,95}$/.test(value) &&
    !/(?:sk-[A-Za-z0-9_-]{8,}|gh[pousr]_[A-Za-z0-9]+|xox[baprs]-[A-Za-z0-9-]+|AKIA[A-Z0-9]{16})/i.test(value)
    ? value : undefined
}

function nexusHome() {
  return resolve(process.env.EOS_HOME || join(homedir(), ".eos"))
}

function nexusEvent(cwd, session, kind, fields = {}) {
  if (!/^[a-zA-Z0-9_-]{1,95}$/.test(session || "") || session === "default") return
  let sink = nexusSinks.get(cwd)
  if (!sink) {
    if (nexusSinks.size >= CACHE_LIMIT) return
    sink = { queue: [], losses: new Set(), sessions: new Set(), draining: false }
    nexusSinks.set(cwd, sink)
  }
  // A hot session never waits for disk. The observation queue drops excess
  // work and reports loss once the consumer can keep up again.
  if (sink.queue.length >= 128) {
    if (sink.losses.size < 64) sink.losses.add(session)
    return
  }
  sink.queue.push({ session, kind, fields, ts: new Date().toISOString() })
  if (sink.draining) return
  sink.draining = true
  setImmediate(() => void drainNexus(cwd, sink))
}

function encodeNexus(kind, fields, ts = new Date().toISOString()) {
  return JSON.stringify({ schema: 1, id: randomUUID(), ts, host: "opencode", kind, ...fields }) + "\n"
}

async function drainNexus(cwd, sink) {
  try {
    const normalized = (await realpath(cwd)).replace(/\\/g, "/").replace(/\/$/, "")
    const key = createHash("sha256").update(process.platform === "win32" ? normalized.toLowerCase() : normalized).digest("hex").slice(0, 24)
    const directory = join(await realpath(nexusHome()).catch(() => nexusHome()), "evidence", "nexus", key)
    await mkdir(directory, { recursive: true })
    const equal = (left, right) => process.platform === "win32" ? left.toLowerCase() === right.toLowerCase() : left === right
    if (!equal(await realpath(directory), directory)) throw new Error("NEXUS evidence path is redirected")
    while (sink.queue.length || sink.losses.size) {
      const lost = sink.losses.values().next().value
      const event = sink.queue.length ? sink.queue.shift() : { session: lost, kind: "telemetry.loss", fields: {} }
      if (event.kind === "telemetry.loss") sink.losses.delete(event.session)
      const path = join(directory, `${event.session}.jsonl`)
      try {
        const existing = await realpath(path).catch(() => null)
        if (existing && !equal(existing, path)) continue
        const info = existing ? await stat(path) : null
        if (info && (!info.isFile() || info.nlink !== 1)) continue
        if (info && info.size >= NEXUS_STREAM_BYTES) {
          await rename(path, path + ".previous")
          await appendFile(path, encodeNexus("telemetry.loss", {}))
        }
        await appendFile(path, encodeNexus(event.kind, event.fields, event.ts))
      } catch {
        if (event.kind !== "telemetry.loss" && sink.losses.size < 64) sink.losses.add(event.session)
      }
    }
  } catch (error) {
    debug(error)
    for (const event of sink.queue.splice(0)) {
      if (sink.losses.size < 64) sink.losses.add(event.session)
    }
  } finally {
    sink.draining = false
  }
}

function nexusActivated(cwd, session, metadata) {
  if (!/^[a-zA-Z0-9_-]{1,95}$/.test(session || "") || session === "default") return
  const first = !nexusSinks.get(cwd)?.sessions.has(session)
  nexusEvent(cwd, session, first ? "session.started" : "session.resumed")
  const activeSink = nexusSinks.get(cwd)
  if (activeSink && !activeSink.sessions.has(session)) {
    activeSink.sessions.add(session)
    if (activeSink.sessions.size > 128) activeSink.sessions.delete(activeSink.sessions.values().next().value)
  }
  if (process.platform === "win32") setImmediate(() => void tryNexusOpen(cwd, session))
  if (metadata.routed === true) nexusEvent(cwd, session, "query.routed")
  if (metadata.resolved === true) nexusEvent(cwd, session, "context.resolved")
  for (const entry of (Array.isArray(metadata.skills) ? metadata.skills : []).slice(0, 8)) {
    const skill = safeIdentifier(typeof entry === "string" ? entry : entry?.name)
    if (skill) nexusEvent(cwd, session, "skill.selected", { skill, reason: entry?.reason })
  }
  for (const entry of (Array.isArray(metadata.agents) ? metadata.agents : []).slice(0, 6)) {
    const agent = safeIdentifier(entry)
    if (agent) nexusEvent(cwd, session, "agent.selected", { agent })
  }
}

async function tryNexusOpen(cwd, session) {
  try {
    const home = nexusHome()
    const prefPath = join(home, "nexus", "preferences.json")
    if ((await stat(prefPath)).size > 32768) return
    const preferences = JSON.parse((await readFile(prefPath, "utf8")).replace(/^\uFEFF/, ""))
    if (preferences.autoOpen !== true) return
    const configPath = join(home, "config.json")
    if ((await stat(configPath)).size > 32768) return
    const config = JSON.parse((await readFile(configPath, "utf8")).replace(/^\uFEFF/, ""))
    const version = config.active_version
    if (typeof version !== "string" || !VERSION_NAME.test(version)) return
    const prefix = join(home, "versions", version)
    const executable = join(prefix, "eos.exe")
    const manifest = JSON.parse(await readFile(join(prefix, "install-manifest.json"), "utf8"))
    const entry = manifest.entries?.find((item) => item.rel === "eos.exe")
    if (!entry || digest(await readFile(executable)) !== String(entry.sha256).toUpperCase()) return
    const child = spawn(executable, ["nexus", "--auto", "--workspace", cwd, "--session", session, "--host", "opencode"],
      { detached: true, stdio: "ignore", windowsHide: true })
    child.on("error", debug)
    child.unref()
  } catch { /* observing has no effect on the host */ }
}

function toolObservation(cwd, event, mode, children, pendingSkills) {
  const session = event?.sessionID
  const tool = safeIdentifier(event?.tool)
  if (!tool || !session || (!nexusSinks.get(cwd)?.sessions.has(session) && !children.has(session))) return
  const callId = event.callID || event.toolCallID || event.callId || event.id
  const correlation = typeof callId === "string" ? createHash("sha256").update(callId).digest("hex").slice(0, 24) : undefined
  nexusEvent(cwd, session, `tool.${mode}`, { tool, correlation })
  if (tool !== "skill") return
  const skill = safeIdentifier(event.input?.id || event.input?.name)
  const key = correlation ? `${session}:${correlation}` : null
  if (mode === "started" && skill && key) {
    if (pendingSkills.size >= 128) pendingSkills.delete(pendingSkills.keys().next().value)
    pendingSkills.set(key, skill)
  } else if (mode !== "started") {
    const loaded = skill || pendingSkills.get(key)
    pendingSkills.delete(key)
    if (mode === "completed" && loaded) nexusEvent(cwd, session, "skill.loaded", { skill: loaded, correlation })
    if (mode === "failed" && loaded) nexusEvent(cwd, session, "skill.unavailable", { skill: loaded, correlation })
  }
}

// A subagent's prompt is written by the agent that spawned it, never by the user, so it is never recorded as the
// user's authority. Child sessions are learned from their creation event, whichever event shape the host uses.
const childSessions = new Set()
function noteChildSession(event) {
  const data = event?.data || event?.properties || {}
  const id = data.sessionID || data.info?.id
  const parent = data.parentID || data.info?.parentID
  if (event?.type === "session.created" && id && parent) {
    if (childSessions.size >= 512) childSessions.delete(childSessions.values().next().value)
    childSessions.add(String(id))
  }
}

function observeRuntime(cwd, event, children, steps, activeAgents) {
  noteChildSession(event)
  const data = event?.data || event?.properties || {}
  const location = event?.location?.directory || data.location?.directory
  const normalized = (path) => process.platform === "win32" ? resolve(path).toLowerCase() : resolve(path)
  if (typeof location === "string" && normalized(location) !== normalized(cwd)) return
  const session = data.sessionID
  if (!session) return
  const known = (id) => nexusSinks.get(cwd)?.sessions.has(id) || children.has(id)
  if (event.type === "session.created" && data.parentID && known(data.parentID)) {
    if (children.size >= 128) children.delete(children.keys().next().value)
    children.set(session, { parent: data.parentID, agent: safeIdentifier(data.agent), running: false })
    return
  }
  if (!known(session)) return
  const child = children.get(session)
  const correlation = safeIdentifier(data.assistantMessageID)
  if (event.type === "session.step.started") {
    const provider = safeIdentifier(data.model?.providerID)
    const model = safeIdentifier(data.model?.id || data.model?.modelID)
    if (correlation) {
      if (steps.size >= 256) steps.delete(steps.keys().next().value)
      steps.set(correlation, { provider, model })
    }
    nexusEvent(cwd, session, "session.resumed")
    const currentAgent = safeIdentifier(data.agent)
    if (!activeAgents.has(session) && currentAgent) {
      if (activeAgents.size >= 128) activeAgents.delete(activeAgents.keys().next().value)
      activeAgents.set(session, currentAgent)
      if (!child) nexusEvent(cwd, session, "agent.started", { agent: currentAgent, correlation: session })
    }
    if (child && !child.running) {
      const agent = currentAgent || child.agent
      if (agent) {
        child.agent = agent
        child.running = true
        nexusEvent(cwd, child.parent, "agent.started", { agent, correlation: session,
          parent: children.get(child.parent)?.agent || activeAgents.get(child.parent) })
      }
    }
    if (model || provider) nexusEvent(cwd, session, "model.reported", { model, provider, correlation })
  } else if (event.type === "session.step.ended") {
    const fields = { ...steps.get(correlation), correlation }
    steps.delete(correlation)
    for (const [key, value] of [["input_tokens", data.tokens?.input], ["output_tokens", data.tokens?.output], ["cost", data.cost]]) {
      if (Number.isFinite(value) && value >= 0) fields[key] = value
    }
    nexusEvent(cwd, session, "model.reported", fields)
  } else if (event.type === "session.skill.activated") {
    const skill = safeIdentifier(data.name)
    if (skill) nexusEvent(cwd, session, "skill.loaded", { skill, correlation: safeIdentifier(data.id) })
  } else if (event.type === "permission.replied" && data.reply === "reject") {
    nexusEvent(cwd, session, "security.denied", { correlation: safeIdentifier(data.requestID) })
  } else if (event.type === "session.deleted" || event.type?.startsWith("session.execution.")) {
    const terminal = event.type.split(".").at(-1)
    nexusEvent(cwd, session, terminal === "deleted" ? "session.ended" : "session.idle")
    const agent = activeAgents.get(session)
    if (agent && !child && terminal !== "deleted") {
      nexusEvent(cwd, session, terminal === "succeeded" ? "agent.completed" : "agent.failed", { agent, correlation: session })
    }
    activeAgents.delete(session)
    if (child?.running && ["succeeded", "failed", "interrupted"].includes(terminal)) {
      nexusEvent(cwd, child.parent, terminal === "succeeded" ? "agent.completed" : "agent.failed",
        { agent: child.agent, correlation: session })
      child.running = false
    }
    if (terminal === "deleted") children.delete(session)
  }
}

async function observeV2(ctx, cwd) {
  const children = new Map()
  const steps = new Map()
  const activeAgents = new Map()
  const pendingSkills = new Map()
  const lastMcpCheck = new Map()
  await ctx.tool?.hook("execute.before", (event) => toolObservation(cwd, event, "started", children, pendingSkills))
  await ctx.tool?.hook("execute.after", (event) => {
    if (event.status === "completed" || event.status === "error") {
      toolObservation(cwd, event, event.status === "completed" ? "completed" : "failed", children, pendingSkills)
    }
  })
  await ctx.session.hook("model.request", (event) => {
    if (event.kind !== "primary") return
    const session = event.sessionID
    if (!nexusSinks.get(cwd)?.sessions.has(session) && !children.has(session)) return
    const model = safeIdentifier(event.model?.id)
    const provider = safeIdentifier(event.model?.providerID)
    nexusEvent(cwd, session, "session.heartbeat")
    if (model || provider) nexusEvent(cwd, session, "model.reported", { model, provider })
    if (typeof ctx.mcp?.list === "function" && Date.now() - (lastMcpCheck.get(session) || 0) > 15000) {
      if (lastMcpCheck.size >= 128) lastMcpCheck.delete(lastMcpCheck.keys().next().value)
      lastMcpCheck.set(session, Date.now())
      void reportMcp(ctx, cwd, session)
    }
  })
  if (typeof ctx.event?.subscribe === "function") {
    const controller = new AbortController()
    void (async () => {
      try {
        for await (const event of ctx.event.subscribe({ signal: controller.signal,
          types: ["session.created", "session.deleted", "session.step.started", "session.step.ended", "session.skill.activated",
            "session.execution.succeeded", "session.execution.failed", "session.execution.interrupted", "permission.replied"] })) {
          observeRuntime(cwd, event, children, steps, activeAgents)
          const turn = v2Event(event)
          const place = event?.location?.directory || (event?.data || {}).location?.directory
          const here = (path) => process.platform === "win32" ? resolve(path).toLowerCase() : resolve(path)
          const mine = !place || here(place) === here(cwd)
          // Only a primary session this plugin is observing is continued: never a subagent's.
          if (turn && mine && !children.has(turn.properties.sessionID) && nexusSinks.get(cwd)?.sessions.has(turn.properties.sessionID) !== false) {
            onSessionEvent((id, text) => ctx.session.prompt({ sessionID: id, text }), cwd, turn).catch(debug)
          }
        }
      } catch (error) { debug(error) }
    })()
    return () => controller.abort()
  }
}

async function reportMcp(ctx, cwd, session) {
  try {
    const result = await ctx.mcp.list()
    const entries = Array.isArray(result) ? result : result?.data
    if (!Array.isArray(entries)) return
    for (const item of entries.slice(0, 64)) {
      const server = safeIdentifier(item?.name)
      if (!server) continue
      const status = typeof item.status === "string" ? item.status : item.status?.type || item.status?.status
      const observed = ["connected", "pending", "disabled", "failed", "needs_auth"].includes(status) ? status : undefined
      nexusEvent(cwd, session, "mcp.reported", { server, connection_status: observed })
    }
  } catch (error) { debug(error) }
}

async function resolveBlock(event, cwd) {
  const key = sessionKey(event)
  // The context event carries the transcript, not the prompt draft, so the
  // task comes from the messages when they are readable and from the entry the
  // prompt hook warmed otherwise.
  const task = taskText(event && event.prompt && event.prompt.text) || latestUserTask(event && event.messages)
  if (task) return await activationFor(key, task, cwd, key)
  const known = activations.get(key)
  return known ? await known.block : activationFor(key, "", cwd, key)
}

async function install(ctx) {
  const cwd = (ctx && ctx.location && ctx.location.directory) || process.cwd()

  // Prompt admission is the one moment the task text is known exactly. Warming
  // the activation here keeps the model request itself from waiting on the
  // router, and it runs once per prompt instead of once per model step.
  await ctx.session.hook("prompt", (event) => {
    try {
      const key = sessionKey(event)
      // A message the plugin did not send is the user driving again; one it sent itself is not.
      onUserTurn(key)
      const task = taskText(event && event.prompt && event.prompt.text)
      // A turn without a resolvable task must not inherit the previous turn's
      // activation, so the entry is dropped instead of left behind.
      if (!task) {
        activations.delete(key)
        return
      }
      const known = activations.get(key)
      if (!known || known.task !== task) {
        activationFor(key, task, cwd, key)
        if (!childSessions.has(key)) recordIntent(cwd, key, task)
      }
    } catch (error) {
      debug(error)
    }
  })

  await ctx.session.hook("context", async (event) => {
    try {
      const block = await resolveBlock(event, cwd)
      if (!block?.text) return
      if (Array.isArray(event.system)) {
        event.system.push({ type: "text", text: block.text })
        observeDiscipline(cwd, event, block)
      }
    } catch (error) {
      debug(error)
    }
  })

  // A compacted session must re-read the current map and work state instead of
  // reusing the block that was valid before compaction.
  try {
    if (typeof ctx.session.hook === "function") {
      await ctx.session.hook("compaction", (event) => {
        activations.delete(sessionKey(event))
      })
    }
  } catch {
    // The host may not expose compaction; context epoch still invalidates.
  }
}

async function serveV1(input, output, cwd) {
  try {
    const task = taskText(lastUserText(input))
    const block = await activationFor(sessionKey(input), task, cwd, sessionKey(input))
    if (!block?.text) return
    if (Array.isArray(output?.system)) output.system.push(block.text)
    else if (typeof output?.system === "string") output.system = output.system + "\n" + block.text
    else return
    observeDiscipline(cwd, input, block)
  } catch (error) {
    debug(error)
  }
}

// Completion gate for OpenCode. OpenCode cannot refuse the end of a turn, but it emits
// `session.idle` and accepts a follow-up prompt, so the same bounded, progress-aware decision the
// Claude Code and Codex Stop hook makes is asked of the engine and, only when it says "block",
// sent back as a new prompt. A user abort, the stall limit and the per-session cap all end it.
const continuation = { aborted: new Set(), active: new Set(), pending: new Set(), busy: new Set(), total: new Map() }
// The assistant's latest words per session, so the gate can tell a repeated message from progress. Bounded:
// one text per session, one role per message, both dropped with the session.
const spoken = { roles: new Map(), text: new Map() }
const SPOKEN_ROLE_CAP = 400

function noteSpoken(event) {
  const type = event?.type
  const props = event?.properties || {}
  if (type === "message.updated") {
    const info = props.info || {}
    if (info.id && typeof info.role === "string") {
      if (spoken.roles.size >= SPOKEN_ROLE_CAP) spoken.roles.delete(spoken.roles.keys().next().value)
      spoken.roles.set(info.id, info.role)
    }
  } else if (type === "message.part.updated") {
    const part = props.part || {}
    if (part.type === "text" && typeof part.text === "string" && part.sessionID &&
        spoken.roles.get(part.messageID) === "assistant") spoken.text.set(String(part.sessionID), part.text.slice(0, 4000))
  }
}
const CONTINUE_SESSION_CAP = 12

// Off by default. EOS observes the end of a turn and never asks the agent to continue; the engine's Stop
// collector returns no decision. `1` re-enables the legacy continuation loop for the plugin's own tests only.
function continuationEnabled() {
  return process.env.EOS_OPENCODE_CONTINUE === "1"
}

// The user's own message authorises the work it asks for. Claude Code and Codex record that in their prompt
// hook; OpenCode routes on its own, so the plugin hands the same message to the engine's intent entry. Fire and
// forget: a failure here never delays or blocks the prompt.
function recordIntent(cwd, session, task) {
  try {
    const live = locateEngine(cwd)
    if (!live || live.problem) return
    const child = spawn(live.python, ["-B", join(live.engine, "tools", "eos_host_hooks.py"), "intent", "opencode"],
      { cwd: live.engine, windowsHide: true, stdio: ["pipe", "ignore", "ignore"] })
    const timer = setTimeout(() => { try { child.kill() } catch {} }, 20000)
    child.on("error", () => clearTimeout(timer))
    child.on("close", () => clearTimeout(timer))
    child.stdin.end(JSON.stringify({ hook_event_name: "UserPromptSubmit", session_id: String(session), cwd, prompt: task }))
  } catch (error) { debug(error) }
}

function stopVerdict(cwd, session, active, lastMessage) {
  return new Promise((resolvePromise) => {
    let live
    try {
      live = locateEngine(cwd)
    } catch (error) {
      debug(error)
      resolvePromise(null)
      return
    }
    if (!live || live.problem) {
      resolvePromise(null)
      return
    }
    let child
    try {
      child = spawn(live.python, ["-B", join(live.engine, "tools", "eos_host_hooks.py"), "stop", "opencode"],
        { cwd, windowsHide: true })
    } catch (error) {
      debug(error)
      resolvePromise(null)
      return
    }
    let out = ""
    const timer = setTimeout(() => {
      try { child.kill() } catch {}
      resolvePromise(null)
    }, 10000)
    child.stdout?.on("data", (d) => { if (out.length < MAX_BLOCK_CHARS) out += d.toString() })
    child.on("error", () => { clearTimeout(timer); resolvePromise(null) })
    child.on("close", () => {
      clearTimeout(timer)
      try {
        const verdict = JSON.parse(out.trim())
        resolvePromise(verdict && verdict.decision === "block" && typeof verdict.reason === "string" ? verdict.reason : null)
      } catch {
        resolvePromise(null)
      }
    })
    const payload = { hook_event_name: "Stop", session_id: String(session), cwd, stop_hook_active: active,
      last_assistant_message: String(lastMessage || "").slice(0, 4000) }
    try {
      child.stdin.end(JSON.stringify(payload))
    } catch (error) {
      debug(error)
    }
  })
}

// V2 reports the end of a turn as an execution event. The same decision applies: success is an idle
// session, an interrupt is the user's stop, and a failure never continues.
function v2Event(event) {
  const data = event?.data || event?.properties || {}
  const session = data.sessionID
  if (!session) return null
  if (event.type === "session.execution.succeeded") return { type: "session.idle", properties: { sessionID: session } }
  if (event.type === "session.execution.interrupted") {
    return { type: "session.error", properties: { sessionID: session, error: { name: "MessageAbortedError" } } }
  }
  if (event.type === "session.deleted") return { type: "session.deleted", properties: { sessionID: session } }
  return null
}

async function onSessionEvent(send, cwd, event) {
  const type = event?.type
  noteSpoken(event)
  const session = event?.properties?.sessionID || event?.properties?.info?.id
  if (!session) return
  if (type === "session.error") {
    // The user's own stop (Esc / abort) is final: nothing may continue after it.
    const name = event?.properties?.error?.name
    if (name === "MessageAbortedError" || name === "AbortError") continuation.aborted.add(session)
    return
  }
  if (type === "session.deleted") {
    forgetContinuation(session)
    return
  }
  if (type !== "session.idle" || !continuationEnabled() || continuation.aborted.has(session)) return
  // One decision at a time per session: duplicate idle events must not send two prompts.
  if (continuation.busy.has(session)) return
  if ((continuation.total.get(session) || 0) >= CONTINUE_SESSION_CAP) return
  continuation.busy.add(session)
  try {
    // "Continuing" means a continuation of ours is still the latest thing in this session; only
    // a user message clears it. Time does not: a slow turn is still the same chain.
    const reason = await stopVerdict(cwd, session, continuation.active.has(session), spoken.text.get(String(session)) || "")
    if (!reason || continuation.aborted.has(session)) return
    continuation.active.add(session)
    continuation.pending.add(session)
    continuation.total.set(session, (continuation.total.get(session) || 0) + 1)
    try {
      await send(session, reason)
      nexusEvent(cwd, String(session), "completion.continued")
    } catch (error) {
      continuation.pending.delete(session)
      debug(error)
    }
  } finally {
    continuation.busy.delete(session)
  }
}

function forgetContinuation(session) {
  for (const set of [continuation.aborted, continuation.active, continuation.pending, continuation.busy]) set.delete(session)
  continuation.total.delete(session)
  spoken.text.delete(String(session))
}

// The prompt the plugin sends itself arrives at chat.params like any other. It must not be mistaken
// for the user: only a message the plugin did not send clears the chain, the abort and the budget.
function onUserTurn(session) {
  if (continuation.pending.delete(session)) return
  spoken.text.delete(String(session))
  continuation.aborted.delete(session)
  continuation.active.delete(session)
  continuation.total.delete(session)
}

export default {
  // V2 reads this definition: `id` identifies the plugin in status and
  // diagnostics, `setup` registers hooks on the domains that own them.
  id: "eos.activation",
  // Exposed on the definition, not as a named export: a V1 host treats every
  // exported function as a plugin.
  resolveEngine: locateEngine,
  async setup(ctx) {
    debugStatus("registering OpenCode hooks")
    await install(ctx)
    try {
      return await observeV2(ctx, (ctx?.location?.directory) || process.cwd())
    } catch (error) { debug(error) }
  },
  // V1 hosts call `server()`; V2 reads `id`/`setup` and ignores it. One
  // deployed file therefore works on either host.
  async server(options) {
    const cwd = (options && (options.worktree || options.directory)) || process.cwd()
    const client = options && options.client
    return {
      "chat.params": (input, output) => {
        // A new user message ends any earlier abort: the user is driving again.
        onUserTurn(sessionKey(input))
        return serveV1(input, output, cwd)
      },
      ...(client && client.session && typeof client.session.promptAsync === "function"
        ? { event: ({ event }) => onSessionEvent(
          (id, text) => client.session.promptAsync({ path: { id }, body: { parts: [{ type: "text", text }] } }),
          cwd, event).catch(debug) } : {}),
    }
  },
}


