/**
 * Test for the EOS activation plugin.
 *
 * The plugin is the "no Chief Architect dependency" mechanism: the host asks it
 * for context on its own session lifecycle and EOS answers with the project,
 * the rules, the relevant skills, the specialist set and the gate.
 *
 * The test loads the plugin, gives it a fake host and a fake `eos` command, and
 * asserts that:
 *   1. the default export is a host definition (id + setup, and a V1 server()),
 *   2. the block is injected into the system prompt and nothing else changes,
 *   3. one user turn activates EOS once, not once per model step,
 *   4. a resumed session (no prompt hook) still activates from its transcript,
 *   5. a missing engine is visible as UNAVAILABLE; an empty turn skips task routing.
 *
 * Run: node engine/host-plugins/opencode/eos-activation.test.mjs
 */
import { mkdtempSync, writeFileSync, readFileSync, rmSync, mkdirSync, realpathSync } from "node:fs"
import { tmpdir } from "node:os"
import { join, dirname } from "node:path"
import { fileURLToPath } from "node:url"

const here = dirname(fileURLToPath(import.meta.url))
const pluginPath = join(here, "eos-activation.js")

let failures = 0
function check(name, condition, detail = "") {
  if (condition) {
    console.log(`PASS ${name}`)
  } else {
    failures += 1
    console.log(`FAIL ${name}${detail ? " — " + detail : ""}`)
  }
}

/**
 * A fake engine: prints the given context block, and records one run per
 * invocation. The plugin is told about it through EOS_ACTIVATE_COMMAND, so the
 * test never depends on an installed EOS.
 */
function fakeEngine(dir, body) {
  const content = join(dir, "context.txt")
  writeFileSync(content, body, "utf8")
  const runs = join(dir, "runs.txt")
  const script = join(dir, "fake-engine.mjs")
  writeFileSync(
    script,
    `import { appendFileSync, readFileSync } from "node:fs"\n` +
      `appendFileSync(${JSON.stringify(runs)}, "x")\n` +
      `process.stdout.write(readFileSync(${JSON.stringify(content)}, "utf8"))\n`,
    "utf8",
  )
  return {
    command: ["node", script],
    runs() {
      try {
        return readFileSync(runs, "utf8").length
      } catch {
        return 0
      }
    },
  }
}

let loads = 0
async function loadPlugin() {
  loads += 1
  const spec = "file://" + pluginPath.replace(/\\/g, "/") + "?v=" + loads + "-" + Date.now()
  const mod = await import(spec)
  return mod.default
}

/** The smallest host surface the plugin is allowed to depend on. */
function fakeHost(directory) {
  const hooks = {}
  return {
    hooks,
    ctx: {
      location: { directory, project: { id: "test", directory, canonical: directory } },
      session: {
        async hook(name, callback) {
          hooks[name] = callback
          return {
            dispose: async () => {
              delete hooks[name]
            },
          }
        },
      },
    },
  }
}

function promptEvent(text) {
  return { sessionID: "s1", prompt: { text, files: [], agents: [], skills: [] }, metadata: {}, delivery: "steer" }
}

function contextEvent(system, messages = []) {
  return { sessionID: "s1", agent: "build", system, messages, tools: {}, options: {} }
}

function userMessage(text) {
  return { role: "user", content: [{ type: "text", text }] }
}

async function main() {
  const originalCommand = process.env.EOS_ACTIVATE_COMMAND

  // 1. the engine answers -> the block is injected into the system prompt
  {
    const dir = mkdtempSync(join(tmpdir(), "eos-plugin-"))
    const block = "<eos-context>project: bighero | risk: high</eos-context>"
    process.env.EOS_ACTIVATE_COMMAND = JSON.stringify(fakeEngine(dir, block).command)
    const plugin = await loadPlugin()

    check("the definition carries an id", typeof plugin.id === "string" && plugin.id.length > 0)
    check("the definition carries a setup function", typeof plugin.setup === "function")
    check("the V1 entrypoint is still offered", typeof plugin.server === "function")

    const host = fakeHost(dir)
    await plugin.setup(host.ctx)
    check("the prompt hook is registered", typeof host.hooks.prompt === "function")
    check("the context hook is registered", typeof host.hooks.context === "function")

    await host.hooks.prompt(promptEvent("BigHero'da entry bug var"))
    const event = contextEvent([{ type: "text", text: "existing system prompt" }])
    await host.hooks.context(event)

    check(
      "the context block is injected into the system prompt",
      event.system.some((part) => typeof part.text === "string" && part.text.includes("eos-context")),
      JSON.stringify(event.system),
    )
    check(
      "the existing system prompt is preserved",
      event.system[0].text === "existing system prompt",
    )
    check("no tool is added", Object.keys(event.tools).length === 0)
    check("no permission is added", event.permission === undefined)
    check("no request option is overridden", Object.keys(event.options).length === 0)

    delete process.env.EOS_ACTIVATE_COMMAND
    rmSync(dir, { recursive: true, force: true })
  }

  // 2. one turn with several model steps -> the router runs once
  {
    const dir = mkdtempSync(join(tmpdir(), "eos-plugin-once-"))
    const engine = fakeEngine(dir, "<eos-context>once</eos-context>")
    process.env.EOS_ACTIVATE_COMMAND = JSON.stringify(engine.command)
    const plugin = await loadPlugin()
    const host = fakeHost(dir)
    await plugin.setup(host.ctx)

    await host.hooks.prompt(promptEvent("indicator RE formatini kontrol et"))
    await host.hooks.context(contextEvent([]))
    await host.hooks.context(contextEvent([]))
    await host.hooks.context(contextEvent([]))

    check("one user turn activates EOS once", engine.runs() === 1, `runs=${engine.runs()}`)

    await host.hooks.prompt(promptEvent("baska bir gorev"))
    await host.hooks.context(contextEvent([]))
    check("a new turn activates again", engine.runs() === 2, `runs=${engine.runs()}`)

    delete process.env.EOS_ACTIVATE_COMMAND
    rmSync(dir, { recursive: true, force: true })
  }

  // 3. a resumed session has no prompt hook -> the transcript activates it
  {
    const dir = mkdtempSync(join(tmpdir(), "eos-plugin-resume-"))
    const engine = fakeEngine(dir, "<eos-context>resumed</eos-context>")
    process.env.EOS_ACTIVATE_COMMAND = JSON.stringify(engine.command)
    const plugin = await loadPlugin()
    const host = fakeHost(dir)
    await plugin.setup(host.ctx)

    const event = contextEvent([], [userMessage("devam eden gorev"), { role: "assistant", content: [] }])
    await host.hooks.context(event)

    check(
      "a resumed session still activates from its transcript",
      event.system.some((part) => part.text.includes("resumed")),
      JSON.stringify(event.system),
    )

    delete process.env.EOS_ACTIVATE_COMMAND
    rmSync(dir, { recursive: true, force: true })
  }

  // 4. the engine is missing -> nothing is injected, nothing breaks
  {
    const dir = mkdtempSync(join(tmpdir(), "eos-plugin-empty-"))
    process.env.EOS_ACTIVATE_COMMAND = JSON.stringify([join(dir, "no-such-engine")])
    const plugin = await loadPlugin()
    const host = fakeHost(dir)
    await plugin.setup(host.ctx)

    let threw = false
    const event = contextEvent([{ type: "text", text: "existing system prompt" }])
    try {
      await host.hooks.prompt(promptEvent("something"))
      await host.hooks.context(event)
    } catch {
      threw = true
    }

    delete process.env.EOS_ACTIVATE_COMMAND
    rmSync(dir, { recursive: true, force: true })

    check("a missing engine does not break the session", !threw)
    check("a missing engine is visible, not silent", event.system.length === 2,
          JSON.stringify(event.system))
    check("the failure block says UNAVAILABLE",
          JSON.stringify(event.system).includes("UNAVAILABLE"))
  }

  // 5. an empty turn cannot route or supply cached task-specific context
  {
    const dir = mkdtempSync(join(tmpdir(), "eos-plugin-blank-"))
    const engine = fakeEngine(dir, "<eos-context>should-not-appear</eos-context>")
    process.env.EOS_ACTIVATE_COMMAND = JSON.stringify(engine.command)
    const plugin = await loadPlugin()
    const host = fakeHost(dir)
    await plugin.setup(host.ctx)

    await host.hooks.prompt(promptEvent("   "))
    const event = contextEvent([])
    await host.hooks.context(event)

    check("an empty turn injects no task context", !JSON.stringify(event.system).includes("<eos-context"))
    check("an empty turn runs no engine", engine.runs() === 0, `runs=${engine.runs()}`)

    delete process.env.EOS_ACTIVATE_COMMAND
    rmSync(dir, { recursive: true, force: true })
  }

  // 6. a post-write epoch change invalidates the cached block
  //
  // `post_write` bumps `.agents/state/context.epoch`. If the plugin ignores it,
  // the next model step keeps the context that predates the write. This was a
  // real defect: a missing `existsSync` import made `contextEpoch` throw and
  // return "0" for every call, so the cache never invalidated.
  {
    const dir = mkdtempSync(join(tmpdir(), "eos-plugin-epoch-"))
    const engine = fakeEngine(dir, "<eos-context>epoch</eos-context>")
    process.env.EOS_ACTIVATE_COMMAND = JSON.stringify(engine.command)
    const plugin = await loadPlugin()
    const host = fakeHost(dir)
    await plugin.setup(host.ctx)

    const state = join(dir, ".agents", "state")
    mkdirSync(state, { recursive: true })
    writeFileSync(join(state, "context.epoch"), "1\n", "utf8")

    await host.hooks.prompt(promptEvent("epoch test"))
    await host.hooks.context(contextEvent([], [userMessage("epoch test")]))
    check("the first context request runs the engine once", engine.runs() === 1,
          `runs=${engine.runs()}`)

    await host.hooks.context(contextEvent([], [userMessage("epoch test")]))
    check("an unchanged epoch keeps the cached block", engine.runs() === 1,
          `runs=${engine.runs()}`)

    writeFileSync(join(state, "context.epoch"), "2\n", "utf8")
    await host.hooks.context(contextEvent([], [userMessage("epoch test")]))
    check("a changed epoch invalidates the cached block", engine.runs() === 2,
          `runs=${engine.runs()}`)

    delete process.env.EOS_ACTIVATE_COMMAND
    rmSync(dir, { recursive: true, force: true })
  }

  // 7. a V1 host still gets a working chat.params hook
  {
    const dir = mkdtempSync(join(tmpdir(), "eos-plugin-v1-"))
    process.env.EOS_ACTIVATE_COMMAND = JSON.stringify(fakeEngine(dir, "<eos-context>v1</eos-context>").command)
    const plugin = await loadPlugin()
    const hooks = await plugin.server({ directory: dir, worktree: dir })
    const output = { system: ["existing system prompt"] }
    await hooks["chat.params"]({ message: { parts: [{ type: "text", text: "BigHero entry bug" }] } }, output)

    delete process.env.EOS_ACTIVATE_COMMAND
    rmSync(dir, { recursive: true, force: true })

    check("the V1 hook injects the block", output.system.some((s) => s.includes("eos-context")))
    check("the V1 hook preserves the system prompt", output.system[0] === "existing system prompt")
  }

  // 8. a workspace-local .agents engine wins over EOS_HOME
  //
  // The guard resolves `<workspace>/.agents` first. Activation must resolve the
  // same engine, or one session can be governed by two different EOS versions.
  {
    const dir = mkdtempSync(join(tmpdir(), "eos-plugin-local-engine-"))
    const tools = join(dir, ".agents", "tools")
    mkdirSync(tools, { recursive: true })
    writeFileSync(
      join(tools, "eos_activate.py"),
      'print("<eos-context>local-engine</eos-context>")\n',
      "utf8",
    )
    const originalPython = process.env.EOS_PYTHON
    const originalHome = process.env.EOS_HOME
    const originalOverride = process.env.EOS_ACTIVATE_COMMAND
    process.env.EOS_PYTHON = "python"
    process.env.EOS_HOME = join(dir, "no-global-home")
    {
      const real = realpathSync.native(dir).replace(/\\/g, "/").replace(/\/+$/, "")
      const key = process.platform === "win32" ? real.toLowerCase() : real
      mkdirSync(join(process.env.EOS_HOME, "state"), { recursive: true })
      writeFileSync(join(process.env.EOS_HOME, "state", "trust.json"),
        JSON.stringify({ schema: 1, workspaces: { [key]: { dev_engine: true } } }))
    }
    delete process.env.EOS_ACTIVATE_COMMAND
    const plugin = await loadPlugin()
    const host = fakeHost(dir)
    await plugin.setup(host.ctx)

    const event = contextEvent([], [userMessage("local engine test")])
    await host.hooks.context(event)
    check(
      "a local .agents engine is preferred over EOS_HOME",
      event.system.some((part) => typeof part.text === "string" &&
        part.text.includes("local-engine")),
      JSON.stringify(event.system),
    )

    if (originalPython === undefined) delete process.env.EOS_PYTHON
    else process.env.EOS_PYTHON = originalPython
    if (originalHome === undefined) delete process.env.EOS_HOME
    else process.env.EOS_HOME = originalHome
    if (originalOverride === undefined) delete process.env.EOS_ACTIVATE_COMMAND
    else process.env.EOS_ACTIVATE_COMMAND = originalOverride
    rmSync(dir, { recursive: true, force: true })
  }

  // 9. the completion gate on session.idle: bounded, off unless enabled, user abort is final
  {
    const dir = mkdtempSync(join(tmpdir(), "eos-plugin-continue-"))
    const tools = join(dir, ".agents", "tools")
    mkdirSync(tools, { recursive: true })
    writeFileSync(join(tools, "eos_activate.py"), 'print("x")\n', "utf8")
    writeFileSync(join(tools, "eos_host_hooks.py"), [
      "import json, sys",
      "payload = json.load(sys.stdin)",
      "assert payload['hook_event_name'] == 'Stop' and sys.argv[1:] == ['stop', 'opencode']",
      "print(json.dumps({'decision': 'block', 'reason': 'continue item 2 active=%s said=%s' % (payload['stop_hook_active'], payload['last_assistant_message'])}))",
    ].join("\n") + "\n", "utf8")
    const saved = { py: process.env.EOS_PYTHON, home: process.env.EOS_HOME, cmd: process.env.EOS_ACTIVATE_COMMAND,
      on: process.env.EOS_OPENCODE_CONTINUE }
    process.env.EOS_PYTHON = "python"
    process.env.EOS_HOME = join(dir, "no-global-home")
    const real = realpathSync.native(dir).replace(/\\/g, "/").replace(/\/+$/, "")
    const key = process.platform === "win32" ? real.toLowerCase() : real
    mkdirSync(join(process.env.EOS_HOME, "state"), { recursive: true })
    writeFileSync(join(process.env.EOS_HOME, "state", "trust.json"),
      JSON.stringify({ schema: 1, workspaces: { [key]: { dev_engine: true } } }))
    delete process.env.EOS_ACTIVATE_COMMAND
    const sent = []
    let hooksRef = null
    // The host delivers the plugin's own prompt to chat.params like any other message.
    const client = { session: { promptAsync: async (request) => {
      sent.push(request)
      if (hooksRef) await hooksRef["chat.params"]({ sessionID: request.path.id, message: { parts: request.body.parts } }, { system: [] })
    } } }
    const plugin = await loadPlugin()
    const hooks = await plugin.server({ directory: dir, worktree: dir, client })
    hooksRef = hooks
    const idle = (id) => hooks.event({ event: { type: "session.idle", properties: { sessionID: id } } })

    delete process.env.EOS_OPENCODE_CONTINUE
    await idle("ses_a")
    check("continuation is off by default: EOS never asks the agent to continue", sent.length === 0)

    process.env.EOS_OPENCODE_CONTINUE = "1"
    await idle("ses_a")
    check("an idle session with an open objective is continued",
      sent.length === 1 && sent[0].body.parts[0].text.includes("continue item 2 active=False"),
      JSON.stringify(sent))
    await idle("ses_a")
    check("a second idle inside the window reports the chain as continuing",
      sent.length === 2 && sent[1].body.parts[0].text.includes("active=True"))

    await hooks.event({ event: { type: "session.error", properties: { sessionID: "ses_a",
      error: { name: "MessageAbortedError" } } } })
    await idle("ses_a")
    check("a user abort is final", sent.length === 2)
    await hooks["chat.params"]({ sessionID: "ses_a", message: { parts: [{ type: "text", text: "go on please" }] } }, { system: [] })
    await idle("ses_a")
    check("a new user message ends the abort", sent.length === 3)

    // the assistant's own latest words reach the gate, so a repeated message can be told from progress
    await hooks.event({ event: { type: "message.updated", properties: { info: { id: "m_u", role: "user", sessionID: "ses_d" } } } })
    await hooks.event({ event: { type: "message.updated", properties: { info: { id: "m_a", role: "assistant", sessionID: "ses_d" } } } })
    await hooks.event({ event: { type: "message.part.updated", properties: { part: { type: "text", messageID: "m_u", sessionID: "ses_d", text: "user words" } } } })
    await hooks.event({ event: { type: "message.part.updated", properties: { part: { type: "text", messageID: "m_a", sessionID: "ses_d", text: "assistant words" } } } })
    const beforeSaid = sent.length
    await idle("ses_d")
    check("the gate receives the assistant's last message, never the user's",
      sent.length === beforeSaid + 1 && sent[beforeSaid].body.parts[0].text.includes("said=assistant words") &&
      !sent[beforeSaid].body.parts[0].text.includes("user words"), JSON.stringify(sent[beforeSaid]))

    // duplicate idle events in flight send one prompt, not two
    const before = sent.length
    await Promise.all([idle("ses_c"), idle("ses_c")])
    check("concurrent idle events send a single continuation", sent.length === before + 1)
    // a real user message ends the chain: the next round starts as a fresh one (active=False)
    await hooks["chat.params"]({ sessionID: "ses_c", message: { parts: [{ type: "text", text: "new task" }] } }, { system: [] })
    await idle("ses_c")
    check("a user message resets the chain", sent[sent.length - 1].body.parts[0].text.includes("active=False"))
    await hooks.event({ event: { type: "session.deleted", properties: { sessionID: "ses_c" } } })

    for (let n = 0; n < 20; n++) await idle("ses_b")
    check("a session is continued at most 12 times", sent.filter((s) => s.path.id === "ses_b").length === 12)

    const noApi = await plugin.server({ directory: dir, worktree: dir })
    check("without a session API there is no event hook (no pretend enforcement)", noApi.event === undefined)

    for (const [name, value] of [["EOS_PYTHON", saved.py], ["EOS_HOME", saved.home],
      ["EOS_ACTIVATE_COMMAND", saved.cmd], ["EOS_OPENCODE_CONTINUE", saved.on]]) {
      if (value === undefined) delete process.env[name]
      else process.env[name] = value
    }
    rmSync(dir, { recursive: true, force: true })
  }

  process.env.EOS_ACTIVATE_COMMAND = originalCommand
  console.log(failures === 0 ? "\nplugin test: PASS" : `\nplugin test: FAIL (${failures})`)
  process.exit(failures === 0 ? 0 : 1)
}

main()
