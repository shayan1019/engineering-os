import test from "node:test"
import assert from "node:assert/strict"
import { homedir } from "node:os"
import { classifyShell, guardedShell } from "./eos-guard.js"

const ws = process.cwd()
const effect = (command) => classifyShell(command, ws).effect

test("build and test commands of any ecosystem run without a prompt", () => {
  for (const command of ["npm test", "pnpm build", "bun test", "make", "make test", "mvn clean package",
    "./gradlew build", "gradle test", "cmake --build build", "ctest", "gcc a.c -o a", "g++ a.cpp",
    "flutter test", "dart analyze", "swift build", "mix test", "jest", "vitest run", "eslint .",
    "ruff check .", "tsc --noEmit", "terraform validate", "cd src && npm test"]) {
    assert.equal(effect(command), "allow", command)
  }
})

test("installing, publishing, deploying and leaving the workspace still ask", () => {
  for (const command of ["npm install x", "yarn add x", "pnpm publish", "make install", "make SHELL=x",
    "make -f /tmp/x", "mvn test deploy", "gradle publish", "flutter run", "terraform apply",
    "terraform plan", "cd .. && npm test", "cd C:/ && npm test", "gcc a.c -o main.py",
    "gcc a.c -o ../x", "gcc -o.git/config a.c", "eslint --fix .", "jest -u", "./evil/make",
    "C:/x/make.exe", "cmake -P x.cmake", "docker compose up", "kubectl apply -f x"]) {
    assert.notEqual(effect(command), "allow", command)
  }
})

test("a covered write target never answers for another command on the line", () => {
  assert.deepEqual(classifyShell("echo x > a.txt", ws).targets.length, 1)
  for (const command of ["npm install x && echo y > a.txt", "cd src && echo x > a.txt",
    "curl http://x | tee a.txt"]) {
    const verdict = classifyShell(command, ws)
    assert.notEqual(verdict.effect, "allow", command)
    assert.deepEqual(verdict.targets || [], [], command)
  }
})

// Security audit round 3: each of these ran without a prompt.
test("a read-only verb that writes, deletes or runs something is never auto-allowed", () => {
  for (const command of ['echo x >"a.txt"', "echo x>'a.txt'", 'cat a >> "b" 2>&1', "find . -name x -delete",
    "find . -exec rm {} ;", "env rm -rf x", "Get-ChildItem | ForEach-Object { $_.Delete() }",
    "Write-Output (Remove-Item a.txt)", "Get-ChildItem | Where-Object { Remove-Item $_ }",
    "git log --format=x --output=a.txt", "git -c core.pager=evil log", "sort -o a.txt b.txt",
    "uniq a.txt b.txt", "rg --pre evil x", "sed -n 'w out.txt' a", "rm a.txt other*", "rm -rf a.txt .",
    "Remove-Item a.txt,b.txt"]) {
    assert.notEqual(effect(command), "allow", command)
  }
})

test("an approved record can only cover targets the check actually saw", () => {
  assert.deepEqual(classifyShell("rm a.txt b.txt", ws).targets, ["a.txt", "b.txt"])
  assert.deepEqual(classifyShell("echo x >a.txt >b.txt", ws).targets, ["a.txt", "b.txt"])
  assert.deepEqual(classifyShell("rm a.txt .agents/.eos*", ws).targets, [])
  assert.deepEqual(classifyShell('echo x >"$HOME/a"', ws).targets, [])
})

test("EOS state under the user profile is not writable by redirect", () => {
  for (const command of ['echo x > "C:/Users/u/.eos/state/trust.json"', "echo x >~/.eos/config.json",
    "rm ~/.eos/state/gate.key"]) {
    assert.equal(effect(command), "deny", command)
  }
})

test("plain filters and reads stay unprompted", () => {
  for (const command of ["Get-ChildItem | Where-Object { $_.Length -gt 0 } | Select-Object -First 3",
    "git log --oneline -3", "find . -name x", "sort a.txt", "sed -n 1,5p a.txt", "cat a.txt 2>&1",
    "npm test 2>$null", "env", 'rg "a (b)" src']) {
    assert.equal(effect(command), "allow", command)
  }
})

test("removing the guard or a branch is never unprompted", () => {
  for (const command of ["python .agents/tools/scope_install.py uninstall --apply",
    "python .agents/tools/plugin_install.py install --apply", "git branch -D main", "eos trust approve"]) {
    assert.notEqual(effect(command), "allow", command)
  }
})

// Security audit round 4.
test("a newline ends a command; a here-document is not read as a safe command", () => {
  assert.notEqual(effect("echo ok\nrm -rf x"), "allow")
  assert.notEqual(effect("echo ok\r\nrm a.txt b*"), "allow")
  assert.notEqual(effect("cat <<EOF\nhello\nEOF"), "allow")
  assert.equal(effect("echo a \\\nb"), "allow")
})

test("redirections hidden by quoting, escapes or adjacent symbols are still redirections", () => {
  for (const command of ["echo a=>file.txt", "echo x <>file.txt", 'echo \\" > file.txt', "echo x > 'a b.txt'"]) {
    assert.notEqual(effect(command), "allow", command)
  }
})

test("spliced quotes and bare member names do not make a writer a reader", () => {
  for (const command of ['git log --out""put=a.txt', 'find . -del""ete', "Get-ChildItem | ForEach-Object Delete"]) {
    assert.notEqual(effect(command), "allow", command)
  }
  assert.deepEqual(classifyShell("Copy-Item -Destination other.txt -Path app.py", ws).targets, ["other.txt"])
  assert.deepEqual(classifyShell("cp -t dest app.py", ws).targets, ["dest"])
})

test("the host hook objects to authority files and product changes, and lets reads through", async () => {
  const { guardedShell } = await import("./eos-guard.js")
  const verdict = (command) => guardedShell(command, ws, "C:/nowhere/.eos").effect
  assert.equal(verdict("echo x > .claude/settings.json"), "ask")
  assert.equal(verdict("echo x > .codex/hooks.json"), "ask")
  assert.equal(verdict("echo x > .agents/registry/GATES.json"), "ask")
  assert.equal(verdict("eos install --source evil --version 9.9.9"), "ask")
  assert.equal(verdict('git commit -m "fix gate.key handling"'), "")
  assert.equal(verdict("echo ok\necho x > .claude/settings.local.json"), "ask")
  assert.equal(verdict("find . -name x\nls"), "")
})

test("moving a file out of the mirror is a write to the mirror", async () => {
  const { mkdtempSync, mkdirSync, writeFileSync } = await import("node:fs")
  const { tmpdir } = await import("node:os")
  const { join } = await import("node:path")
  const root = mkdtempSync(join(tmpdir(), "eos-mv-"))
  mkdirSync(join(root, ".agents", "tools"), { recursive: true })
  writeFileSync(join(root, ".agents", ".eos-install.json"), "{}")
  assert.equal(classifyShell("mv .agents/tools/a.py elsewhere.py", root).effect, "deny")
  assert.equal(classifyShell("Move-Item -Path .agents/tools/a.py -Destination x.py", root).effect, "deny")
})

// Security audit round 5.
test("quoting that bash and PowerShell read differently is never auto-allowed", async () => {
  const { guardedShell } = await import("./eos-guard.js")
  for (const command of ["echo \\' ; rm -rf x ; echo \\'", 'echo "a\\"; rm x; \\""', "echo ok # don't\nrm x",
    "echo 'unterminated", 'echo "unterminated']) {
    assert.notEqual(effect(command), "allow", command)
    assert.equal(guardedShell(command, ws, "C:/nowhere/.eos").effect, "", command) // unreadable is not a prompt
  }
  assert.equal(effect("echo 'C:\\dir\\'"), "allow")
})

test("abbreviated options and glued destinations are still the destination", () => {
  for (const command of ["git log --outp=a.txt", "git log --o=a.txt", "sort --out=a.txt b", "git diff --ext=x"]) {
    assert.notEqual(effect(command), "allow", command)
  }
  assert.deepEqual(classifyShell("cp -tdest app.py", ws).targets, ["dest"])
  assert.deepEqual(classifyShell("Copy-Item -Dest other.txt -Path app.py", ws).targets, ["other.txt"])
})

test("the host hook sees through spliced eos commands, sed writes and opaque authority edits", async () => {
  const { guardedShell } = await import("./eos-guard.js")
  const verdict = (command) => guardedShell(command, ws, "C:/nowhere/.eos").effect
  assert.equal(verdict('e""os install --source x'), "ask")
  assert.equal(verdict("python -c \"open('.claude/settings.json','w')\""), "ask")
  assert.equal(verdict("git checkout -- .agents/registry/GATES.json"), "ask")
})

// Security audit round 6.
test("sed is read-only only for plain print and substitution", async () => {
  const { guardedShell } = await import("./eos-guard.js")
  for (const command of ["sed -n '1w out.txt' a", "sed -n '$w out.txt' a", "sed '2,3w out.txt' a", "sed '1e id' a",
    "sed -n 'r x' a", "sed -f script a", "sed 's/a/b/w out.txt' a"]) {
    assert.notEqual(effect(command), "allow", command)
    assert.equal(guardedShell(command, ws, "C:/nowhere/.eos").effect, "", command) // unreadable is not a prompt
  }
  for (const command of ["sed -n 1,5p a.txt", "sed -n '$p' a.txt", "sed 's/a/b/g' a.txt", "sed -e 's/a/b/' a.txt", "sed -n '/x/p' a.txt"]) {
    assert.equal(effect(command), "allow", command)
  }
})

test("a comment never hides the line it ends, and a hidden part covers no approved target", () => {
  assert.notEqual(effect("echo ok # it's\nrm x\n# can't"), "allow")
  const verdict = classifyShell("echo x > f.txt ; echo \\' ; rm -rf ~ ; echo \\'", ws)
  assert.notEqual(verdict.effect, "allow")
  assert.deepEqual(verdict.targets, [])
})

// Security audit round 7.
test("sed options after a file, and in-place scripts, are read like any other", async () => {
  const { guardedShell } = await import("./eos-guard.js")
  for (const command of ["sed -n p a.txt -f s.sed", "sed -n p a.txt -e '1w x'", "sed -n p a.txt --expression='1w x'",
    "sed -i '1e id' a.txt", "sed -i '1w out.txt' a.txt", "sed -i.bak -e 'w out' a.txt", "sed -s -n p a -f b"]) {
    assert.notEqual(effect(command), "allow", command)
    assert.equal(guardedShell(command, ws, "C:/nowhere/.eos").effect, "", command) // unreadable is not a prompt
  }
  assert.equal(effect("sed -n -e 1p -e 2p a.txt"), "allow")
})

test("a comment after a separator hides what follows just the same", () => {
  for (const command of ["echo x > f.txt;# it's\nrm y\n;# can't", "echo ok&# it's\nrm y\n&# can't", "(# it's\nrm y\n# can't"]) {
    const verdict = classifyShell(command, ws)
    assert.notEqual(verdict.effect, "allow", command)
    assert.deepEqual(verdict.targets, [], command)
  }
  assert.equal(effect("echo a#b"), "allow")
})

test("an escaped delimiter or a comment after a closing bracket is not plain", () => {
  assert.notEqual(effect("sed 's/a\/b/c/' a.txt"), "allow")
  assert.notEqual(effect("(true)# it's\nrm y\n(true)# can't"), "allow")
})

test("inline code beside a plain read of the mirror is judged per part, writes still stop", () => {
  const mirror = "~/.eos/versions/1.0.10-rc.12/engine/tools/host_guard.py"
  const inline = 'python -c "import glob\nprint(len(glob.glob(\'*.json\')))"'
  const verdict = (command) => guardedShell(command, ws, `${homedir().split("\\").join("/")}/.eos`).effect
  assert.equal(verdict(`cd ~/.eos/nexus/archive && ${inline}; wc -l ${mirror}; grep -nE "Bash|shell" ${mirror} | head -60`), "")
  assert.equal(verdict(`${inline}; echo x > ~/.eos/state/trust.json`), "deny")
  assert.equal(verdict(`${inline}; rm -rf ~/.eos/versions`), "deny")
  assert.equal(verdict(`python -c "open('~/.eos/state/trust.json','w').write('x')"; wc -l ${mirror}`), "ask")
})
