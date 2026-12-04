#!/usr/bin/env python3
"""EOS CEO: coordination decisions taken from evidence, not from the agent's own account.

The completion gate asks this module one question when a turn tries to end with open work: what is
actually wrong, and who should look at it? The answer is a class, a specialist from the existing
agent set and a brief. The host performs the delegation (a hook cannot start an agent); the next round
checks the host's own subagent events to see whether the specialist really ran, and escalates to a
different one when it did not help.

Evidence used, all of it observable:
  * the transcript tail: the last test run and whether it failed, and whether the closing message
    repeats an earlier one (a repeated diagnosis);
  * the files the objective touched, compared after whitespace and blank-line normalisation, so a
    cosmetic edit is not progress;
  * ticked and added items and recorded decisions;
  * SubagentStart events in the NEXUS stream for this session.

Classes -> specialist: failing_tests -> bug-hunter, repeated_diagnosis -> architect,
claimed_done -> verifier, cosmetic_changes -> reviewer, no_progress -> researcher.
A specialist already tried for this objective is skipped, so the same advice is never repeated.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

SPECIALIST = {
    "failing_tests": ("bug-hunter", "Find why the failing test fails. Give at least three falsifiable hypotheses, "
                      "test them with the smallest runs, and name the one cause with evidence."),
    "repeated_diagnosis": ("architect", "The same diagnosis keeps coming back without a fix. Propose one materially "
                           "different approach (not a variation), its blast radius and how to verify it."),
    "asking_permission": ("implementer", "The user authorised this objective in their own request. Do not ask for "
                          "permission again: take the next open item, implement it, test it and record the result. Stop "
                          "only for an out-of-scope, irreversible or new-financial-obligation step, or a concrete "
                          "failure you can show; the other items continue meanwhile."),
    "off_objective": ("verifier", "The last message does not address any open objective item. Take each open item, "
                      "name the exact work it asks for (the comparison, measurement or change), check whether that "
                      "work exists in the files or evidence, and return what is still missing per item."),
    "claimed_done": ("verifier", "The work is claimed finished but open items or evidence are missing. Verify each "
                     "open item against the files and a real test run and return PASS, FAIL or BLOCKED per item."),
    "cosmetic_changes": ("reviewer", "Recent edits changed formatting only. Review what is still unimplemented and "
                         "list the concrete missing change per open item."),
    "no_progress": ("researcher", "Nothing measurable moved. Establish what the open items need that is not yet "
                    "known (APIs, files, constraints) and return the facts, with sources."),
}
FALLBACK_ORDER = ("bug-hunter", "architect", "verifier", "reviewer", "researcher")
CLASS_ORDER = ("failing_tests", "asking_permission", "repeated_diagnosis", "off_objective", "claimed_done", "cosmetic_changes", "no_progress")
FAIL_MARK = re.compile(r"(?:\bFAILED\b|\b\d+ failed\b|Traceback \(most recent|AssertionError|\bFAIL:|\bERROR:|"
                       r"error TS\d+|npm ERR!|cargo test.*FAILED|exit code [1-9])", re.I)
PASS_MARK = re.compile(r"(?:\bOK\b\s*$|\b\d+ passed\b|\ball tests passed\b|\b0 failed\b|test result: ok)", re.I | re.M)
DONE_WORDS = re.compile(r"(?:\bdone\b|\bcompleted?\b|\bfinished\b|tamamlad|bitirdi|hepsi ge[cç]ti|\ball (?:items|steps) )", re.I)
MAX_TRANSCRIPT = 262144
MAX_FILES = 50
MAX_FILE_BYTES = 1 << 20


def shingles(text: str) -> set:
    words = re.findall(r"[a-z0-9_]+", text.lower())
    if len(words) < 3:
        return {" ".join(words)} if words else set()
    return {" ".join(words[i:i + 3]) for i in range(len(words) - 2)}


def similarity(a: str, b: str) -> float:
    left, right = shingles(a), shingles(b)
    if not left or not right:
        return 0.0
    return len(left & right) / len(left | right)


def tail_entries(path: str) -> list:
    """The last transcript entries (JSON lines), bounded. Unreadable evidence is an empty list."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            start = max(0, handle.tell() - MAX_TRANSCRIPT)
            handle.seek(start)
            rows = handle.read(MAX_TRANSCRIPT + 1).decode("utf-8", "replace").splitlines()
    except (OSError, TypeError, ValueError):
        return []
    out = []
    for row in rows[1:] if start and len(rows) > 1 else rows:
        try:
            value = json.loads(row)
        except ValueError:
            continue
        if isinstance(value, dict):
            out.append(value)
    return out[-60:]


def tool_results(entries: list) -> list:
    results = []
    for entry in entries:
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "tool_result":
                body = part.get("content")
                if isinstance(body, list):
                    body = " ".join(str(x.get("text", "")) for x in body if isinstance(x, dict))
                results.append(str(body or ""))
    return results


SUMMARY_FAILED = re.compile(r"\b(\d+) (?:failed|failures?|errors?)\b", re.I)
RUNNER = re.compile(r"(?:pytest|unittest|npm (?:run )?test|yarn test|pnpm test|go test|cargo test|jest|vitest|mocha|"
                    r"dotnet test|mvn.* test|gradle.* test|rspec|phpunit|make test)", re.I)


def test_commands(entries: list) -> dict:
    """tool_use id -> command, for the shell calls that look like a test runner."""
    found = {}
    for entry in entries:
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "tool_use":
                command = str((part.get("input") or {}).get("command") or "")
                if RUNNER.search(command):
                    found[str(part.get("id"))] = command
    return found


def classify_output(body: str) -> str:
    """failing / passing / unknown from one test run's output, read from its summary counts."""
    counts = [int(n) for n in SUMMARY_FAILED.findall(body)]
    if any(counts):
        return "failing"
    if re.search(r"(?:\bFAILED\b\s*\(|^FAILED |\bFAIL:|Traceback \(most recent|AssertionError|error TS\d+|npm ERR!|test result: FAILED)",
                 body, re.M):
        return "failing"
    if re.search(r"(?:\bOK\b\s*$|\b\d+ passed\b|\ball tests passed\b|\b0 failed\b|test result: ok)", body, re.I | re.M):
        return "passing"
    return "unknown"


def test_state(entries: list) -> tuple:
    """("failing" | "passing" | "unknown", excerpt) from the most recent result of a test-runner command."""
    ids = test_commands(entries)
    for entry in reversed(entries):
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in reversed(content):
            if not (isinstance(part, dict) and part.get("type") == "tool_result"):
                continue
            if str(part.get("tool_use_id")) not in ids:
                continue
            body = part.get("content")
            if isinstance(body, list):
                body = " ".join(str(x.get("text", "")) for x in body if isinstance(x, dict))
            state = classify_output(str(body or ""))
            if state == "failing":
                return "failing", re.sub(r"\s+", " ", str(body)[-400:]).strip()
            if state == "passing":
                return "passing", ""
    return "unknown", ""


WRITE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def touched_files(entries: list, root: str) -> list:
    """Files the agent wrote or edited, from the host's own tool calls: real work the ledger never recorded."""
    found = []
    for entry in entries:
        message = entry.get("message") if isinstance(entry.get("message"), dict) else {}
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if isinstance(part, dict) and part.get("type") == "tool_use" and part.get("name") in WRITE_TOOLS:
                value = (part.get("input") or {}).get("file_path") or (part.get("input") or {}).get("notebook_path")
                if isinstance(value, str) and value and value not in found:
                    found.append(value)
    return found[:MAX_FILES]


def normalised_digest(root: str, files: list) -> str:
    """One hash of the touched files with whitespace and blank lines removed: formatting is not progress."""
    digest = hashlib.sha256()
    for relative in sorted(set(str(f) for f in files))[:MAX_FILES]:
        path = Path(relative)
        if not path.is_absolute():
            path = Path(root) / relative
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        compact = "\n".join(re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip())
        digest.update(str(path).encode("utf-8", "replace") + b"\0" + compact.encode("utf-8", "replace") + b"\0")
    return digest.hexdigest()[:16]


def raw_digest(root: str, files: list) -> str:
    digest = hashlib.sha256()
    for relative in sorted(set(str(f) for f in files))[:MAX_FILES]:
        path = Path(relative) if Path(relative).is_absolute() else Path(root) / relative
        try:
            digest.update(path.read_bytes()[:MAX_FILE_BYTES])
        except OSError:
            continue
    return digest.hexdigest()[:16]


def unaddressed(spoken: str, pending: list) -> list:
    """Numbers of open items the message does not touch, when it addresses none of them.

    A long closing message that shares no specific term with any open item is off the objective: it may be
    new research, an old finding repeated, or a decision, but it is not the work the items ask for. Activity
    is not compliance, so this is judged on the words of the items, not on what was run or written."""
    try:
        import work_state  # noqa: PLC0415
    except ImportError:
        return []
    if len(spoken.split()) < 25 or not pending:
        return []
    heard = work_state.scope_tokens(spoken)
    missing = []
    for number, text in pending:
        wanted = work_state.scope_tokens(text)
        need = 3 if len(wanted) >= 6 else max(1, (len(wanted) + 1) // 2)
        if len(wanted & heard) >= need:
            return []  # it substantially touches at least one open item
        missing.append(number)
    return missing


ASKING_PERMISSION = re.compile(
    r"(shall i (?:proceed|go ahead|continue|apply)|should i (?:proceed|go ahead|continue|apply)|do you (?:want|approve|authori[sz]e)|"
    r"need your (?:approval|permission|go-ahead|confirmation)|awaiting your (?:approval|permission|decision)|"
    r"please (?:approve|confirm|authori[sz]e)|let me know (?:if|whether) (?:i should|you want)|"
    r"devam edeyim mi|uygulayay[ıi]m m[ıi]|onay[ıi]n[ıi]z[ıi]? (?:bekl|gerek)|onay verir misin|izin verir misin|"
    r"onay (?:gerek|bekl)|sizin onay|"
    r"yetki(?:niz|si|n)?\w* (?:gerek|iste|ver)|kullan[ıi]c[ıi] yetkisiyle|m[üu]dahale (?:i[çc]in|yetkisi)|"
    r"yetkisi gerektir|izninizle|onay[ıi]n[ıi]zla)", re.I)


GATED_TOPICS = re.compile(
    r"(real (?:account|money|funds|order|trade)|live (?:account|trading|order)|gerçek (?:hesap|para|işlem)|gercek (?:hesap|para|islem)|"
    r"credential|secret|api[ _-]?key|password|şifre|sifre|token|payment|ödeme|odeme|production|deploy|"
    r"rm -rf|reset --hard|push (?:to )?(?:main|master|origin)|publish|release|merge|transfer|withdraw|\bprod\b|go live|real-money|funded|sudo|\bssh\b|"
    r"risk limit|risk limiti|security (?:boundary|policy|control)|güvenlik|guvenlik|irreversible|delete|force.push|drop table)", re.I)


def asks_permission(spoken: str) -> bool:
    """The agent's closing words hand a routine decision back to the user. Only the tail counts: a question in
    the middle of a long report is not a stop."""
    tail = (spoken or "")[-600:]
    if GATED_TOPICS.search((spoken or "")[-3000:]):
        return False  # a question about a real action, a secret or a security boundary is a legitimate gate
    return bool(ASKING_PERMISSION.search(tail))


def classify(signals: dict) -> str:
    """The most specific thing that is wrong, in a fixed priority."""
    if signals.get("tests") == "failing":
        return "failing_tests"
    if signals.get("asking"):
        return "asking_permission"
    if signals.get("repeated"):
        return "repeated_diagnosis"
    if signals.get("off_objective"):
        return "off_objective"
    if signals.get("claimed_done"):
        return "claimed_done"
    if signals.get("cosmetic"):
        return "cosmetic_changes"
    return "no_progress"


def choose(klass: str, tried: list) -> tuple:
    """(class, specialist, brief). A specialist already tried is replaced by the next one in the order."""
    name, brief = SPECIALIST[klass]
    if name in tried:
        for alt_class in CLASS_ORDER:
            alt, alt_brief = SPECIALIST[alt_class]
            if alt not in tried:
                return alt_class, alt, alt_brief
        return klass, "", ""  # every specialist was tried: nothing new to delegate
    return klass, name, brief


def delegation_ran(events_path: str, specialist: str, since: str) -> bool:
    """Did the host start this specialist after `since`? Read from the NEXUS stream, not from the agent."""
    try:
        with open(events_path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            start = max(0, handle.tell() - MAX_TRANSCRIPT)
            handle.seek(start)
            rows = handle.read(MAX_TRANSCRIPT + 1).decode("utf-8", "replace").splitlines()
    except OSError:
        return False
    for row in rows:
        try:
            event = json.loads(row)
        except ValueError:
            continue
        if (isinstance(event, dict) and event.get("kind") == "agent.started"
                and event.get("agent") == specialist and str(event.get("ts", "")) >= since):
            return True
    return False


def brief_text(klass: str, specialist: str, brief: str, objective: dict, excerpt: str) -> str:
    pending = [item["text"] for item in objective.get("items", []) if isinstance(item, dict) and not item.get("done")]
    items = "; ".join(text[:90] for text in pending[:4])
    evidence = f" Last failing output: {excerpt[:240]}" if excerpt else ""
    if klass == "asking_permission":
        evidence += " Your last message handed a routine decision back to the user, who already authorised this work."
    if klass == "off_objective":
        evidence += (" Your last message touched none of the open items: research, edits, tests or a decision that "
                     "is not the requested work (the comparison, measurement or change the item names) is not "
                     "progress. Do that requested work itself; a decision such as keep-current is valid only after it.")
    return (f"CEO ({klass.replace('_', ' ')}): delegate now with the Agent tool, subagent_type \"{specialist}\". "
            f"Brief: {brief} Open items: {items}.{evidence} Merge the result into this objective: act on its "
            "finding, then record progress with `objective checkpoint` (tick, `--add` newly found work, or "
            "`--next`). Do not repeat your earlier analysis.")
