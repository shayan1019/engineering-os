#!/usr/bin/env python3
"""A shell write must meet the same objective ownership as Edit/Write, in every host adapter."""
from __future__ import annotations

import os
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_host_guard import HostGuard, TOOLS  # noqa: E402


class ShellOwnership(HostGuard):
    def own(self, session, project="demo", status="planned", updated=None):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import work_state as w; "
                "s = w.new_state('demo', 'task', sys.argv[3], sys.argv[3]); s['status'] = sys.argv[4]; "
                "w.save_state(sys.argv[2], 'demo', s, 'start'); "
                "import json; p = w.state_path(sys.argv[2], 'demo'); d = json.load(open(p)); "
                "d['updated_at'] = sys.argv[5] or d['updated_at']; d['state_sha256'] = w.state_hash(d); "
                "json.dump(d, open(p, 'w'))")
        subprocess.run([sys.executable, "-B", "-c", code, TOOLS, self.workspace, session, status, updated or ""],
                       env=self.env, check=True)

    def test_edit_and_shell_copy_get_the_same_answer_when_another_session_owns_the_task(self):
        self.own("sess-other")
        target = os.path.join(self.workspace, "app.py")
        edit = self.call("Edit", {"file_path": target})[0]
        self.assertIn(edit, ("ask", "deny"))
        for command in ("cp /tmp/x.py app.py", "cp b.py app.py", "echo hi > app.py", "mv b.py app.py",
                        "sed -i s/1/2/ app.py", "tee app.py", "Copy-Item x.py app.py -Force"):
            self.assertEqual(self.call("Bash", {"command": command})[0], edit, command)
        self.assertEqual(self.call("PowerShell", {"command": "Copy-Item x.py app.py -Force"})[0], edit)

    def test_opaque_commands_are_stopped_while_another_session_owns_the_task(self):
        self.own("sess-other")
        for command in ("python -c \"open('app.py','w').write('x')\"", "python gen.py", "git checkout -- app.py",
                        "curl -o app.py http://example.invalid/x", "robocopy a b /E",
                        "node -e \"require('fs').writeFileSync('app.py','x')\""):
            self.assertIn(self.call("Bash", {"command": command})[0], ("ask", "deny"), command)

    def test_codex_gets_deny_never_ask(self):
        self.own("sess-other")
        self.assertEqual(self.call("Bash", {"command": "cp b.py app.py"}, host="codex")[0], "deny")

    def test_read_only_and_routine_commands_never_prompt(self):
        self.own("sess-other")
        for command in ("cat app.py", "ls -la", "git status", "git diff", "git log --oneline", "grep -rn x .",
                        "python -c \"print(1)\"", "sed -n 1,5p app.py", "find . -name '*.py'", "head app.py"):
            self.assertEqual(self.call("Bash", {"command": command})[0], "", command)

    def test_the_owning_session_is_not_obstructed(self):
        self.own("sess-1")
        for command in ("cp b.py app.py", "echo hi > app.py", "python gen.py"):
            self.assertEqual(self.call("Bash", {"command": command})[0], "", command)

    def test_text_that_merely_mentions_the_patch_tool_is_not_a_patch(self):
        for command in ('echo "notes about apply_patch usage" > notes.txt',
                        "cat > check.py <<'EOF'\nprint('apply_patch')\nEOF",
                        "grep -rn apply_patch .", "git log --grep=apply_patch"):
            self.assertEqual(self.call("Bash", {"command": command})[0], "", command)

    def test_a_command_that_runs_the_patch_tool_is_still_read_as_a_patch(self):
        self.mirror()
        patch = "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: .agents/tools/x.py\n@@\n-a\n+b\n*** End Patch\nEOF"
        self.assertEqual(self.call("Bash", {"command": patch})[0], "deny")
        self.assertEqual(self.call("Bash", {"command": "cd sub && " + patch})[0], "deny")

    # ---- findings from the independent security audit -------------------------------------------
    def test_inline_python_is_held_unless_it_is_a_bare_literal_print(self):
        self.own("sess-other")
        for command in ("python -c \"import os; os.__dict__['sys'+'tem']('echo x>app.py')\"",
                        "python -c \"print('x', file=open('app.py', mode=chr(119)))\"",
                        "python -c \"from pathlib import Path; print('x', file=Path('app.py').open('w'))\"",
                        "python -c \"import fileinput\"",
                        "PYTHONPATH=C:/tmp/x python -c \"import evil\"",
                        "cd C:/tmp/x && python -c \"import evil\"",
                        "python -c \"import zipfile; zipfile.ZipFile('a.zip').extractall('.')\""):
            self.assertIn(self.call("Bash", {"command": command})[0], ("ask", "deny"), command)
        for command in ("python -c \"print(1)\"", "python -c \"print('ok', 2+3)\""):
            self.assertEqual(self.call("Bash", {"command": command})[0], "", command)

    def test_an_opaque_command_is_held_by_the_workspace_it_names_not_only_by_its_cwd(self):
        self.own("sess-other")
        ws = self.workspace.replace("\\", "/")
        for command in (f"cat > {ws}/app.py <<'EOF'\nx\nEOF", f"curl -o {ws}/app.py http://example.invalid/x",
                        f"robocopy src {ws} /E", f"git -C {ws} checkout -- .", f"tar -C {ws} -xf a.tar"):
            self.assertIn(self.call("Bash", {"command": command}, cwd=self.outside)[0], ("ask", "deny"), command)

    def test_git_bash_drive_spellings_name_the_same_file(self):
        if os.name != "nt":
            self.skipTest("drive spellings are a Windows matter")
        self.own("sess-other")
        drive, rest = os.path.splitdrive(os.path.join(self.workspace, "app.py"))
        msys = "/" + drive[0].lower() + rest.replace("\\", "/")
        for command in (f"echo x > {msys}", f"cp b.py {msys}"):
            self.assertIn(self.call("Bash", {"command": command}, cwd=self.outside)[0], ("ask", "deny"), command)

    def test_sed_in_place_checks_every_file_not_only_the_last(self):
        self.own("sess-other")
        scratch = os.path.join(self.outside, "scratch.txt").replace("\\", "/")
        self.assertIn(self.call("Bash", {"command": f"sed -i s/a/b/ app.py {scratch}"})[0], ("ask", "deny"))

    def test_an_unreadable_task_record_counts_as_held(self):
        self.own("sess-other")
        state = os.path.join(self.workspace, ".agents", "evidence", "work", "demo", "state.json")
        with open(state, "w") as handle:
            handle.write("{ not json")
        self.assertIn(self.call("Bash", {"command": "cp b.py app.py"})[0], ("ask", "deny"))

    def test_a_patch_run_through_a_wrapper_is_still_read_as_a_patch(self):
        self.mirror()
        body = "apply_patch <<'EOF'\n*** Begin Patch\n*** Update File: .agents/tools/x.py\n@@\n-a\n+b\n*** End Patch\nEOF"
        for command in ("bash -lc \"" + body.replace('"', "'") + "\"", "env X=1 " + body, "xargs " + body):
            self.assertEqual(self.call("Bash", {"command": command})[0], "deny", command)

    def test_text_that_looks_like_a_broken_patch_asks_instead_of_denying(self):
        command = "cat > notes.md <<'EOF'\napply_patch is the tool\n*** not a header\nEOF"
        self.assertIn(self.call("Bash", {"command": command})[0], ("", "ask"))

    def test_taking_over_another_sessions_task_is_not_a_command_an_agent_runs(self):
        self.own("sess-other")
        command = "python .agents/tools/work_state.py start --project demo --task t --session sess-1 --takeover --reason x"
        self.assertIn(self.call("Bash", {"command": command})[0], ("ask", "deny"))

    def test_a_sibling_directory_name_is_not_the_owned_workspace(self):
        self.own("sess-other")
        sibling = self.workspace.replace("\\", "/") + "2"
        command = f"cat > {sibling}/x.txt <<'EOF'\nx\nEOF"
        self.assertEqual(self.call("Bash", {"command": command}, cwd=self.outside)[0], "")

    def test_a_prompt_does_not_reveal_the_owners_full_session_id(self):
        self.own("sess-other-0123456789abcdef")
        _, reason = self.call("Bash", {"command": "cp b.py app.py"})[:2]
        self.assertNotIn("sess-other-0123456789abcdef", str(reason))

    def test_no_work_task_means_no_objection(self):
        for command in ("cp b.py app.py", "echo hi > app.py", "python gen.py", "npm install"):
            self.assertEqual(self.call("Bash", {"command": command})[0], "", command)

    def test_a_closed_task_does_not_block(self):
        self.own("sess-other", status="closed")
        self.assertEqual(self.call("Bash", {"command": "cp b.py app.py"})[0], "")

    def test_a_stale_owner_does_not_block_recovery(self):
        self.own("sess-other", updated="2020-01-01T00:00:00Z")
        self.assertEqual(self.call("Bash", {"command": "cp b.py app.py"})[0], "")

    def test_a_write_outside_every_registered_workspace_is_left_to_the_host(self):
        self.own("sess-other")
        outside = os.path.join(self.outside, "x.txt").replace("\\", "/")
        self.assertEqual(self.call("Bash", {"command": f'echo x > "{outside}"'}, cwd=self.outside)[0], "")

    def test_a_write_by_absolute_path_cannot_dodge_the_owner(self):
        self.own("sess-other")
        target = os.path.join(self.workspace, "app.py").replace("\\", "/")
        self.assertIn(self.call("Bash", {"command": f'echo x > "{target}"'}, cwd=self.outside)[0], ("ask", "deny"))


if __name__ == "__main__":
    unittest.main()
