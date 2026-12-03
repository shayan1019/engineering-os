// Runs the OpenCode guard's shell parser for host_guard.py, so there is one
// classifier. Input on stdin: {command, workspace, home, shell?: "bash"|"powershell"}. Output: {effect, reason}.
import { guardedShell } from "../host-plugins/opencode/eos-guard.js"

let raw = ""
process.stdin.setEncoding("utf8")
for await (const chunk of process.stdin) raw += chunk
const input = JSON.parse(raw)
process.stdout.write(JSON.stringify(guardedShell(input.command, input.workspace, input.home, input.shell || "")))
