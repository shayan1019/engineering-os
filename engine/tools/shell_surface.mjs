// Runs the OpenCode guard's shell parser for host_guard.py, so there is one
// classifier. Input on stdin: {command, workspace, home, shell?: "bash"|"powershell", mode?: "classify"}.
// Output: {effect, reason}; in classify mode also {targets}: the files the command writes, when they can be named.
import { guardedShell, classifyShell } from "../host-plugins/opencode/eos-guard.js"

let raw = ""
process.stdin.setEncoding("utf8")
for await (const chunk of process.stdin) raw += chunk
const input = JSON.parse(raw)
if (input.mode === "classify") {
  // No inline-code exception here: a regex scan cannot prove `python -c` only reads, and ownership
  // is the one place where being wrong lets a refused write through. host_guard.py allows only a
  // bare literal print.
  const verdict = classifyShell(input.command, input.workspace)
  process.stdout.write(JSON.stringify({ effect: verdict.effect, reason: verdict.reason, targets: verdict.targets || [] }))
} else {
  process.stdout.write(JSON.stringify(guardedShell(input.command, input.workspace, input.home, input.shell || "")))
}
