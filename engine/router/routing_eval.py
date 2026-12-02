"""Score the router against routing_cases.json. usage: routing_eval.py [engine-dir] [--verbose]"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path


def evaluate(engine, cases, fixtures=()):
    results = []
    with tempfile.TemporaryDirectory(prefix="eos-routing-") as workspace:
        # The skills the dataset names are fixtures, so results do not depend on this machine.
        for name in fixtures:
            folder = Path(workspace) / ".agents" / "skills" / name
            folder.mkdir(parents=True)
            header = ["---", f"name: {name}", "description: fixture", "---", ""]
            (folder / "SKILL.md").write_text(chr(10).join(header), encoding="utf-8")
        for case in cases:
            run = subprocess.run([sys.executable, "-B", str(Path(engine) / "router" / "route_task.py"),
                                  "--task", case["task"], "--root", workspace, "--cwd", workspace],
                                 capture_output=True, text=True, encoding="utf-8", timeout=60,
                                 env={**os.environ, "PYTHONIOENCODING": "utf-8", "EOS_WORKSPACE": workspace})
            routed = json.loads(run.stdout)
            agents = routed["agents"]["specialists"]
            skills = routed["skills"]["primary"]
            problems = [f"missing {name}" for name in case.get("must", []) if name not in agents]
            problems += [f"unwanted {name}" for name in case.get("must_not", []) if name in agents]
            if len(agents) > case.get("max", 99):
                problems.append(f"{len(agents)} specialists > {case['max']}")
            problems += [f"missing skill {name}" for name in case.get("skills", []) if name not in skills]
            problems += [f"unwanted skill {name}" for name in case.get("no_skills", []) if name in skills]
            results.append({"id": case["id"], "agents": agents, "skills": skills, "problems": problems})
    return results


def main():
    here = Path(__file__).resolve().parent
    arguments = [value for value in sys.argv[1:] if value != "--verbose"]
    engine = arguments[0] if arguments else here.parent
    data = json.loads((here / "routing_cases.json").read_text(encoding="utf-8"))
    results = evaluate(engine, data["cases"], data.get("fixture_skills", ()))
    for row in results:
        if row["problems"] or "--verbose" in sys.argv:
            print(f"{'FAIL' if row['problems'] else 'PASS'} {row['id']}: {'; '.join(row['problems'])} "
                  f"| agents={row['agents']} skills={row['skills']}")
    passed = sum(not row["problems"] for row in results)
    mean = sum(len(row["agents"]) for row in results) / len(results)
    print(f"routing: {passed}/{len(results)} passed, mean specialists {mean:.2f}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
