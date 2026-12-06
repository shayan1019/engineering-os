#!/usr/bin/env python3
"""The Claude Code / Codex write guard, run exactly as the host runs it."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = os.path.dirname(os.path.abspath(__file__))


class HostGuard(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.mkdtemp(prefix="eos-hostguard-")
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.home = os.path.join(self.temp, "home")
        self.workspace = os.path.join(self.temp, "ws")
        self.outside = os.path.join(self.temp, "outside")
        for folder in (self.home, os.path.join(self.workspace, ".agents", "registry"), self.outside):
            os.makedirs(folder)
        with open(os.path.join(self.home, "workspaces.json"), "w") as handle:
            json.dump({"workspaces": [{"path": self.workspace}]}, handle)
        with open(os.path.join(self.workspace, "app.py"), "w") as handle:
            handle.write("x = 1\n")
        self.env = {k: v for k, v in os.environ.items() if k not in ("EOS_WORKSPACE", "EOS_NEXUS_WORKSPACE")}
        self.env.update(EOS_HOME=self.home, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")

    def call(self, tool, tool_input, host="claude", cwd=None, session="sess-1"):
        payload = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
                   "cwd": cwd or self.workspace, "session_id": session}
        result = subprocess.run([sys.executable, "-B", os.path.join(TOOLS, "host_guard.py"), host],
                                input=json.dumps(payload), env=self.env, capture_output=True, text=True,
                                timeout=200)
        if result.returncode != 0:
            return "blocked-by-exit", result.stderr
        if not result.stdout.strip():
            return "", ""
        out = json.loads(result.stdout)["hookSpecificOutput"]
        return out["permissionDecision"], out["permissionDecisionReason"]

    def mirror(self):
        with open(os.path.join(self.workspace, ".agents", ".eos-install.json"), "w") as handle:
            handle.write("{}")

    def remember(self, session="sess-1", task="fix the value in app.py"):
        code = "import sys; sys.path.insert(0, sys.argv[1]); import host_guard as g; g.remember_task(sys.argv[2], sys.argv[3])"
        subprocess.run([sys.executable, "-B", "-c", code, TOOLS, session, task], env=self.env, check=True)

    def test_eos_state_is_refused_from_anywhere(self):
        target = os.path.join(self.home, "state", "trust.json")
        for cwd in (self.workspace, self.outside):
            self.assertEqual(self.call("Write", {"file_path": target}, cwd=cwd)[0], "deny")

    def test_a_shell_cannot_read_the_signing_key_or_mint_the_users_authority(self):
        for command in ("cat ~/.eos/state/gate.key",
                        "python -c \"import work_state as w; w.record_prompt_authority('.', 'p', 'fix', 's')\"",
                        "echo {} | python .agents/tools/eos_host_hooks.py prompt claude"):
            self.assertEqual(self.call("Bash", {"command": command})[0], "deny", command)

    def test_a_plain_read_may_name_the_tools_but_never_touch_the_key(self):
        for command in ("grep -rn gate_key engine/tools",
                        "grep -c note_objective .agents/tools/work_state.py | head -3",
                        "cat .agents/evidence/work/p/authority.json",
                        "ls ~/.eos/versions/1.0/*/",
                        "grep -E \"grant_authority|gate_key\" engine/tools/work_state.py",
                        "Select-String -Pattern grant_approval -Path engine/tools/*.py | head -3"):
            self.assertEqual(self.call("Bash", {"command": command})[0], "", command)
        for command in ("grep -rn x ~/.eos/state/gate.key",
                        "cat ~/.eos/state/gate.key | head -1",
                        "grep -rn gate_key engine > ~/x.txt",
                        "grep -rn gate_key engine; python -c \"import quality_gate as q; print(q.gate_key())\"",
                        "git log | python -c \"import work_state as w; w.note_objective('.','p','t','s')\"",
                        "Get-Content (python -c \"import work_state\") note_objective",
                        "grep grant_authority x.py | sort -o a.json",
                        "git grep -Ocmd grant_approval",
                        "git log --outp=x.txt note_objective",
                        "cat ~/.eos/gate.k* authority.json",
                        "ls (iex 'x') authority.json",
                        "rg --pre python grant_approval .",
                        "grep gate_key \\' | python3 x.py '",
                        "cat ~/.eos/state/gate.k*",
                        "cat ~/.eos/state/gat[e].key",
                        "grep -ra . ~/.eos/state",
                        "ls -R ~/.eos/state",
                        "cat ~/.eos/s*/g*",
                        "cat ~/.eos/*/g*",
                        "grep -rn x skill-acquire/keys/a"):
            self.assertEqual(self.call("Bash", {"command": command})[0], "deny", command)

    def test_the_managed_mirror_is_refused(self):
        self.mirror()
        for name in (".agents/tools/argparse.py", ".agents/router/route_task.py", ".agents/.eos-install.json",
                     ".agents/.eos-install.json::$DATA", ".agents/tools./x.py"):
            self.assertEqual(self.call("Edit", {"file_path": os.path.join(self.workspace, name)})[0], "deny", name)

    def test_gate_registry_and_hook_settings_ask(self):
        gates = os.path.join(self.workspace, ".agents", "registry", "GATES.json")
        self.assertEqual(self.call("Write", {"file_path": gates})[0], "ask")

    def test_the_guard_never_answers_allow(self):
        self.remember()
        decision, reason = self.call("Edit", {"file_path": os.path.join(self.workspace, "app.py")})
        self.assertEqual(decision, "", reason)

    def test_a_covered_write_has_a_decision_record(self):
        self.remember()
        self.call("Edit", {"file_path": os.path.join(self.workspace, "app.py")})
        records = [name for _, _, names in os.walk(os.path.join(self.workspace, ".agents", "evidence", "decisions"))
                   for name in names if name.startswith("edr-")]
        self.assertTrue(records)

    def test_a_write_without_a_recorded_request_asks(self):
        decision, reason = self.call("Write", {"file_path": os.path.join(self.workspace, "new.py")})
        self.assertEqual(decision, "ask", reason)

    def test_codex_never_receives_ask(self):
        decision, reason = self.call("apply_patch", {"command": "*** Begin Patch\n*** Add File: new.py\n+x\n*** End Patch"},
                                     host="codex")
        self.assertEqual(decision, "deny", reason)
        self.assertIn("Codex cannot ask", reason)

    def test_every_file_of_a_codex_patch_is_judged(self):
        self.mirror()
        patch = ("*** Begin Patch\n*** Update File: app.py\n@@\n*** Update File: .agents/tools/x.py\n@@\n"
                 "*** End Patch")
        self.assertEqual(self.call("apply_patch", {"command": patch}, host="codex")[0], "deny")

    def test_an_indented_or_unknown_patch_header_is_not_skipped(self):
        self.mirror()
        indented = "*** Begin Patch\n   *** Update File: .agents/tools/x.py\n@@\n*** End Patch"
        self.assertEqual(self.call("apply_patch", {"command": indented}, host="codex")[0], "deny")
        unknown = "*** Begin Patch\n*** Replace File: app.py\n*** End Patch"
        self.assertEqual(self.call("apply_patch", {"command": unknown}, host="codex")[0], "deny")

    def test_a_file_outside_the_session_folder_is_still_gated(self):
        # The session started elsewhere; the file it writes belongs to a registered workspace.
        decision, reason = self.call("Write", {"file_path": os.path.join(self.workspace, "new.py")},
                                     cwd=self.outside)
        self.assertEqual(decision, "ask", reason)

    def test_project_level_hook_files_ask(self):
        for name in (".claude/settings.json", ".claude/settings.local.json", ".codex/hooks.json"):
            self.assertEqual(self.call("Write", {"file_path": os.path.join(self.workspace, name)})[0], "ask", name)

    def test_a_node_planted_in_the_repository_is_never_run(self):
        planted = os.path.join(self.workspace, "node.exe")
        with open(planted, "w") as handle:
            handle.write("not a program")
        sys.path.insert(0, TOOLS)
        import _eos_paths as ep
        previous = os.getcwd()
        os.chdir(self.workspace)
        try:
            found = ep.program("node", (self.workspace,))
        finally:
            os.chdir(previous)
        self.assertNotEqual(os.path.normcase(os.path.dirname(found)), os.path.normcase(self.workspace))

    def test_an_empty_shell_command_and_every_codex_shell_name_are_judged(self):
        self.assertEqual(self.call("Bash", {"command": ""})[0], "deny")
        self.assertEqual(self.call("exec_command", {"cmd": ""}, host="codex")[0], "deny")
        self.assertEqual(self.call("local_shell", {"command": ""}, host="codex")[0], "deny")

    def test_a_patch_given_to_the_shell_is_read_like_the_patch_tool(self):
        self.mirror()
        command = "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: .agents/tools/x.py\n@@\n*** End Patch\nEOF"
        self.assertEqual(self.call("Bash", {"command": command}, host="codex")[0], "deny")

    def test_an_unreadable_patch_is_refused(self):
        self.assertEqual(self.call("apply_patch", {"command": "garbage"}, host="codex")[0], "deny")

    def test_a_folder_outside_registered_workspaces_is_left_to_the_host(self):
        self.assertEqual(self.call("Write", {"file_path": os.path.join(self.outside, "a.py")}, cwd=self.outside)[0], "")

    def test_reading_tools_are_not_judged(self):
        self.assertEqual(self.call("Read", {"file_path": os.path.join(self.home, "config.json")})[0], "")

    def test_broken_input_holds_the_call(self):
        result = subprocess.run([sys.executable, "-B", os.path.join(TOOLS, "host_guard.py"), "claude"],
                                input="{not json", env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)

    @unittest.skipUnless(shutil.which("node"), "node is required to inspect shell commands")
    def test_shell_writes_to_state_and_mirror_are_refused_and_others_left_alone(self):
        self.mirror()
        state = os.path.join(self.home, "state", "trust.json").replace("\\", "/")
        for command in (f'echo x > "{state}"', "rm .agents/.eos-install.json", "echo x >.agents/tools/a.py",
                        "rm -rf .agents", "cp a.py .agents/router/b.py"):
            self.assertEqual(self.call("Bash", {"command": command})[0], "deny", command)
        for command in ("python -c \"print(1)\"", "git commit -m x", "npm install", "echo x > notes.txt",
                        "cat .agents/tools/decision.py", "ls"):
            self.assertEqual(self.call("Bash", {"command": command})[0], "", command)
        for command in ("find .agents/tools -name '*.py'", "diff .agents/tools/a.py b.py", "sed -n 1,5p .agents/tools/a.py"):
            self.assertEqual(self.call("Bash", {"command": command})[0], "", command)
        self.assertEqual(self.call("Bash", {"command": "echo ok\nrm .agents/.eos-install.json"})[0], "deny")
        self.assertEqual(self.call("Bash", {"command": "echo x > .claude/settings.json"})[0], "ask")
        self.assertEqual(self.call("Bash", {"command": "eos rollback"})[0], "ask")
        self.assertEqual(self.call("Bash", {"command": "eos trust approve --dev-engine"})[0], "ask")
        self.assertEqual(self.call("Bash", {"command": "eos rollback"}, host="codex")[0], "deny")

    def test_a_named_shell_is_read_by_its_own_quoting_rules(self):
        quote, backslash = '"', "\\"
        escaped = "grep -rn " + quote + "a" + backslash + quote + "b" + quote + " . | head"
        commented = "rg needle # trailing note"
        # The Bash tool is bash: an escaped quote and a comment are well defined, so a read-only search
        # must not ask. The same text without a named shell keeps the conservative answer.
        self.assertEqual(self.call("Bash", {"command": escaped})[0], "", escaped)
        self.assertEqual(self.call("Bash", {"command": commented})[0], "", commented)
        powershell = "Get-ChildItem | Select-String " + quote + "a`" + quote + "b" + quote
        self.assertEqual(self.call("PowerShell", {"command": powershell})[0], "", powershell)
        self.assertEqual(self.call("local_shell", {"command": escaped}, host="codex")[0], "", "unreadable is no prompt in any host")
        # Nothing about this loosens the real boundaries.
        state = os.path.join(self.home, "state", "trust.json").replace("\\", "/")
        hidden = "grep -rn " + quote + "x" + backslash + quote + "y" + quote + " . && echo x > " + quote + state + quote
        self.assertEqual(self.call("Bash", {"command": hidden})[0], "deny", hidden)
        self.assertEqual(self.call("Bash", {"command": "echo " + quote + "unterminated"})[0], "", "opaque is not a prompt in Claude")
        self.assertEqual(self.call("local_shell", {"command": "echo " + quote + "unterminated"}, host="codex")[0], "")

    def test_inline_python_that_only_reads_state_is_not_stopped(self):
        registry = ".agents/registry/PROJECT_PROFILES.json"
        reading = "python -I - <<'EOF'\nimport json\nprint(len(json.load(open('" + registry + "'))))\nEOF"
        inline = "python -c \"import json;print(json.load(open('" + registry + "')))\""
        for command in (reading, inline):
            self.assertEqual(self.call("Bash", {"command": command})[0], "", command)
        writing = (
            "python -c \"open('" + registry + "','a').write('x')\"",
            "python -c \"import os;getattr(os,'rem'+'ove')('" + registry + "')\"",
            "python -c \"import os;os.replace('a','" + registry + "')\"",
            "python -c \"from pathlib import Path;Path('" + registry + "').write_text('x')\"",
            "python -c \"print(open('" + registry + "').read())\" && rm " + registry,
        )
        for command in writing:
            self.assertIn(self.call("Bash", {"command": command})[0], ("ask", "deny"), command)

    def test_an_unreadable_command_does_not_stop_a_host_unless_it_can_act_on_guarded_state(self):
        quote = '"'
        opaque = "echo " + quote + "unterminated"
        self.assertEqual(self.call("Bash", {"command": opaque})[0], "", opaque)
        self.assertEqual(self.call("local_shell", {"command": opaque}, host="codex")[0], "")
        state = os.path.join(self.home, "state", "x", "objective.json").replace("\\", "/")
        for command in (
            "python -c " + quote + "import os;os.replace('a','.agents/registry/GATES.json')" + quote + " ; echo " + quote + "b",
            "sed -n '1e id' app.py", "sed -n 'w out.txt' app.py", "sed -i '$d' " + state,
        ):
            self.assertIn(self.call("Bash", {"command": command})[0], ("ask", "deny"), command)
        # A host that names no shell cannot tell which of bash and PowerShell reads the quotes: the redirect may run.
        trick = "echo " + quote + "a" + chr(92) + quote + " > ~/.eos/state/x/objective.json; echo " + chr(92) + quote + "b" + quote
        self.assertIn(self.call("local_shell", {"command": trick}, host="codex")[0], ("ask", "deny"), trick)


class MissingWorkspace(unittest.TestCase):
    def test_a_workspace_that_no_longer_exists_does_not_crash_or_lock_the_guard(self):
        import host_guard
        self.assertEqual(host_guard.foreign_owner("C:/definitely/not/here/workspace", "s1"), {})


if __name__ == "__main__":
    unittest.main()
