import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import state_prune


def make_home(names, active, previous):
    home = Path(tempfile.mkdtemp(prefix="eos-prune-"))
    for name in names:
        (home / "versions" / name / "engine").mkdir(parents=True)
        (home / "versions" / name / "engine" / "x.txt").write_text("x")
        (home / "state").mkdir(exist_ok=True)
        (home / "state" / f"install-{name}.log").write_text("log")
    config = {"schema": 1, "active_version": active, "previous_version": previous,
              "versions": [{"version": n} for n in names]}
    (home / "config.json").write_text(json.dumps(config))
    return home


class Prune(unittest.TestCase):
    def test_keeps_active_previous_and_newest_and_removes_the_rest(self):
        names = ["1.0.10-rc.%d" % n for n in range(1, 9)]
        home = make_home(names, "1.0.10-rc.8", "1.0.10-rc.7")
        with mock.patch.object(state_prune, "busy_versions", return_value=set()):
            result = state_prune.plan(home, 3)
            self.assertEqual(result["remove_versions"], ["1.0.10-rc.%d" % n for n in range(1, 6)])
            state_prune.apply(home, result)
        left = sorted(p.name for p in (home / "versions").iterdir())
        self.assertEqual(left, ["1.0.10-rc.6", "1.0.10-rc.7", "1.0.10-rc.8"])
        self.assertFalse((home / "state" / "install-1.0.10-rc.1.log").exists())
        self.assertTrue((home / "state" / "install-1.0.10-rc.8.log").exists())
        config = json.loads((home / "config.json").read_text())
        self.assertEqual([v["version"] for v in config["versions"]], left)
        self.assertTrue((home / "config.json.pre-prune.bak").is_file())

    def test_a_version_in_use_is_kept(self):
        names = ["1.0.10-rc.%d" % n for n in range(1, 7)]
        home = make_home(names, "1.0.10-rc.6", "1.0.10-rc.5")
        with mock.patch.object(state_prune, "busy_versions", return_value={"1.0.10-rc.1"}):
            result = state_prune.plan(home, 2)
        self.assertNotIn("1.0.10-rc.1", result["remove_versions"])
        self.assertIn("1.0.10-rc.2", result["remove_versions"])

    def test_dry_run_removes_nothing_and_active_is_never_a_candidate(self):
        names = ["1.0.10-rc.1", "1.0.10-rc.2", "1.0.10-rc.3"]
        home = make_home(names, "1.0.10-rc.1", "1.0.10-rc.2")
        with mock.patch.object(state_prune, "busy_versions", return_value=set()):
            self.assertEqual(state_prune.plan(home, 0)["remove_versions"], ["1.0.10-rc.3"])
            state_prune.main(["--home", str(home), "--keep", "0"])
        self.assertEqual(len(list((home / "versions").iterdir())), 3)

    def test_old_finished_skill_jobs_are_removed_but_fresh_ones_stay(self):
        home = make_home(["1.0.10-rc.1"], "1.0.10-rc.1", None)
        jobs = home / "state" / "skill-acquire" / "jobs"
        jobs.mkdir(parents=True)
        old, fresh = jobs / "a.json", jobs / "b.json"
        old.write_text("{}")
        fresh.write_text("{}")
        past = time.time() - 30 * 86400
        os.utime(old, (past, past))
        with mock.patch.object(state_prune, "busy_versions", return_value=set()):
            state_prune.apply(home, state_prune.plan(home, 3))
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def test_unknown_process_state_keeps_everything(self):
        names = ["1.0.10-rc.%d" % n for n in range(1, 7)]
        home = make_home(names, "1.0.10-rc.6", "1.0.10-rc.5")
        with mock.patch.object(state_prune.subprocess, "run", side_effect=OSError("no ps")):
            self.assertEqual(state_prune.plan(home, 2)["remove_versions"], [])


    def test_apply_is_refused_while_an_install_holds_the_lock(self):
        names = ["1.0.10-rc.%d" % n for n in range(1, 7)]
        home = make_home(names, "1.0.10-rc.6", "1.0.10-rc.5")
        held = state_prune.hold_install_lock(home)
        self.assertIsNotNone(held)
        try:
            self.assertEqual(state_prune.main(["--home", str(home), "--keep", "1", "--apply"]), 1)
        finally:
            state_prune.release_install_lock(held)
        self.assertEqual(len(list((home / "versions").iterdir())), 6)

    def test_budget_is_atomic_under_parallel_installs(self):
        import threading  # noqa: PLC0415
        import skill_acquire as sa  # noqa: PLC0415
        home = Path(tempfile.mkdtemp(prefix="eos-budget-"))
        workspace = str(home / "ws")
        got = []
        with mock.patch.object(sa.ep, "EOS_HOME", str(home)):
            threads = [threading.Thread(target=lambda n=n: got.append(sa.reserve_auto_install(workspace, "s%d" % n)))
                       for n in range(12)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(sum(got), sa.AUTO_INSTALLS_PER_DAY)
            self.assertEqual(sa.auto_installs_today(workspace), sa.AUTO_INSTALLS_PER_DAY)


if __name__ == "__main__":
    unittest.main()
