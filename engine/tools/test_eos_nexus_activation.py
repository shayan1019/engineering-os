"""Exercise the runtime entry points and the host-event privacy boundary."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import claude_agents
import eos_activate
import eos_discipline
import eos_host_hooks
import nexus_event
import skill_index


class ActivationTests(unittest.TestCase):
    def test_skill_doctor_checks_the_real_directory_name(self):
        with tempfile.TemporaryDirectory() as root:
            library = Path(root) / "skills"
            skill = library / "different-directory"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text("---\nname: declared-skill\ndescription: Doctor test.\n---\n", encoding="utf-8")
            with patch.object(skill_index, "SOURCES", [("engine", str(library), "engine")]), \
                    patch.object(skill_index, "INDEX_PATH", str(Path(root) / "index.json")):
                _, findings = skill_index.diagnose()
            self.assertEqual([(row["severity"], row["kind"]) for row in findings], [("ERROR", "NAME_DIR_MISMATCH")])

    def test_policy_is_identical_across_host_contexts(self):
        selected = {"skills": {"primary": ["fable-5-1"]}, "agents": {"specialists": ["verifier"]}}
        with patch.object(eos_activate, "route", return_value=selected):
            contexts = [eos_activate.build("verify scope", "", host, 2)
                        for host in ("opencode", "claude", "codex", "gemini", "unknown")]
        self.assertTrue(contexts[0]["route_available"])
        expected = contexts[0]["discipline"]
        self.assertEqual(expected["status"], "AVAILABLE")
        for context in contexts:
            self.assertEqual(context["discipline"], expected)
            self.assertEqual(context["specialists"], ["verifier"])
            self.assertEqual(context["skills"][0]["name"], "fable-5-1")
            self.assertIn(eos_discipline.render(expected), eos_activate.render(context))

    def test_an_empty_route_does_not_backfill_unrelated_skills(self):
        with patch.object(eos_activate, "route", return_value={"skills": {"primary": []}}), \
                patch.object(eos_activate, "skills_for") as fallback:
            context = eos_activate.build("read the file", "", "opencode", 2)
        fallback.assert_not_called()
        self.assertEqual(context["skills"], [])

    def test_router_emits_revision_without_copying_policy_into_json(self):
        router = Path(eos_activate.ep.ENGINE_ROOT) / "router" / "route_task.py"
        with tempfile.TemporaryDirectory() as workspace:
            output = subprocess.check_output([sys.executable, str(router), "--task", "explain the code",
                                              "--root", workspace], text=True, timeout=60)
        route = json.loads(output)
        self.assertEqual(route["discipline"]["revision"],
                         eos_discipline.describe(eos_activate.ep.ENGINE_ROOT)["revision"])
        self.assertNotIn("text", route["discipline"])
        self.assertIn("fable_5_1_signal", route)

    def test_session_context_is_project_scoped(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as other:
            for host in ("claude", "codex"):
                for path, expected in ((root, True), (other, False)):
                    payload = io.BytesIO(json.dumps({"cwd": path, "hook_event_name": "SessionStart"}).encode())
                    output = io.StringIO()
                    with patch.dict(os.environ, {"EOS_NEXUS_WORKSPACE": root}), \
                         patch.object(sys, "stdin", io.TextIOWrapper(payload)), contextlib.redirect_stdout(output):
                        eos_host_hooks.context(host)
                    self.assertEqual("<eos-discipline revision=" in output.getvalue(), expected)

    def test_selection_and_load_depend_on_the_actual_hook(self):
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as home:
            payload = {"cwd": workspace, "session_id": "active-A", "tool_name": "Skill",
                       "tool_use_id": "call-1", "tool_input": {"skill": "fable-5-1", "prompt": "canary-sensitive"}}
            with patch.dict(os.environ, {"EOS_NEXUS_WORKSPACE": workspace}), patch.object(nexus_event.ep, "EOS_HOME", home):
                for hook in ("PreToolUse", "PostToolUseFailure", "PostToolUse"):
                    nexus_event.observe_hook("claude", {**payload, "hook_event_name": hook})
            files = list(Path(home).rglob("*.jsonl"))
            self.assertEqual(len(files), 1)
            raw = files[0].read_text(encoding="utf-8")
            self.assertNotIn("canary-sensitive", raw)
            self.assertNotIn("active-A", raw)
            self.assertEqual([json.loads(line)["kind"] for line in raw.splitlines()],
                             ["tool.started", "tool.failed", "tool.completed", "skill.loaded"])

    def test_native_agent_stop_does_not_confirm_success(self):
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as home:
            payload = {"cwd": workspace, "session_id": "s", "agent_id": "child-A", "agent_type": "reviewer"}
            with patch.dict(os.environ, {"EOS_NEXUS_WORKSPACE": workspace}), patch.object(nexus_event.ep, "EOS_HOME", home):
                for event in ("SubagentStart", "SubagentStop"):
                    nexus_event.observe_hook("codex", {**payload, "hook_event_name": event})
            journal = next(Path(home).rglob("*.jsonl"))
            events = [json.loads(line) for line in journal.read_text(encoding="ascii").splitlines()]
            self.assertEqual([event["kind"] for event in events], ["agent.started", "agent.stopped"])
            self.assertEqual(events[0]["correlation"], events[1]["correlation"])

    def run_hook(self, function, payload, root, home):
        source = io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode()))
        output = io.StringIO()
        with patch.dict(os.environ, {"EOS_NEXUS_WORKSPACE": root}), \
                patch.object(nexus_event.ep, "EOS_HOME", home), \
                patch.object(sys, "stdin", source), contextlib.redirect_stdout(output):
            function("claude")
        records = [json.loads(line) for journal in Path(home).rglob("*.jsonl")
                   for line in journal.read_text(encoding="ascii").splitlines()]
        return output.getvalue(), records

    def test_stdout_context_is_not_reported_as_injected(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as home:
            _, records = self.run_hook(eos_host_hooks.context,
                                       {"cwd": root, "session_id": "s", "hook_event_name": "SessionStart"},
                                       root, home)
        kinds = [row["kind"] for row in records]
        self.assertIn("discipline.context_emitted", kinds)
        self.assertNotIn("discipline.injected", kinds)

    def test_both_core_sections_survive_missing_task_route(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as home:
            for handler, event in ((eos_host_hooks.context, "SessionStart"),
                                   (eos_host_hooks.prompt, "UserPromptSubmit")):
                with patch.object(eos_host_hooks, "route", return_value=None):
                    output, records = self.run_hook(handler, {"cwd": root, "session_id": "resumed",
                                                             "hook_event_name": event, "source": "compact",
                                                             "prompt": "continue"}, root, home)
                context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
                self.assertIn("## Fable 5.2", context)
                self.assertIn("## GPT-6.2 Astra", context)
                mechanism = "native-session-context" if event == "SessionStart" else "native-prompt-context"
                self.assertTrue(any(row["kind"] == "discipline.context_emitted" and row["mechanism"] == mechanism
                                    for row in records))

    def test_prompt_routing_records_selection_without_the_prompt(self):
        payload = {"cwd": None, "session_id": "s", "hook_event_name": "UserPromptSubmit",
                   "prompt": "fix a security bug and add tests canary-sensitive"}
        argv = list(sys.argv)
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as home:
            payload["cwd"] = root
            output, records = self.run_hook(eos_host_hooks.prompt, payload, root, home)
        self.assertEqual(sys.argv, argv)
        self.assertNotIn("canary-sensitive", output + json.dumps(records))
        self.assertIn("<eos-route>", json.loads(output)["hookSpecificOutput"]["additionalContext"])
        kinds = {row["kind"] for row in records}
        self.assertLessEqual({"query.routed", "agent.selected"}, kinds)
        self.assertNotIn("agent.started", kinds)

    def test_prompt_routing_is_one_contract_with_gate_and_policy(self):
        payload = {"cwd": None, "session_id": "s", "hook_event_name": "UserPromptSubmit",
                   "prompt": "deploy to production and delete the old database"}
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as home:
            payload["cwd"] = root
            output, _ = self.run_hook(eos_host_hooks.prompt, payload, root, home)
        context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
        self.assertEqual(context.count("<eos-route>"), 1)
        self.assertNotIn("[FABLE ROUTE]", context)
        self.assertRegex(context, r"project: .* \| risk: \w+")
        self.assertRegex(context, r"gate: \w+")
        output.encode("ascii")  # the host receives ASCII JSON whatever the console codepage is

    def test_prompt_routing_survives_lone_surrogates_and_persian(self):
        for text in ("fix it \udc9e now", "سلام EOS را اصلاح کن \U0001F50D"):
            payload = {"cwd": None, "session_id": "s", "hook_event_name": "UserPromptSubmit", "prompt": text}
            with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as home:
                payload["cwd"] = root
                output, _ = self.run_hook(eos_host_hooks.prompt, payload, root, home)
            self.assertIn("<eos-route>", json.loads(output)["hookSpecificOutput"]["additionalContext"])

    def test_resume_uses_the_open_objective_for_the_current_project(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as home:
            child = Path(root) / "reader"
            child.mkdir()
            (child / "Cargo.toml").write_text("[package]\n", encoding="ascii")
            script = Path(eos_activate.ep.ENGINE_ROOT) / "tools" / "work_state.py"
            result = subprocess.run([sys.executable, "-B", str(script), "objective", "open",
                                     "--project", "auto-reader", "--session", "previous", "--task",
                                     "1. Read inventory\n2. Verify outcome"],
                                    cwd=root, env={**os.environ, "EOS_HOME": home, "EOS_WORKSPACE": root},
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            payload = {"cwd": str(child), "session_id": "next", "hook_event_name": "UserPromptSubmit",
                       "prompt": "devam et"}
            output, _ = self.run_hook(eos_host_hooks.prompt, payload, root, home)
            context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
            self.assertIn("project: auto-reader", context)
            self.assertIn("OPEN OBJECTIVE", context)
            self.assertIn("Read inventory", context)

    def test_objective_and_discipline_survive_compaction_in_the_same_session(self):
        """A compaction loses the earlier prompts: the next prompt must still carry the same discipline text and the
        open objective, in the same session, with no new typed instruction."""
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as home:
            child = Path(root) / "reader"
            child.mkdir()
            (child / "Cargo.toml").write_text("[package]\n", encoding="ascii")
            script = Path(eos_activate.ep.ENGINE_ROOT) / "tools" / "work_state.py"
            opened = subprocess.run([sys.executable, "-B", str(script), "objective", "open", "--project", "auto-reader",
                                     "--session", "long", "--task", "1. Read inventory\n2. Verify outcome"],
                                    cwd=root, env={**os.environ, "EOS_HOME": home, "EOS_WORKSPACE": root},
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(opened.returncode, 0, opened.stdout + opened.stderr)
            base = {"cwd": str(child), "session_id": "long"}
            before, first = self.run_hook(eos_host_hooks.prompt, {**base, "hook_event_name": "UserPromptSubmit",
                                                                 "prompt": "continue"}, root, home)
            self.run_hook(eos_host_hooks.context, {**base, "hook_event_name": "SessionStart", "source": "compact"}, root, home)
            after, second = self.run_hook(eos_host_hooks.prompt, {**base, "hook_event_name": "UserPromptSubmit",
                                                                 "prompt": "continue"}, root, home)
            for output in (before, after):
                context = json.loads(output)["hookSpecificOutput"]["additionalContext"]
                self.assertIn("OPEN OBJECTIVE", context)
                self.assertIn("Read inventory", context)
                self.assertIn("Verify outcome", context)
                self.assertIn("project: auto-reader", context)
            hashes = {row.get("content_sha256") for row in second if row["kind"] == "discipline.context_emitted"}
            self.assertEqual(len(hashes), 1, hashes)  # the same discipline text before and after the compaction
            self.assertNotIn('"decision": "block"', before + after)  # the observer never blocks

    def test_a_project_named_in_the_prompt_does_not_split_the_ledger(self):
        """The router may resolve another project from a word in the prompt; the objective still lives under the
        workspace identity, so the session's own commands find it."""
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as home:
            (Path(root) / ".eos").mkdir()
            (Path(root) / ".eos" / "project.json").write_text(json.dumps({"id": "ws-identity"}), encoding="utf-8")
            routed = {"resolved": {"project_id": "named-in-prompt"}, "risk": {"level": "low"}, "skills": {}, "agents": {}}
            task = "1. Fix the panel layout\n2. Verify the outcome\n3. Report it"
            with patch.object(eos_host_hooks, "route", return_value=routed), patch.dict(os.environ, {"EOS_HOME": home}):
                output, _ = self.run_hook(eos_host_hooks.prompt, {"cwd": root, "session_id": "s",
                                                                  "hook_event_name": "UserPromptSubmit", "prompt": task}, root, home)
            self.assertIn("project: ws-identity", json.loads(output)["hookSpecificOutput"]["additionalContext"])
            work = Path(root) / ".agents" / "evidence" / "work"
            self.assertTrue((work / "ws-identity" / "objective.json").is_file())
            self.assertFalse((work / "named-in-prompt" / "objective.json").exists())

    def test_prompt_routing_is_silent_outside_a_workspace(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as other, \
                tempfile.TemporaryDirectory() as home:
            output, records = self.run_hook(eos_host_hooks.prompt,
                                            {"cwd": other, "session_id": "s", "prompt": "fix",
                                             "hook_event_name": "UserPromptSubmit"}, root, home)
        self.assertEqual((output, records), ("", []))

    def test_claude_agents_are_loadable_and_never_widened(self):
        engine = Path(eos_activate.ep.ENGINE_ROOT)
        with tempfile.TemporaryDirectory() as root, patch.object(claude_agents.ep, "EOS_HOME", root):
            destination = Path(root) / "agents"
            destination.mkdir()
            # An older release's primary-mode file is EOS's; a user's edit of it is not.
            old = "---\ndescription: Old coordinator.\nmode: primary\n---\nbody\n"
            shipped = Path(root) / "versions" / "0.2.6" / "engine" / "agents"
            shipped.mkdir(parents=True)
            (shipped / "chief-architect.md").write_text(old, encoding="utf-8")
            (destination / "chief-architect.md").write_text(old, encoding="utf-8")
            (destination / "verifier.md").write_text(
                (engine / "agents" / "verifier.md").read_text(encoding="utf-8") + "my own rule\n", encoding="utf-8")
            # A verbatim copy left by an older install, and a user's own agent.
            shutil.copy(engine / "agents" / "reviewer.md", destination / "reviewer.md")
            (destination / "architect.md").write_text("---\nname: mine\ndescription: x\n---\n", encoding="utf-8")
            report = claude_agents.install(destination, True)
            self.assertEqual(report["conflicts"], ["architect", "verifier"])
            self.assertIn("chief-architect", report["written"])
            self.assertIn("reviewer", report["written"])
            self.assertTrue((Path(report["backup"]) / "reviewer.md").is_file())
            self.assertIn("name: mine", (destination / "architect.md").read_text(encoding="utf-8"))
            tools = {path.stem: path.read_text(encoding="utf-8").split("tools: ")[1].split("\n")[0]
                     for path in destination.glob("*.md") if path.stem not in ("architect", "verifier")}
            for name, granted in tools.items():
                self.assertEqual("Edit" in granted, name == "implementer", name)
            self.assertIn("Bash", tools["test-engineer"])
            self.assertNotIn("Bash", tools["reviewer"])
            self.assertEqual(claude_agents.install(destination, True)["written"], [])

    def test_native_hook_writers_keep_complete_records(self):
        worker = (
            "import sys, nexus_event as event; "
            "[event.emit(sys.argv[1], 'claude-concurrent', 'claude', 'tool.completed', "
            "tool=f'{sys.argv[2]}-{i}') for i in range(25)]"
        )
        tools = Path(nexus_event.__file__).parent
        with tempfile.TemporaryDirectory() as workspace, tempfile.TemporaryDirectory() as home:
            children = [subprocess.Popen([sys.executable, "-B", "-c", worker, workspace, str(i)],
                                         cwd=tools, env={**os.environ, "EOS_HOME": home}) for i in range(4)]
            try:
                for child in children:
                    self.assertEqual(child.wait(timeout=20), 0)
            finally:
                for child in children:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
            journal, = Path(home).rglob("*.jsonl")
            records = [json.loads(line) for line in journal.read_text(encoding="ascii").splitlines()]
            self.assertEqual(len(records), 100)
            self.assertEqual({row["tool"] for row in records}, {f"{i}-{j}" for i in range(4) for j in range(25)})


if __name__ == "__main__":
    unittest.main()
