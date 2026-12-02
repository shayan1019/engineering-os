"""Regression tests: claude_route_hook.py must never fail a user's prompt.

Root cause covered: a UserPromptSubmit payload with bytes that are not valid UTF-8
could become lone surrogates and cause the hook to exit before producing its response.

Hermetic: the hook under test is copied into a temp workspace with a stub router, so the
real .agents tree and its telemetry are never touched. Set EOS_TEST_HOOK_SRC to test
another copy of the hook (e.g. the pre-fix version).
"""
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK_SRC = os.environ.get("EOS_TEST_HOOK_SRC") or os.path.join(HERE, "claude_route_hook.py")

STUB_ROUTER = r'''
import json, sys
mode = open(__file__.replace("route_task.py", "mode.txt")).read().strip() if True else "ok"
if mode == "crash":
    sys.stderr.write("boom"); sys.exit(2)
if mode == "badjson":
    print("not json"); sys.exit(0)
task = sys.stdin.read()
if "--task-stdin" not in sys.argv or not task:
    sys.exit(3)
print(json.dumps({"resolved": {"project_id": "türkçe-\U0001F50D"}, "risk": {"level": "low", "policy": {"gate": "auto"}},
                  "skills": {"primary": ["tdd"]}, "kg_required": False, "echo_len": len(task)}, ensure_ascii=False))
'''


class RouteHookNeverFailsPrompt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="route_hook_test_")
        cls.ws = os.path.join(cls.tmp, "ws")
        tools = os.path.join(cls.ws, ".agents", "tools")
        router = os.path.join(cls.ws, ".agents", "router")
        os.makedirs(tools)
        os.makedirs(router)
        cls.hook = os.path.join(tools, "claude_route_hook.py")
        shutil.copyfile(HOOK_SRC, cls.hook)
        with open(os.path.join(router, "route_task.py"), "w", encoding="utf-8") as f:
            f.write(STUB_ROUTER)
        cls.home = os.path.join(cls.tmp, "home")
        os.makedirs(os.path.join(cls.home, ".claude"))
        cls.settings = os.path.join(cls.home, ".claude", "settings.json")
        cls.home_env = {"USERPROFILE": cls.home, "HOME": cls.home, "CLAUDE_CONFIG_DIR": os.path.join(cls.home, ".claude")}
        cls.home_env["EOS_HOME"] = os.path.join(cls.home, ".eos")
        cls.mode_file = os.path.join(router, "mode.txt")
        cls.telemetry = os.path.join(router, "route_hook_telemetry.jsonl")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        with open(self.mode_file, "w") as f:
            f.write("ok")
        if os.path.exists(self.settings):
            os.remove(self.settings)

    def run_hook(self, fragment=b"hello", cwd=None, env=None, stdin=None):
        if stdin is None:
            stdin = json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": cwd or self.ws, "prompt": "PLACEHOLDER x"},
                               ensure_ascii=False).encode("utf-8").replace(b"PLACEHOLDER", fragment)
        return subprocess.run([sys.executable, self.hook], input=stdin, capture_output=True,
                              env=dict(os.environ, **self.home_env, **(env or {})), timeout=60)

    def assert_prompt_not_failed(self, r, expect_context=True):
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace")[-400:])
        self.assertEqual(r.stderr.strip(), b"", "hook must not write to stderr")
        if expect_context:
            out = json.loads(r.stdout.decode("ascii"))  # pure ASCII regardless of console codepage
            self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
            self.assertIn("[FABLE", out["hookSpecificOutput"]["additionalContext"])

    def test_ascii(self):
        self.assert_prompt_not_failed(self.run_hook(b"hello world"))

    def test_turkish_utf8(self):
        self.assert_prompt_not_failed(self.run_hook("güvenli şey ığü".encode("utf-8")))

    def test_persian_and_mixed_rtl_utf8(self):
        self.assert_prompt_not_failed(self.run_hook("سلام دنیا — EOS را اصلاح کن \U0001F50D".encode("utf-8")))

    def test_persian_cp1256_ansi_bytes(self):
        self.assert_prompt_not_failed(self.run_hook("سلام".encode("cp1256")))

    def test_emoji_utf8(self):
        self.assert_prompt_not_failed(self.run_hook("tamam \U0001F50D ✅ bitti".encode("utf-8")))

    def test_lone_invalid_byte(self):
        self.assert_prompt_not_failed(self.run_hook(b"abc \x9e def"))

    def test_truncated_emoji(self):
        self.assert_prompt_not_failed(self.run_hook("x \U0001F50D".encode("utf-8")[:-1] + b" y"))

    def test_cp1254_ansi_bytes(self):
        self.assert_prompt_not_failed(self.run_hook("şiğli ı".encode("cp1254")))

    def test_long_prompt_with_invalid_bytes(self):
        self.assert_prompt_not_failed(self.run_hook((b"uzun metin " * 600) + b"\x9d\x9e" + (b" son" * 50)))

    def test_json_escaped_lone_surrogate(self):
        stdin = json.dumps({"hook_event_name": "UserPromptSubmit", "cwd": self.ws, "prompt": "a \udc9e b"}).encode("ascii")
        self.assert_prompt_not_failed(self.run_hook(stdin=stdin))

    def test_utf8_mode_and_legacy_codepage_env(self):
        for env in ({"PYTHONUTF8": "1"}, {"PYTHONIOENCODING": "cp1254"}, {"PYTHONUTF8": "0", "PYTHONIOENCODING": "ascii"}):
            self.assert_prompt_not_failed(self.run_hook(b"abc \x9e d\xc4\xb1", env=env))

    def test_router_crash_warns_but_never_fails(self):
        with open(self.mode_file, "w") as f:
            f.write("crash")
        r = self.run_hook(b"hello")
        self.assertEqual(r.returncode, 0)
        self.assertIn(b"ROUTER WARNING", r.stdout)

    def test_router_bad_json_warns_but_never_fails(self):
        with open(self.mode_file, "w") as f:
            f.write("badjson")
        r = self.run_hook(b"hello")
        self.assertEqual(r.returncode, 0)
        self.assertIn(b"ROUTER WARNING", r.stdout)

    def test_garbage_stdin_is_silent_success(self):
        r = self.run_hook(stdin=b"\xff\xfe not json \x9e")
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr.strip()), (0, b"", b""))

    def test_non_object_json_is_silent_success(self):
        r = self.run_hook(stdin=b"[1, 2, 3]")
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr.strip()), (0, b"", b""))

    def test_non_string_fields_are_silent_success(self):
        r = self.run_hook(stdin=json.dumps({"prompt": 123, "cwd": ["x"]}).encode())
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr.strip()), (0, b"", b""))

    def test_out_of_scope_cwd_is_silent(self):
        r = self.run_hook(b"hello", cwd=os.path.abspath(os.sep))
        self.assertEqual((r.returncode, r.stdout.strip()), (0, b""))

    def register_eos_hook(self, command):
        with open(self.settings, "w", encoding="utf-8") as f:
            json.dump({"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": command}]}]}}, f)

    def test_silent_when_eos_prompt_hook_already_routes(self):
        home = Path(self.home_env["EOS_HOME"])
        wanted = home / "versions" / "current" / "engine" / "tools" / "eos_host_hooks.py"
        wanted.parent.mkdir(parents=True, exist_ok=True)
        wanted.write_text("# Canonical hook target fixture\n", encoding="utf-8")
        (home / "config.json").write_text('{"active_version": "current"}', encoding="utf-8")
        (home / "workspaces.json").write_text(json.dumps({"workspaces": [{"path": self.ws}]}), encoding="utf-8")
        command = shlex.join([os.path.abspath(sys.executable).replace("\\", "/"), "-B", wanted.as_posix(), "prompt", "claude"])
        self.register_eos_hook(command)
        result = self.run_hook(b"hello", env={"EOS_NEXUS_WORKSPACE": ""})
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr.strip()), (0, b"", b""))
        (home / "config.json").write_text('{"active_version": "other"}', encoding="utf-8")
        self.assert_prompt_not_failed(self.run_hook(b"hello", env={"EOS_NEXUS_WORKSPACE": ""}))

    def test_routes_when_registered_eos_hook_target_is_missing(self):
        self.register_eos_hook("C:/x/python.exe -B C:/x/engine/tools/eos_host_hooks.py prompt claude")
        self.assert_prompt_not_failed(self.run_hook(b"hello"))

    def test_routes_when_only_unrelated_hooks_are_registered(self):
        self.register_eos_hook("C:/x/python.exe -B C:/x/engine/tools/nexus_event.py claude")
        self.assert_prompt_not_failed(self.run_hook(b"hello"))

    def test_routes_when_user_settings_are_corrupt(self):
        with open(self.settings, "wb") as f:
            f.write(bytes([0x7B, 0x20, 0x6E, 0x6F, 0x74, 0x20, 0x6A, 0x73, 0x6F, 0x6E, 0x20, 0x9E]))
        self.assert_prompt_not_failed(self.run_hook(b"hello"))

    def test_telemetry_never_stores_prompt_text(self):
        self.run_hook(b"SECRET-PROMPT-TEXT-123")
        with open(self.telemetry, encoding="utf-8") as f:
            self.assertNotIn("SECRET-PROMPT-TEXT-123", f.read())


if __name__ == "__main__":
    unittest.main()
