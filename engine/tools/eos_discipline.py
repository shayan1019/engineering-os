"""Shared activation policy. Host/provider selection is outside this module."""
import hashlib
import json
from pathlib import Path
import re

SKILL = "fable-5-1"
NAME = "EOS Unified Engineering Discipline"
SOURCE = Path("skills") / SKILL / "core" / "activation-discipline.md"


def describe(engine):
    try:
        root = Path(engine)
        with (root / SOURCE).open("rb") as stream:
            raw = stream.read(1602)
        if len(raw) > 1601:
            raise ValueError("discipline file exceeds the supported bound")
        manifest_path = root.parent / "install-manifest.json"
        if manifest_path.is_file():
            with manifest_path.open(encoding="utf-8") as stream:
                manifest = json.loads(stream.read(2_000_001))
            rel = "engine/" + SOURCE.as_posix()
            expected = [entry.get("sha256") for entry in manifest["entries"] if entry.get("rel") == rel]
            if expected != [hashlib.sha256(raw).hexdigest().upper()]:
                raise ValueError("discipline does not match the installed manifest")
        text = raw.decode("utf-8").replace("\r\n", "\n").strip()
        header, _, text = text.partition("\n")
        revision = re.fullmatch(r"<!-- eos-discipline revision=([1-9][0-9]{0,3}) -->", header)
        text = text.strip()
        if not revision or not text or len(text) > 1500:
            raise ValueError("discipline length is outside the supported bound")
        if int(revision[1]) >= 3:
            sections = re.fullmatch(r"EOS Unified Engineering Discipline\n\n## Fable 5\.2\n\n(.+?)\n\n## GPT-6\.2 Astra\n\n(.+)", text, re.S)
            if not sections or not all(section.strip() for section in sections.groups()):
                raise ValueError("both core disciplines are required")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return {"status": "UNAVAILABLE", "source": SOURCE.as_posix()}
    return {"status": "AVAILABLE", "revision": int(revision[1]), "source": SOURCE.as_posix(),
            "content_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "text": text}


def render(policy):
    if policy.get("status") == "AVAILABLE":
        return (f'<eos-discipline revision="{policy["revision"]}" sha256="{policy["content_sha256"]}">\n'
                f'{policy["text"]}\n</eos-discipline>')
    return "<eos-discipline>Shared discipline is unavailable. Apply the existing EOS rules and report the missing source.</eos-discipline>"
