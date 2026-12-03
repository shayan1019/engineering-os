// Runs the OpenCode guard's shell parser for host_guard.py, so there is one
// classifier. Input on stdin: {command, workspace, home, shell?: "bash"|"powershell", mode?: "classify"}.
// Output: {effect, reason}; in classify mode also {targets}: the files the command writes, when they can be named.
import { guardedShell, classifyShell, readOnlyPython } from "../host-plugins/opencode/eos-guard.js"

let raw = ""
process.stdin.setEncoding("utf8")
for await (const chunk of process.stdin) raw += chunk
const input = JSON.parse(raw)
if (input.mode === "classify") {
  let verdict = classifyShell(input.command, input.workspace)
  // Inline Python that provably only reads is a read, as it is for guardedShell.
  if (verdict.effect !== "allow" && !(verdict.targets || []).length
      && readOnlyPython(input.command, input.home || process.env.EOS_HOME || "")) {
    verdict = { effect: "allow", reason: "inline python that only reads", targets: [] }
  }
  process.stdout.write(JSON.stringify({ effect: verdict.effect, reason: verdict.reason, targets: verdict.targets || [] }))
} else {
  process.stdout.write(JSON.stringify(guardedShell(input.command, input.workspace, input.home, input.shell || "")))
}
