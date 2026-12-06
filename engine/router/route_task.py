#!/usr/bin/env python3
"""route_task.py — deterministic task router (stdlib only, no deps).

Usage:
  python route_task.py --task "BigHero'da entry bug var" [--cwd <dir>] [--root <workspace-root>] [--json]

Output: JSON {task, resolved, domains, kg_required, risk, fable_5_1_signal, skills, cores,
  delegation, verification, actions}
"""
import json
import os
import re
import sys

_SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))          # <engine>/router
_ENGINE_ROOT = os.path.dirname(_SCRIPT_DIR)                       # .agents (workspace) or engine (installed)
_DEFAULT_ROOT = os.environ.get("EOS_WORKSPACE") or os.getcwd()    # the project in scope

sys.path.insert(0, os.path.join(_ENGINE_ROOT, "tools"))
try:
    import eos_discipline
except ImportError:
    eos_discipline = None
try:
    import _eos_paths as _ep  # noqa: E402
except Exception:  # pragma: no cover - routing must still work without it
    _ep = None


def registry_dir(root: str) -> str:
    """Registry for the scope being routed for.

    A workspace that carries its own `.agents/registry` *is* that scope: it holds
    the curated catalog for the library the router is choosing from, so it wins.
    Only when the workspace has no control plane -- an installed product run
    against an ordinary project -- does the engine's bundled registry take over.
    That reverse order was the original fix for a real empty-route-map bug and it
    still holds; but engine-first also meant an installed engine routed over its
    own handful of names instead of the workspace library (deployed 0.2.4-alpha
    shipped a 7-name index against a 210-skill catalog), which silently emptied
    skills.primary.
    """
    candidate = os.path.join(root, ".agents", "registry")
    return candidate if os.path.isdir(candidate) else os.path.join(_ENGINE_ROOT, "registry")


def registry_file(root: str, filename: str) -> str:
    candidate = os.path.join(registry_dir(root), filename)
    if os.path.isfile(candidate):
        return candidate
    return os.path.join(_ENGINE_ROOT, "registry", filename)

KG_ON = [
    "ontoloji", "ontology", "knowledge graph", "graphrag", "graph rag",
    "bilgi grafiği", "bilgi grafı", "entity", "relation extraction",
    "node-edge", "graph kur", "graph cikar", "graph çıkar", "graph kur",
    "memory graph", "semantic graph", "knowledge-graph",
]
KG_OFF_EXPLICIT = ["typo", "bug", "düzelt", "duzelt", "fix", "test", "ui", "layout", "yazım", "satır"]

RISK_HIGH = [
    "trading", "sinyal", "emir", "order", "deploy", "sil", "delete", "migrate",
    "taşı", "tasi", "credential", "şifre", "sifre", "password", "ödeme", "odeme",
    "production", "canlı", "canli", "live", "geri dönüşü olmayan", "irreversible",
    "toplu", "bulk", "sistem kaydı", "registry",
]
RISK_LOW = ["typo", "tek satır", "one-line", "format", "rename", "yazım", "yazim", "görsel düzelt"]

# Stage 7 cutover: a defensible signal for when fable-5-1 should become the methodology
# owner for a task — NOT a duplicate of fable-5-1's own internal execution-depth classifier
# (core/task-complexity-classifier.md decides ATOMIC/DIRECT/PLANNED/GRAPH/... once loaded;
# this only decides whether the router should route to fable-5-1 at all). Reuses kg_required
# and risk_level (already computed) as the two strongest signals, plus a small, tightly-scoped
# keyword list for the remaining "methodology depth" cases neither of those already covers.
FABLE_METHODOLOGY_ON = [
    "çoklu dosya", "coklu dosya", "multi-file", "multiple files",
    "refactor", "regresyon", "regression",
    "bağımlılık", "bagimlilik", "dependency", "dependencies",
    "plan ve uygula", "plan->execute", "adım adım doğrula", "adim adim dogrula",
    "kanıt", "kanit", "evidence", "provenance",
    "çoklu ajan", "coklu ajan", "multi-agent", "paralel worker", "parallel worker",
    "merge owner", "tek yazar", "writer ownership",
    "uzun soluklu", "long-horizon",
]


def load_json(path):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def norm(p):
    return os.path.normcase(os.path.normpath(p))


_POSTFIX_PROHIBITION = re.compile(
    r"(?<!\w)(?:dokunma\w*|degistirme\w*|değiştirme\w*|karistirma\w*|karıştırma\w*|yapma\w*|"
    r"istemiyorum|yok|olmasin|olmasın)(?!\w)", re.IGNORECASE)
_PREFIX_PROHIBITION = re.compile(
    r"(?<!\w)(?:do\s+not|don't|dont|never|without|except|excluding|exclude|leave\s+alone|"
    r"hariç|haric|dışında|disinda|asla)(?!\w)", re.IGNORECASE)
_SENTENCE_SPLIT = re.compile(r"(?<=[.;!?])\s+|\n+|\s+(?:but|however|instead|ama|fakat|ancak)\s+", re.IGNORECASE)


# Need -> (request patterns, candidate skills in preference order). Candidates are only used when the
# host can load them, so a machine without a skill simply never gets it suggested.
TASK_NEEDS = [
    ("debug", r"\b(bug|bugs|error|errors|exception|traceback|crash|crashes|crashing|fails?|failing|failure|broken|hata|çalışmıyor|calismiyor|düzelt|duzelt)\b|\bfix(?:es|ed|ing)?\s+(?:a\s+|an\s+|the\s+|this\s+|that\s+|my\s+)?(?:\w+\s+){0,2}?(?:bug|error|crash|exception|failure|issue|problem|regression)|keyerror|typeerror|nullpointer",
     ["debugging-and-error-recovery", "systematic-debugging", "diagnosing-bugs", "fix-bug"]),
    ("ui", r"\b(ui|ux|frontend|front-end|dashboard|component|components|layout|responsive|css|accessibility|a11y|arayüz\w*|arayuz\w*|tasarım\w*|tasarim\w*|landing\s*page|landing|web\s*sitesi\w*|web\s*site\w*|website|websites|animasyon\w*|tipografi\w*|görsel tasar\w*|gorsel tasar\w*|hero\s+section|hero)\b",
     ["frontend-ui-engineering", "frontend-design", "ui-ux-pro-max", "ui-styling", "visual-design"]),
    ("api", r"\b(api|apis|endpoint|endpoints|restful|graphql|openapi|grpc|interface|sdk)\b|\brest\s+(?:api|endpoint|service)|\bapi\s+contract",
     ["api-and-interface-design", "design-an-interface"]),
    ("database", r"\b(database|db|sql|postgres|postgresql|mysql|sqlite|schema|migration|migrations|indexes|query|queries|orm|veritabanı|veritabani)\b",
     ["deprecation-and-migration", "domain-modeling", "api-and-interface-design"]),
    ("security", r"\b(security|secure|vulnerability|vulnerabilities|injection|xss|csrf|secrets|authentication|authentication|authorization|credential|credentials|security audit|güvenlik|guvenlik|owasp|threat)\b",
     ["security-and-hardening", "security-review"]),
    ("docs", r"\b(docs|documentation|document|readme|adr|runbook|changelog|guide|dokümantasyon|dokumantasyon|belge)\b",
     ["documentation-and-adrs", "docs", "doc-coauthoring"]),
    ("testing", r"\b(test|tests|testing|unit\s+tests?|e2e|coverage|tdd|pytest|jest|regression\s+tests?|test yaz)\b",
     ["test-driven-development", "tdd", "e2e-testing", "qa"]),
    ("data", r"\b(csv|dataset|datasets|spreadsheet|excel|xlsx|statistics|statistical|veri\s*analiz\w*|istatistik\w*|veri\s*seti\w*|aykiri|aykırı|outliers?|data\s+analysis|analy[sz]e\s+(?:the\s+)?data)\b",
     ["csv-profiling", "data:analyze", "xlsx", "statistical-analysis"]),
    ("refactor", r"\b(refactor|refactoring|cleanup|simplify|restructure|deduplicate|tech debt|debt|yeniden düzenle)\b",
     ["code-simplification", "request-refactor-plan", "codebase-design"]),
    ("review", r"\b(review|reviewer|pull request|code review|incele|inceleme)\b",
     ["code-review-and-quality", "code-review"]),
    ("performance", r"\b(performance|slow|latency|optimi[sz]e|optimization|profiling|profiler|benchmark|memory leak|fps|hız|hiz)\b",
     ["performance-optimization"]),
    ("planning", r"\b(plan|planning|roadmap|breakdown|spec|specification|design doc|architecture|mimari)\b",
     ["planning-and-task-breakdown", "spec-driven-development", "writing-plans"]),
    ("delivery", r"\b(ci/cd|ci pipeline|cd pipeline|pipeline|deploy|deployment|github actions|rebase|merge conflict)\b",
     ["ci-cd-and-automation", "git-workflow-and-versioning", "shipping-and-launch"]),
    ("continuation", r"\b(continue the (?:plan|task|work|objective)|resume the (?:plan|task|work|objective)|durable objective|work ledger|devam et|sürdür|surdur|hedef)\b",
     ["executing-plans", "incremental-implementation"]),
]


def task_needs(text):
    """Needs the request names, in order of appearance strength (number of distinct pattern hits)."""
    found = []
    for need, pattern, candidates in TASK_NEEDS:
        hits = {m.group(0).lower() for m in re.finditer(pattern, text, re.IGNORECASE)}
        if hits:
            found.append((len(hits), need, candidates))
    found.sort(key=lambda row: -row[0])
    return [(need, candidates) for _count, need, candidates in found[:3]]


def strip_negated(task):
    """Drop the part of a sentence that only says what must NOT be touched.

    "BigHeroAI, MT5 ve trading süreçlerine dokunma" names a project and a domain precisely to
    exclude them; matching those words as intent selected the trading project and its skills for
    an unrelated UI task. Turkish prohibitions are verb-final (drop everything up to the verb),
    English ones are verb-initial (drop from the marker on). Risk classification, agent selection
    and the fable signal keep the full text, so this only narrows project/skill intent."""
    kept = []
    for sentence in _SENTENCE_SPLIT.split(task):
        if not sentence:
            continue
        last = None
        for match in _POSTFIX_PROHIBITION.finditer(sentence):
            last = match
        if last is not None:
            sentence = sentence[last.end():]
        prefix = _PREFIX_PROHIBITION.search(sentence)
        if prefix is not None:
            sentence = sentence[:prefix.start()]
        if sentence.strip(" ,:-"):
            kept.append(sentence)
    return " . ".join(kept) if kept else task


_REPORT_CUE = re.compile(
    r"(?<!\w)(?:raporu\s+verdi|rapor\s+etti|bildirdi|dedi|demiş|demis|reported|said|says|claimed|"
    r"according\s+to|log\s+shows?|şu\s+raporu|su\s+raporu|the\s+following\s+report)(?!\w)", re.IGNORECASE)


def _strip_reports(task):
    """Drop sentences that recount what someone or something reported.

    A pasted report names the project it came from; that is a reference, not an instruction to
    work there. Only project selection uses this, so risk and skill needs still see the full text."""
    kept = [sentence for sentence in _SENTENCE_SPLIT.split(task)
            if sentence and not _REPORT_CUE.search(sentence)]
    return " . ".join(kept) if kept else task


def _cwd_profile(profiles, cwd, root):
    if not cwd:
        return None
    cwd_n = norm(os.path.abspath(cwd))
    best = None
    for prof in profiles:
        p = norm(os.path.abspath(os.path.join(root, prof["path"])))
        if p == norm(os.path.abspath(root)):
            continue  # a profile that spans the whole workspace says nothing about the folder
        if cwd_n == p or cwd_n.startswith(p + os.sep):
            if best is None or len(p) > best[0]:
                best = (len(p), prof)
    return best[1] if best else None


def resolve_project(task, cwd, root):
    """Working directory first, then what the request instructs, never what it merely mentions."""
    profiles = load_json(registry_file(root, "PROJECT_PROFILES.json"))["profiles"]
    working = _cwd_profile(profiles, cwd, root)
    if working is not None:
        return working, "cwd"
    instruction = _strip_reports(strip_negated(task))
    task_l = instruction.lower()
    hits = []
    for prof in profiles:
        for alias in prof.get("aliases", []):
            if alias and re.search(r"(?<!\w)" + re.escape(alias.lower()) + r"(?!\w)", task_l):
                hits.append(prof)
                break
    if len(hits) == 1:
        return hits[0], "alias"
    if len(hits) > 1:
        return None, "ambiguous"
    if cwd:
        discovered = discover_project(cwd, root)
        if discovered:
            return discovered, "discovered"
    return None, "none"


TECH_DOMAINS = {
    "javascript": ["web", "frontend", "node"],
    "typescript": ["web", "frontend", "node"],
    "web": ["web", "frontend"],
    "static_web": ["web", "frontend"],
    "python": ["python"],
    "rust": ["rust"],
    "go": ["go"],
    "java": ["java"],
    "dotnet": ["dotnet", "csharp"],
    "dart": ["mobile", "flutter"],
    "android": ["mobile", "android"],
    "cpp": ["cpp"],
    "embedded": ["embedded", "firmware"],
    "container": ["devops", "docker"],
    "mql": ["trading", "mql5"],
}

MARKERS = {
    "package.json": "javascript", "tsconfig.json": "typescript",
    "pyproject.toml": "python", "requirements.txt": "python", "setup.py": "python",
    "Cargo.toml": "rust", "go.mod": "go", "pom.xml": "java", "build.gradle": "java",
    "pubspec.yaml": "dart", "AndroidManifest.xml": "android",
    "CMakeLists.txt": "cpp", "platformio.ini": "embedded",
    "docker-compose.yml": "container", "Dockerfile": "container",
    "index.html": "static_web",
}
EXT_MARKERS = {".mq5": "mql", ".mq4": "mql", ".mqh": "mql",
               ".csproj": "dotnet", ".sln": "dotnet", ".ino": "embedded"}
SKIP_DISCOVERY = {".git", ".venv", ".venv-win", "node_modules", "__pycache__", "dist",
                  "build", "target", "backups", ".agents", ".opencode", ".claude"}


def discover_project(cwd, root):
    """Discover an unregistered project from markers, never from a guess.

    A marker file is evidence of a technology; a directory name is not. The
    synthetic profile carries only what was observed, and its confidence says
    that architecture and tests are still UNKNOWN.
    """
    candidate = os.path.abspath(cwd)
    root_abs = os.path.abspath(root)
    while True:
        if os.path.isdir(candidate) and not any(part in SKIP_DISCOVERY
                                                for part in candidate.split(os.sep)):
            tech, markers = [], []
            try:
                entries = os.listdir(candidate)
            except OSError:
                entries = []
            for name in entries:
                if name in MARKERS and MARKERS[name] not in tech:
                    tech.append(MARKERS[name])
                    markers.append(name)
                for ext, label in EXT_MARKERS.items():
                    if name.lower().endswith(ext) and label not in tech:
                        tech.append(label)
                        markers.append(name)
            if tech:
                rel = os.path.relpath(candidate, root_abs).replace("\\", "/")
                domains = []
                for item in tech:
                    for domain in TECH_DOMAINS.get(item, []):
                        if domain not in domains:
                            domains.append(domain)
                return {
                    # The same id decision.infer_project, project_map, impact and
                    # the write guard use for a marker-discovered project. A
                    # second scheme (`discovered-`) made activation report
                    # PROJECT_UNRESOLVED for a folder the guard could map.
                    "id": "auto-" + re.sub(r"[^a-z0-9]+", "-",
                                           os.path.basename(candidate).lower()).strip("-")[:30],
                    "display": os.path.basename(candidate) + " (discovered)",
                    "path": rel,
                    "domains": domains,
                    "tech": tech,
                    "markers": sorted(set(markers)),
                    "preferred_skills": [],
                    "conditional_skills": [],
                    "invariants": ["discovered project: architecture and tests are UNKNOWN until inspected"],
                    "verify": [],
                    "confidence": "MEDIUM",
                }
        if norm(candidate) == norm(root_abs):
            return None
        parent = os.path.dirname(candidate)
        if parent == candidate:
            return None
        candidate = parent


def kg_required(task):
    t = task.lower()
    on = [w for w in KG_ON if w in t]
    if on:
        off = [w for w in KG_OFF_EXPLICIT if w in t]
        # kullanici grafik/ontoloji istegi acik -> KG acik; typo gibi basit islerle birlikte gelse de
        # "graph/ontoloji cikar" istegi once gelir
        if any(w in t for w in ["graph", "graf", "ontoloji", "entity"]) and off:
            return True, f"KG_ON keywords: {on} (explicit graph intent)"
        return True, f"KG_ON keywords: {on}"
    return False, "no KG trigger keywords"


def _keyword_hit(text: str, keyword: str) -> bool:
    """True when ``keyword`` begins a word in ``text``.

    RISK_HIGH used plain substring containment, so the ASCII Turkish question
    "nasil" (nasıl, "how") contained "sil" ("delete") and was classified
    irreversible: an innocuous turn demanded human approval and forced the
    methodology owner. A keyword must now start a word, which keeps the
    inflected forms Turkish actually writes ("silme", "silmek") while ending
    the mid-word class.

    The word is deliberately not ended: a regex that guessed Turkish
    morphology would trade this false positive for silent false negatives.
    The cost is a rare conservative miss ("silikon" reads as "sil"), and
    over-classification only asks for approval -- it never skips one.
    """
    return re.search(r"(?<!\w)" + re.escape(keyword), text) is not None


def risk_level(task):
    t = task.lower()
    high = [w for w in RISK_HIGH if _keyword_hit(t, w)]
    if high:
        return "high", high
    low = [w for w in RISK_LOW if _keyword_hit(t, w)]
    if low:
        return "low", low
    return "medium", []


# Structured risk.policy field (fable-5-1 Stage 5, policy/risk-contract.md). Additive only —
# reuses RISK_HIGH/RISK_LOW above as the sole classification vocabulary, no second keyword
# set. No "deny" tier: this control plane has no mechanism that can express or enforce one —
# see policy/risk-contract.md for why that's documented rather than invented.
_POLICY_GATE = {"high": "approval_required", "medium": "verify_required", "low": "auto"}
_POLICY_ACTION = {
    "approval_required": ("Yetkilendirilmiş görev kapsamındaki kod düzenleme, test, debug ve izole DEMO doğrulaması onay istemeden yürür; "
                          "gerçek finansal işlem, production değişikliği, canlı risk limiti ve güvenlik sınırı aşımı için "
                          "insan onayı al (AGENTS.md §10)."),
    "verify_required": "Bağımsız verifier/evidence olmadan PASS ilan etme (GRAPH_CORE §1.4/§1.7).",
    "auto": "Standart doğrulama akışı yeterli.",
}


def policy_for_risk(level):
    gate = _POLICY_GATE.get(level, "verify_required")
    return {
        "gate": gate,
        "action": _POLICY_ACTION[gate],
        "classification_strength": "keyword-match heuristic (RISK_HIGH/RISK_LOW) — not semantic risk analysis",
        "enforcement_strength": "checked-convention-only — no mechanical block in this workspace",
        "known_bypass_paths": [
            "model can ignore the label and act anyway",
            "no CI/process boundary intercepts tool calls here",
            "risk discovered mid-task is not retroactively reflected",
        ],
    }


def fable_5_1_signal(task, kg, risk):
    """Should fable-5-1 become the methodology owner for this task? Binary signal only —
    RISK_LOW-tagged trivial tasks (typo/one-line/format) never trigger it even if a weak
    methodology keyword also happens to match, since those tasks are ATOMIC by definition."""
    if risk == "low":
        return False, "risk=low (trivial, no methodology owner needed)"
    if kg:
        return True, "kg_required"
    if risk == "high":
        return True, "risk=high"
    t = task.lower()
    hit = [w for w in FABLE_METHODOLOGY_ON if w in t]
    if hit:
        return True, f"methodology keywords: {hit}"
    return False, "no signal"


def load_routing_map(root):
    p = registry_file(root, "ROUTING_MAP.json")
    if not os.path.exists(p):
        return None
    try:
        return load_json(p)
    except Exception:
        return None


def catalog_skills(root):
    """Curated skill catalog, or the indexed names when none exists.

    The curated catalog carries hand-maintained domains, trust and compatibility
    metadata for the whole workspace library. An installed engine has no workspace
    to curate, so it falls back to the index it just built: routing only needs the
    names to be present, and a missing catalog must not silently disable routing.
    """
    cat = registry_file(root, "SKILL_CATALOG.json")
    if os.path.exists(cat):
        data = load_json(cat)
        return data.get("entries", []) if isinstance(data, dict) else []
    # The index has one owner: it knows where an installed engine keeps it and
    # rebuilds it when a skill source changed.
    try:
        tools_dir = os.path.join(_ENGINE_ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import skill_index
        entries = skill_index.load_index().get("entries") or []
    except Exception:  # noqa: BLE001 - a broken index must not break routing
        return []
    return [{"name": e.get("name", "")} for e in entries]


def indexed_skill_names():
    """Names a host can load on the model's request (command-only skills excluded); empty when the index is unavailable."""
    try:
        tools_dir = os.path.join(_ENGINE_ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import skill_index
        return {e.get("name", "") for e in (skill_index.load_index().get("entries") or []) if e.get("name") and e.get("autoinvoke", True)}
    except Exception:  # noqa: BLE001 - a broken index must not break routing
        return set()


_DOC_FREQ = {}


def word_commonness():
    """(share of catalog skills whose name or description uses a word, catalog size): a word most skills use
    ("api", "data") says little about which one fits; a rare one ("csv") does."""
    if _DOC_FREQ:
        return _DOC_FREQ["f"], _DOC_FREQ["n"]
    counts, total, ok = {}, 0, False
    try:
        tools_dir = os.path.join(_ENGINE_ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import skill_index
        for entry in skill_index.load_index().get("entries") or []:
            total += 1
            for word in skill_index.tokens(str(entry.get("name", "")) + " " + str(entry.get("description", ""))):
                counts[word] = counts.get(word, 0) + 1
        ok = True
    except Exception:  # noqa: BLE001 - routing must survive a broken index; a failure is not cached
        pass
    if ok:
        _DOC_FREQ.update(f=counts, n=total)
    return counts, total


UBIQUITOUS = frozenset({"api", "app", "application", "code", "data", "file", "tool", "service", "system", "project", "user",
                        "command", "notes", "note", "web", "model", "agent"})


def is_common_word(word):
    """A word that does not tell skills apart. Large catalogs measure it (document frequency); a small catalog
    has too few documents to measure, so a word shared by a quarter of it, and the words every software request
    uses, count as common there."""
    counts, total = word_commonness()
    if total >= 40:
        return counts.get(word, 0) > max(6, total * 0.04)
    return word in UBIQUITOUS or (counts.get(word, 0) >= 2 and counts.get(word, 0) / max(total, 1) >= 0.25)


def catalog_match(catalog, domains):
    """Catalog domains -> skill adlari (minimum-yeterli aktivasyon icin aday havuzu)."""
    if not domains:
        return []
    dom = set(d.lower() for d in domains)
    hits = []
    for e in catalog:
        e_doms = set(d.lower() for d in e.get("domains", []))
        if e_doms & dom:
            hits.append(e["name"])
    return sorted(set(hits))


def apply_routing_map(task, skills, routing_map, available, installed):
    """Cakisan tetikleme kumelerinde TEK birincil sec.

    Tetik: gorev metninde cluster trigger'i VEYA kumenin 2+ uyesinin ayni anda
    aday havuzunda bulunmasi (belirsizlik durumu). Kazanan: primary'de KURULU olan
    ilk skill (installed); aday havuzunda yoksa enjekte edilir, havuzda varsa
    kaybedenler suppressed'a yazilir.
    Donen: (primary_listesi, suppressed_listesi, tetiklenen_kume_idleri)
    """
    if not routing_map:
        return [], [], []
    t = task.lower()
    primary_out = []
    suppressed = set()
    triggered_ids = []
    for cl in routing_map.get("clusters", []):
        candidates = [m for m in list(cl.get("primary", [])) + list(cl.get("fallback", []))]
        members = [m for m in candidates if m in installed]
        if not members:
            continue
        kw_hit = any(_keyword_hit(t, str(w).lower()) for w in cl.get("triggers", []))
        ambiguity_hit = len([m for m in members if m in available]) >= 2
        if not (kw_hit or ambiguity_hit):
            continue
        triggered_ids.append(cl["id"])
        t_l2 = task.lower()
        explicit = [m for m in members if len(m) >= 4 and re.search(rf"\b{re.escape(m)}\b", t_l2)]
        pick = sorted(explicit)[0] if explicit else members[0]  # explicit > primary->fallback sirasi
        # Ambiguity alone (two members merely sit in the project's preferred pool) dedupes the
        # cluster but never injects a skill: nothing in the task asked for it.
        if pick not in primary_out and (kw_hit or explicit):
            primary_out.append(pick)
        for m in members:
            if m != pick and m in available:
                suppressed.add(m)
    return primary_out, sorted(suppressed), triggered_ids


def _eos_skill_ranking(task, project_id, limit=3):
    """Rank the installed skill library for this task (EOS decision layer).

    OpenCode remains the loader; this only records which skills are competent
    for the task and why, so the choice is auditable.
    """
    try:
        tools_dir = os.path.join(_ENGINE_ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import skill_index
        res = skill_index.resolve(task, project_id or "", limit)
        return [{"name": c["name"], "score": c["score"], "trust": c["trust"],
                 "reasons": c["reasons"]} for c in res["chosen"]]
    except Exception as exc:  # ranking must never break routing
        return [{"name": None, "score": 0, "trust": "UNAVAILABLE", "reasons": [f"skill_index unavailable: {exc}"]}]


def _hit(text, *patterns):
    return any(re.search(pattern, text) for pattern in patterns)


# A clause that is only a prohibition ("change nothing", "sadece incele").
_FORBIDDING = (r"^(please )?(do not|don't) (change|edit|modify|write|touch)\w* anything",
               r"^(please )?change nothing", r"^no (code )?changes\b", r"^read[- ]only (review|audit|analysis|check)",
               r"^sadece (oku|incele|a[cç][iı]kla|raporla|bak)\s*$", r"^hi[cç]bir [sş]ey(i)? (de[gğ]i[sş]tirme|silme|yapma)",
               r"de[gğ]i[sş]iklik yapma$")
_POLITE = (r"^\s*((can|could|would|will|should|shall) (you|we|i)\b|please\b|how about\b|why don't (you|we)\b|let's\b|"
           r"are you able to\b|is it possible to\b|l[uü]tfen\b)\s*")
_ASKING = r"\bm[iıuü]s[iı]n(iz)?\b|(elim|al[iı]m) m[iı]\b"
_EXPLAINING = (r"^\s*(what|why|how|where|which|who|explain|describe|summari[sz]e|show(?!.*\bonly (to|for|when)\b)|tell|"
               r"check|does|did|is|are|was|were|has|have|do (you|we|they|i))\b",
               r"nas[iı]l\b[^.]*$", r"\bneden\b[^,]*\?\s*$", r"\bnedir\b", r"a[cç][iı]kla(r|y[iı]n)?\b", r"\banlat",
               r"ne yap[iı]yor", r"\bm[iıuü](y?d[iıuü])?\s*\?\s*$")
_REVIEWING = (r"\breview\b", r"\baudit", r"\bincele", r"denetle", r"g[oö]zden ge[cç]ir", r"\bresearch",
              r"ara[sş]t[iı]r")
_CHANGE = (r"\b(fix|add|implement|writ|creat|refactor|updat|build|remov|delet|renam|migrat|optimi[sz]|chang|edit|repair|"
           r"patch|replac|upgrad|instal|invent|design|drop|truncat|purg|wip|disabl|enabl|rotat|revok|merg|deploy|reset|"
           r"mak|standardi[sz]|flush|clear|overwrit|destroy|eras|kill|turn|giv|clean|ship|publish|releas|mov|hid|bump|"
           r"sync|archiv|rewrit|roll(?= ?back)|restart|reboot|relaunch|redeploy|revert)(e|es|ed|ing|s|ping|ting|led|ling)?\b",
           r"d[uü]zelt(?!m[ei]\b|il)", r"\bekle(?!nti)", r"\byaz(?![iı]l[iı]m)", r"olu[sş]tur", r"kald[iı]r(?!ma(y[iı]n)?\b)",
           r"\bsil(?=$|\W|in\b|iniz|er\b|elim|ebil|ecek|di\b|sin)", r"g[uü]ncelle(?!me\b)", r"de[gğ]i[sş]tir(?!me)",
           r"\byap(?!ma\b|[iı]yor|[iı]\b)", r"tamamla", r"\bonar", r"h[iı]zland[iı]r", r"\bkapat", r"temizle",
           r"\bta[sş][iı]", r"\buygula", r"\byenile", r"s[iı]f[iı]rla", r"bo[sş]alt")
_NEGATION = r"\b(do not|don't|never|without|avoid)\s+\w+(\s+(or|nor)\s+\w+)*"
_DESTRUCTIVE = (r"\b(drop|delet|truncat|purg|wip|remov|eras|flush|clear|reset|overwrit|destroy)\w*\b",
                r"\bsil(?!ent)", r"temizle", r"kald[iı]r(?!ma(y[iı]n)?\b)", r"s[iı]f[iı]rla", r"bo[sş]alt")
_DATA = (r"\b(table|record|database|data|users?|rows?|bucket|history|backup|account|session|folder|file|log|upload|"
         r"customer|invoice|order|payment|subscription|message)s?\b",
         r"\bdb\b", r"kay[iı]t", r"veri(?!fi)", r"tablo", r"kullan[iı]c[iı]", r"yedek", r"hesaplar[iı]", r"dosya",
         r"klas[oö]r")


# A verb that is also a noun is a noun after a determiner: "the release notes", "this sync job".
_NOUNISH = re.compile(r"\b(the|a|an|this|that|these|those|our|your|my|its|their)\s+(\w+\s+)?"
                      r"(release|sync|build|deploy|publish|archive|bump|clean|ship|move|merge|reset|change|update|patch|"
                      r"design|clear|log|rotation|migration)\w*\b")


def _clauses(text):
    parts = [part.strip() for part in re.split(
        r"(?<=[.;!?])\s+|,\s+|\bbut\b|\bama\b|\bfakat\b|\bancak\b|\bthen\b|\bbefore (?=\w+ing\b)|\bafter (?=\w+ing\b)",
        text) if part.strip()]
    clauses = []
    for part in parts:
        # "check X and delete Y" is a question and an order. A question keeps its
        # verbs together: "how do I add and remove users?" asks only.
        if re.match(r"\s*(please\s+)?(how (do|can|to|does|should)|what happens)\b", part) or (
                re.match(r"\s*(what|where|which|who|when|why)\b", part) and part.rstrip().endswith("?")):
            clauses.append(part)
        else:
            clauses.extend(piece.strip() for piece in re.split(r"\band\b|\bve\b", part) if piece.strip())
    return clauses


def _intent(text):
    """(commands, informational): how many clauses order a change, and whether any asks or reviews."""
    commands, informational = 0, False
    for clause in _clauses(text):
        if _hit(clause, *_FORBIDDING):
            informational = True
            continue
        body, polite = clause, False
        while True:
            found = re.match(_POLITE, body)
            if not found or not found.end():
                break
            body, polite = body[found.end():], True
        asking = bool(re.search(_ASKING, body))
        verbs = _hit(_NOUNISH.sub(" ", re.sub(_NEGATION, " ", body)), *_CHANGE)
        if _hit(body, *_EXPLAINING) and (not asking or _hit(body, r"a[cç][iı]kla", r"\banlat", r"[oö]zetle")):
            informational = True
        elif verbs:
            commands += 1
        elif _hit(body, *_REVIEWING):
            informational = True
        elif polite or asking:
            commands += 1  # a request whose verb is unknown is still a request
    return commands, informational


def _select_agents(task, domains, risk, kg, tech=None):
    """Smallest competent specialist set: intent first, then evidence in the wording.

    A request whose every clause only asks, explains or reviews gets no writer.
    Any ordering clause makes it a change, and an unclear request is treated as
    a change: under-staffing is the worse error. This is wording-based advice;
    the write guard and the gate enforce, whatever is selected here.
    """
    # str.lower() turns a Turkish capital dotted I into two code points.
    t = task.replace("\u0130", "i").lower()
    domain_set = {d.lower() for d in domains or []}
    specialists, why = [], {}

    def add(name, reason):
        if name not in specialists:
            specialists.append(name)
            why[name] = reason

    commands, informational = _intent(t)
    read_only = not commands and (informational or t.rstrip().endswith("?"))
    question = t.rstrip().endswith("?")
    review = _hit(t, r"\breview\b", r"\baudit", r"\bincele", r"denetle", r"g[oö]zden ge[cç]ir")
    research = _hit(t, r"\bresearch", r"ara[sş]t[iı]r", r"official (docs|documentation)")
    wanted = re.sub(_NEGATION, " ", t)

    security = _hit(t, r"\bsecur", r"g[uü]venlik", r"vulnerab", r"\bsecret", r"credential", r"permission",
                    r"\bauth(?!or(s|ed|ing)?\b)", r"\byetki", r"bypass", r"\badmin", r"\blogin", r"\btls\b", r"certificat", r"\btoken", r"s[iı]z[iı]nt[iı]", r"s[iı]zd[iı]r", r"injection", r"leaked",
                    r"password", r"[sş]ifre", r"parola", r"\bxss\b", r"\bcsrf\b", r"\bssrf\b", r"encrypt",
                    r"access control", r"take over")
    performance = _hit(t, r"performan", r"latency", r"\bslow", r"\bfaster\b", r"profil", r"benchmark",
                       r"bellek", r"\bmemory (leak|usage)", r"h[iı]zland", r"yava[sş]")
    numeric = _hit(t, r"formul", r"formül", r"rounding", r"\bpnl\b", r"leverage", r"kald[iı]ra[cç]",
                   r"\blot(?!\s+of)\b", r"\blot(u|lar)", r"position siz", r"hesapla(?!r)", r"hesab[iı]n[iı] (d[uü]zelt|g[uü]ncelle)", r"calculat", r"\bround(s|ed|ing)?\b", r"\bvat\b",
                   r"stop[- ]loss", r"pozisyon b[uü]y[uü]kl", r"\bmath(s|ematics|ematical)?\b", r"matematik",
                   r"\bratio\b")
    structural = _hit(t, r"refactor", r"architect", r"mimari", r"migrat", r"redesign",
                      r"across (the |several |multiple )", r"several (modules|files|services)",
                      r"multiple (modules|files|services)", r"every caller", r"birden fazla",
                      r"t[uü]m (mod[uü]l|dosya)")
    hard_bug = _hit(t, r"race condition", r"intermittent", r"root cause", r"k[oö]k neden", r"corrupt", r"deadlock",
                    r"data loss", r"regress", r"regresyon", r"ara s[iı]ra")
    bug = _hit(t, r"\bbug", r"\bhata", r"\bfix", r"d[uü]zelt", r"crash", r"fail", r"bozuk", r"k[iı]r[iı]k")
    destructive = _hit(wanted, *_DESTRUCTIVE) and _hit(t, *_DATA)
    asked = re.sub(r"so (that )?(the |all )?tests? (pass|passes|succeed)\w*", " ", t)
    tests = _hit(asked, r"\b(write|add|author|design)\b[^.;]{0,40}\btests?\b", r"\btdd\b", r"coverage",
                 r"test(i|ler|lerini|leri)? (yaz|ekle)")
    # Only a request whose single deliverable is tests goes without an implementer.
    tests_only = tests and not bug and not structural and not destructive and commands <= 1 and bool(re.match(
        r"\s*(please\s+)?(write|add|author)\s+(\w+\s+){0,2}tests?(\s*$|\s+(for|covering)\b)(?!.*\band\b)", t))

    if research:
        add("researcher", "external or documented knowledge is required")
    if read_only:
        if review:
            add("reviewer", "the requested outcome is an independent review")
        if security:
            add("security-auditor", "security question over the code")
        if performance and (review or not question):
            add("performance-engineer", "measured performance question")
    else:
        complex_change = structural or hard_bug or destructive
        if review:
            add("reviewer", "a review was asked for alongside the change")
        if structural:
            add("architect", "the change spans a boundary and needs a design and blast-radius step")
            add("dependency-analyst", "callers and contracts must be mapped before changing them")
        if hard_bug and bug:
            add("bug-hunter", "the root cause needs falsifiable hypotheses before a fix")
        if not tests_only:
            add("implementer", "task requires a code or file change")
        if tests:
            add("test-engineer", "test authoring or regression proof requested")
        if security:
            add("security-auditor", "security-sensitive surface")
        if performance:
            add("performance-engineer", "performance work needs measurement before and after")
        if numeric or (domain_set & {"trading", "finans", "finance"} and (complex_change or risk == "high")):
            add("logic-reviewer", "numeric contract, units or financial risk in scope")
        if complex_change or risk == "high":
            add("reviewer", "independent adversarial review of the change")
        if complex_change or security or performance or numeric or risk == "high":
            add("verifier", "PASS requires a mechanical gate artifact")
    if kg or _hit(t, r"kan[iı]t", r"provenance", r"evidence chain", r"verify data", r"veri k[oö]ken"):
        add("evidence-analyst", "claim or data provenance must be demonstrated")

    # A team larger than six stops being a team; drop the least decision-critical first.
    for name in ("evidence-analyst", "dependency-analyst", "performance-engineer", "test-engineer",
                 "bug-hunter", "researcher", "architect", "logic-reviewer"):
        if len(specialists) <= 6:
            break
        if name in specialists:
            specialists.remove(name)
            why.pop(name, None)

    all_roles = ("architect", "verifier", "implementer", "reviewer", "security-auditor", "test-engineer",
                 "performance-engineer", "evidence-analyst", "explore", "researcher",
                 "dependency-analyst", "logic-reviewer", "bug-hunter")
    skipped = [a for a in all_roles if a not in specialists]
    return {"orchestrator": "host-session", "coordination": "host-session",
            "specialists": specialists,
            "rationale": why, "not_needed": skipped,
            "tech": tech,
            "conditional": {"test-engineer": "test-engineer" in specialists,
                            "performance-engineer": "performance-engineer" in specialists}}


def main():
    args = sys.argv[1:]
    task = None
    cwd = None
    root = _DEFAULT_ROOT
    for i, a in enumerate(args):
        if a in ("--task", "--cwd", "--root"):
            if i + 1 < len(args):
                if a == "--task":
                    task = args[i + 1]
                elif a == "--cwd":
                    cwd = args[i + 1]
                elif a == "--root":
                    root = args[i + 1]
    if task is None and "--task-stdin" in args:
        task = sys.stdin.buffer.read(2_000_001).decode("utf-8", "replace")
    if not task:
        print(json.dumps({"error": "task required"}, ensure_ascii=False))
        sys.exit(2)
    prof, src = resolve_project(task, cwd or root, root)
    kg, kg_reason = kg_required(task)
    risk, risk_kw = risk_level(task)
    full_task = task
    task = strip_negated(task)

    domains = []
    skills = {"preferred": [], "catalog": [], "excluded": []}
    if prof:
        domains = prof.get("domains", [])
        skills["preferred"] = prof.get("preferred_skills", [])
        skills["catalog"] = catalog_match(catalog_skills(root), domains)
        skills["preferred"] = sorted(set(skills["preferred"]))

    catalog_entries = catalog_skills(root)
    catalog_names = {e.get("name", "") for e in catalog_entries}
    fable_active, fable_reason = fable_5_1_signal(full_task, kg, risk)
    if fable_active and "fable-5-1" in catalog_names:
        # Stage 7 canonical path: fable-5-1 owns methodology-depth work, including
        # KG-required work (it internalizes Knowledge/Evidence Graph natively) — this
        # replaces the pre-Stage-7 force-add of graph-engineering as a second authority.
        skills["preferred"] = sorted(set(skills["preferred"]) | {"fable-5-1"})
    elif kg:
        # Defensive fallback only: if this checkout doesn't have fable-5-1 in the catalog
        # (e.g. an older mirror), preserve the pre-Stage-7 behavior rather than silently
        # dropping KG-required routing.
        skills["preferred"] = sorted(set(skills["preferred"]) | {"graph-engineering"})

    routing_map = load_routing_map(root)
    available = set(skills["preferred"]) | set(skills["catalog"])
    installed = available | {e.get("name", "") for e in catalog_entries}
    # A skill the catalog lists but no host can discover (the index is what hosts load from) must
    # not be a routing primary: the host answers "Unable to load skill" and the cluster's loadable
    # fallback is never reached. Only narrow when an index exists, so a missing index never empties routing.
    loadable = indexed_skill_names()
    map_installed = (installed & loadable) if loadable else installed
    map_primary, map_suppressed, triggered = apply_routing_map(task, skills, routing_map, available, map_installed)
    primary = list(map_primary)
    selection_reasons = dict.fromkeys(map_primary, "routing-map")
    t_l = task.lower()
    for n in sorted(installed):
        if len(n) >= 4 and re.search(rf"\b{re.escape(n)}\b", t_l) and n not in primary:
            primary.append(n)
            selection_reasons[n] = "explicit-request"
    # A project preference is a bias, not relevance: it enters the route only when the skill
    # ranker also finds the skill competent for THIS task. Otherwise "read the panel file"
    # in a trading project loaded backtest, mt5-trading and mql-developer for no reason.
    # The ranker also adds a flat bonus for "project preferred skill"; that bonus is the bias
    # itself, so only a task-specific reason counts as relevance.
    intent = t_l
    for label in [*(prof or {}).get("aliases", []), (prof or {}).get("id", ""), (prof or {}).get("display", "")]:
        if label and len(label) >= 3:
            intent = re.sub(rf"(?<!\w){re.escape(str(label).lower())}(?!\w)", " ", intent)
    ranked_all = _eos_skill_ranking(intent, prof["id"] if prof else None, 8)
    task_words = set(re.findall(r"[^\W\d_]{3,}|\w*\d\w*", intent))
    generic = {"developer", "uzmani", "management", "skill", "data", "market", "and", "the", "tools",
               "design", "build", "code", "review", "quality", "error", "recovery", "interface", "engineering", "testing",
               "development", "driven", "docs", "project", "system", "service"}

    def named_in_task(skill):
        # "mt5-trading" is relevant to "MT5 EA lot hesabini duzelt": a stem of its own name appears.
        stems = [part[:5] for part in re.split(r"[-_]", skill) if len(part) >= 3 and part not in generic]
        return any(word.startswith(stem) for stem in stems for word in task_words)

    relevant = {row["name"] for row in ranked_all
                if row.get("name") and any(str(reason).startswith(("task domain:", "name match:"))
                                           for reason in row.get("reasons") or [])}
    for p in skills["preferred"]:
        if p in set(map_suppressed) or p in primary:
            continue
        shared = p == "fable-5-1" and fable_active
        if not shared and p not in relevant and not named_in_task(p):
            continue
        primary.append(p)
        selection_reasons[p] = "shared-methodology" if shared else "project-preference"
    # What the request NEEDS, independent of project names and of the exact words a skill is named by:
    # "fix a KeyError" needs debugging, "orders API" needs interface design. The first skill the host
    # can actually load for each need joins the route (at most three needs, four task skills overall).
    suppressed = set(map_suppressed)
    for need, candidates in task_needs(intent):
        # One task slot stays free for a skill whose own name matches the request.
        if len([x for x in primary if x != "fable-5-1"]) >= 3 or len(primary) >= 8:
            break
        if any(name in primary for name in candidates):
            continue
        picks = [name for name in candidates if name not in suppressed
                 and (name in loadable if loadable else name in installed)]
        # A visual request needs the build skill and the design skill: one front-end skill alone is half a team.
        for pick in picks[:2 if need == "ui" else 1]:
            if len([x for x in primary if x != "fable-5-1"]) >= 4 or len(primary) >= 8:
                break
            primary.append(pick)
            selection_reasons[pick] = "task-need:" + need
    # Relevance beyond the project and the phrase map: a loadable skill whose own name is a
    # distinctive part of the request is a fit for THIS task. At most two, and never a skill the
    # routing map suppressed or one no host can load.
    suppressed = set(map_suppressed)
    for row in ranked_all:
        name = row.get("name") or ""
        if len([x for x in primary if x != "fable-5-1"]) >= 4 or len(primary) >= 8:
            break
        if not name or name in primary or name in suppressed or (loadable and name not in loadable):
            continue
        hits = [str(reason) for reason in row.get("reasons") or [] if str(reason).startswith("name match:")]
        if not hits or any(str(reason).startswith("ui intent: code-plumbing") for reason in row.get("reasons") or []):
            continue
        # A long compound name ("alpaca-broker-trading-orders") matching on one common word is a coincidence.
        matched = hits[0].split(":", 1)[1].replace(",", " ").split()
        desc_words = {w for reason in row.get("reasons") or [] if str(reason).startswith("description match:")
                      for w in str(reason).split(":", 1)[1].replace(",", " ").split()}
        # The name alone is a coincidence ("meeting-notes" for a notes app, "analyze-project" for a data task): either two
        # words of the name are in the request, or the description supports the request with a word the name does not give.
        corroborated = bool(desc_words - set(matched))
        if len(set(matched)) < 2 and not corroborated:
            continue
        distinctive = [word for word in hits[0].split(":", 1)[1].replace(",", " ").split()
                       if word not in generic and not is_common_word(word)
                       and (len(word) >= 5 or (len(word) >= 3 and corroborated))]
        if distinctive or len([w for w in set(matched) if w not in generic]) >= 2:
            primary.append(name)
            selection_reasons[name] = "task-relevance"
    skills["primary"] = primary[:8]
    skills["selection_reasons"] = {name: selection_reasons[name] for name in skills["primary"]}
    skills["suppressed"] = map_suppressed
    skills["ranked"] = ranked_all[:3]
    agents = _select_agents(full_task, domains, risk, kg,
                            (prof or {}).get("tech") if prof else [])

    # One source of truth: delegation is a view of the selected specialists.
    delegation = [name for name in agents["specialists"] if name in ("reviewer", "verifier")]
    if "researcher" in agents["specialists"]:
        delegation = ["explorer"] + delegation

    risk_policy = policy_for_risk(risk)

    actions = ["load FABLE_CORE + GRAPH_CORE (core adapterlar)", "AGENTS.md kontratina uy"]
    if prof:
        actions.append("project: " + prof["id"] + " -> " + prof["path"])
        actions.extend(["invariant check: " + i for i in prof.get("invariants", [])])
        actions.extend(["verify: " + v for v in prof.get("verify", [])])
    else:
        actions.append("project tespit edilemedi -> new_project.py route")
    if risk_policy["gate"] != "auto":
        actions.append(risk_policy["action"])

    out = {
        "task": full_task,
        "resolved": {
            "project_id": prof["id"] if prof else None,
            "path": prof["path"] if prof else None,
            "legacy_path": prof.get("legacy_path") if prof else None,
            "source": src,
            "tech": (prof or {}).get("tech") or [],
            "confidence": (prof or {}).get("confidence") or "UNKNOWN",
        },
        "domains": domains,
        "kg_required": kg,
        "kg_reason": kg_reason,
        "risk": {"level": risk, "keywords": risk_kw, "policy": risk_policy},
        "fable_5_1_signal": {"active": fable_active, "reason": fable_reason, "present_in_catalog": "fable-5-1" in catalog_names},
        "skills": skills,
        "routing": {
            "map_version": routing_map.get("version") if routing_map else None,
            "triggered_clusters": triggered,
        },
        "cores": ["FABLE_CORE", "GRAPH_CORE"],
        "agents": agents,
        "delegation": delegation,
        "verification": prof.get("verify", []) if prof else [],
        "actions": actions,
    }
    if eos_discipline:
        policy = eos_discipline.describe(_ENGINE_ROOT)
        out["discipline"] = {key: value for key, value in policy.items() if key != "text"}
    # Windows cp1252 stdout crash fix (2026-09-12): ensure_ascii=True keeps
    # output encodable on non-UTF8 consoles; content unchanged semantically.
    print(json.dumps(out, ensure_ascii=True, indent=2))
    sys.exit(0)


if __name__ == "__main__":
    main()
