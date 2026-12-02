// The canonical engine contract, exercised against both plugins.
import assert from "node:assert/strict"
import { createHash } from "node:crypto"
import { mkdirSync, mkdtempSync, realpathSync, rmSync, writeFileSync } from "node:fs"
import { tmpdir } from "node:os"
import { dirname, join } from "node:path"
import { test } from "node:test"
import activation from "./eos-activation.js"
import * as guard from "./eos-guard.js"

const sha = (data) => createHash("sha256").update(data).digest("hex").toUpperCase()
const FILES = {
  "tools/decision.py": "# decision v2\n",
  "tools/eos_activate.py": "# activate v2\n",
  "router/route_task.py": "# router v2\n",
}

function put(path, content) {
  mkdirSync(dirname(path), { recursive: true })
  writeFileSync(path, content)
}

function install(home, version = "2.0.0") {
  const dir = join(home, "versions", version)
  const entries = Object.entries(FILES).map(([rel, content]) => {
    put(join(dir, "engine", rel), content)
    return { rel: "engine/" + rel, sha256: sha(content) }
  })
  put(join(dir, "install-manifest.json"), JSON.stringify({ version, runtime_mode: "system", entries }))
  const feed = entries.map((item) => `${item.rel.slice(7)}:${item.sha256}\n`).join("")
  put(join(home, "config.json"), JSON.stringify({ active_version: version,
    versions: [{ version, dir, engine_manifest_sha256: sha(feed) }] }))
  return join(dir, "engine")
}

function approveDevEngine(home, root) {
  const real = realpathSync.native(root).replace(/\\/g, "/").replace(/\/+$/, "")
  const key = process.platform === "win32" ? real.toLowerCase() : real
  put(join(home, "state", "trust.json"), JSON.stringify({ schema: 1, workspaces: { [key]: { dev_engine: true } } }))
}

function workspace(root, { managed, stale }) {
  for (const [rel, content] of Object.entries(FILES)) {
    put(join(root, ".agents", rel), stale && rel.startsWith("router/") ? "# router v1\n" : content)
  }
  if (managed) put(join(root, ".agents", ".eos-install.json"), JSON.stringify({ version: "old" }))
  return root
}

for (const [name, resolve] of [["activation", activation.resolveEngine], ["guard", guard.resolveEngine]]) {
  const run = (title, options, check) => test(`${name}: ${title}`, () => {
    const base = mkdtempSync(join(tmpdir(), "eos-resolver-"))
    const before = { home: process.env.EOS_HOME, engine: process.env.EOS_ENGINE }
    try {
      const home = join(base, "home")
      mkdirSync(home)
      process.env.EOS_HOME = home
      delete process.env.EOS_ENGINE
      const engine = options.installed === false ? "" : install(home)
      if (options.corrupt) put(join(home, "config.json"), "{")
      const root = workspace(join(base, "ws"), options)
      if (options.approved) approveDevEngine(home, root)
      check(resolve(root), { engine, local: join(root, ".agents") })
    } finally {
      for (const [key, value] of [["EOS_HOME", before.home], ["EOS_ENGINE", before.engine]]) {
        if (value === undefined) delete process.env[key]
        else process.env[key] = value
      }
      rmSync(base, { recursive: true, force: true })
    }
  })

  run("an identical managed copy is not executed and raises no notice", { managed: true }, (found, paths) => {
    assert.equal(found.engine, paths.engine)
    assert.equal(found.version, "2.0.0")
    assert.equal(found.notice || "", "")
  })
  run("a stale managed copy never shadows the active engine", { managed: true, stale: true }, (found, paths) => {
    assert.equal(found.engine, paths.engine)
    assert.equal(found.version, "2.0.0")
    assert.match(found.notice, /router\/route_task\.py/)
  })
  run("a managed copy with a broken install fails closed", { managed: true, corrupt: true }, (found) => {
    assert.equal(found.engine, "")
    assert.match(found.problem, /config\.json/)
  })
  run("an approved development checkout keeps its own engine", { managed: false, stale: true, approved: true }, (found, paths) => {
    assert.equal(found.engine, paths.local)
  })
  run("an unapproved workspace engine is never executed", { managed: false, stale: true }, (found, paths) => {
    assert.equal(found.engine, paths.engine)
    assert.match(found.notice, /not an approved development engine/)
  })
  run("approval of a managed mirror does not run it", { managed: true, approved: true }, (found, paths) => {
    assert.equal(found.engine, paths.engine)
  })
  run("an unapproved workspace engine without an install fails closed", { managed: false, installed: false }, (found) => {
    assert.equal(found.engine, "")
    assert.match(found.problem, /config\.json/)
  })
  run("a managed copy without an installed product fails closed", { managed: true, installed: false }, (found) => {
    assert.equal(found.engine, "")
    assert.match(found.problem, /config\.json/)
  })
}

test("guard: the managed mirror and its marker cannot be written", () => {
  const base = mkdtempSync(join(tmpdir(), "eos-mirror-"))
  try {
    const root = workspace(join(base, "ws"), { managed: true })
    const run = (command) => guard.permissionDecision({ action: "shell", resources: [command] }, root).effect
    assert.equal(run("Set-Content -Path .agents/tools/argparse.py -Value x"), "deny")
    assert.equal(run("rm .agents/.eos-install.json"), "deny")
    assert.equal(run("Set-Content -Path .agents/router/route_task.py -Value x"), "deny")
    assert.equal(run("eos install --source .agents/evil --version 99.0.0"), "deny")
    assert.equal(run(`eos install --local ${join(base, "other", ".agents")} --force`), "deny")
    assert.equal(run("eos install --local .agents --force"), "allow")
    assert.equal(run("eos rollback"), "ask")
    assert.equal(run("eos install --local .agents --source evil --force"), "ask")
    // second audit round
    assert.equal(run("rm app.py .agents/.eos-install.json"), "deny")
    assert.equal(run("Copy-Item -Destination .agents/tools/x.py -Path ok.txt"), "deny")
    assert.equal(run("rm .agents/.eos-install.json::$DATA"), "deny")
    assert.equal(run("cd .agents"), "deny")
    assert.equal(run("python .agents/tools/decision.py status --id edr-x"), "ask")
    assert.equal(run("Get-Content .agents/tools/decision.py"), "allow")
    assert.equal(run(`eos install --local=${join(base, "other", ".agents")} --local .agents --force`), "deny")
    assert.equal(run('eos install --local .agents --sou"rce" evil --force'), "ask")
  } finally {
    rmSync(base, { recursive: true, force: true })
  }
})
