"""Public surface of an engine: functions, CLI verbs/flags, JS functions and exports."""
import ast
import json
import re
import sys
from pathlib import Path


def surface(engine):
    engine = Path(engine)
    result = {}
    for folder in ("tools", "router"):
        for path in sorted((engine / folder).glob("*.py")):
            if path.name.startswith("test_"):
                continue
            tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            names = set()
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and not node.name.startswith("_"):
                    names.add("def:" + node.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args \
                        and node.func.attr in ("add_parser", "add_argument") \
                        and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    names.add("cli:" + node.args[0].value)
            result[f"{folder}/{path.name}"] = sorted(names)
    for path in sorted((engine / "host-plugins" / "opencode").glob("eos-*.js")):
        if ".test." in path.name or "resolver" in path.name:
            continue
        text = path.read_text(encoding="utf-8")
        result["host-plugins/opencode/" + path.name] = sorted(
            {"fn:" + name for name in re.findall(r"^(?:export )?(?:async )?function (\w+)", text, re.M)})
    return result


if __name__ == "__main__":
    old, new = surface(sys.argv[1]), surface(sys.argv[2])
    lost = {key: sorted(set(value) - set(new.get(key, []))) for key, value in old.items()}
    print(json.dumps({key: value for key, value in lost.items() if value}, indent=1) or "{}")
    print("files", len(old), "->", len(new), "surface", sum(map(len, old.values())), "->", sum(map(len, new.values())))
