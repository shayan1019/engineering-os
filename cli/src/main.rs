//! EOS command line.
//!
//! Two kinds of command live here:
//!
//! * **Product commands** (open, workspace, hosts, install, uninstall, repair,
//!   update, rollback, doctor) are implemented in Rust because they are about
//!   *this machine*: which directories exist, which host is installed, which
//!   runtime to use, what PATH says.
//! * **Engineering commands** (skills, gate, promote, graph, scan, publish,
//!   agents, route, snapshot) are forwarded to the Python engine, which is the
//!   single authority for engineering decisions and is covered by self-tests.
//!
//! The CLI never decides whether work passed. It only locates things and
//! reports what happened, with the engine's exit code intact.

mod hosts;
mod activation;
mod install;
mod paths;
mod workspace;

use serde_json::json;
use std::env;
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode, Stdio};

const VERSION: &str = install::VERSION;

/// Print to standard output without ever panicking.
///
/// A GUI installer (NSIS) runs this binary with no console attached, and a
/// broken pipe is normal when another program reads our output. `println!`
/// panics in both cases, which would turn a *successful* install into a crash
/// in the installer's eyes. A product that other programs run has to report,
/// not die.
macro_rules! say {
    () => {{ let _ = writeln!(&mut std::io::stdout(),); }};
    ($($arg:tt)*) => {{ let _ = writeln!(&mut std::io::stdout(), $($arg)*); }};
}

/// The same contract for diagnostics on standard error.
macro_rules! warn {
    () => {{ let _ = writeln!(&mut std::io::stderr(),); }};
    ($($arg:tt)*) => {{ let _ = writeln!(&mut std::io::stderr(), $($arg)*); }};
}

struct Engine {
    root: PathBuf,
    tools: PathBuf,
    router: PathBuf,
    python: PathBuf,
    python_source: String,
}

fn load_engine() -> Result<Engine, String> {
    let root = paths::resolve_engine()?;
    let (python, python_source) = paths::resolve_python(&root)?;
    Ok(Engine {
        tools: root.join("tools"),
        router: root.join("router"),
        root,
        python,
        python_source,
    })
}

impl Engine {
    fn script(&self, name: &str, prefer_router: bool) -> PathBuf {
        let tools_hit = self.tools.join(name);
        let router_hit = self.router.join(name);
        if prefer_router && router_hit.is_file() {
            router_hit
        } else if tools_hit.is_file() {
            tools_hit
        } else {
            router_hit
        }
    }
}

/// The project tree an operation is about.
///
/// Order: an explicit selector, then the nearest ancestor carrying EOS project
/// identity, then the nearest ancestor that is a workspace control plane, then
/// the working directory. The engine's own location is never used: an installed
/// EOS must be able to operate on somebody else's project.
fn resolve_workspace(explicit: Option<&Path>) -> PathBuf {
    if let Some(p) = explicit {
        let p = fs::canonicalize(p).unwrap_or_else(|_| p.to_path_buf());
        return paths::clean(&p);
    }
    if let Some(v) = env::var_os("EOS_WORKSPACE") {
        let p = PathBuf::from(v);
        if p.is_dir() {
            let p = fs::canonicalize(&p).unwrap_or(p);
            return paths::clean(&p);
        }
    }
    let cwd = env::current_dir().unwrap_or_else(|_| PathBuf::from("."));
    let cwd = paths::clean(&fs::canonicalize(&cwd).unwrap_or(cwd));
    for ancestor in cwd.ancestors() {
        if workspace::project_config_path(ancestor).is_file() {
            return ancestor.to_path_buf();
        }
    }
    for ancestor in cwd.ancestors() {
        if paths::is_engine(&ancestor.join(".agents")) {
            return ancestor.to_path_buf();
        }
    }
    cwd
}

fn run_script(engine: &Engine, name: &str, prefer_router: bool, args: &[String], ws: &Path) -> i32 {
    let path = engine.script(name, prefer_router);
    if !path.is_file() {
        warn!("BLOCKED: engine script not found: {}", path.display());
        return 2;
    }
    match Command::new(&engine.python)
        .arg(&path)
        .args(args)
        .current_dir(ws)
        .env("EOS_WORKSPACE", ws)
        .env("EOS_HOME", paths::eos_home())
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .status()
    {
        Ok(status) => status.code().unwrap_or(1),
        Err(err) => {
            warn!("BLOCKED: cannot start {}: {err}", engine.python.display());
            2
        }
    }
}

fn capture(cmd: &mut Command) -> (i32, String, String) {
    match cmd.output() {
        Ok(out) => {
            let code = if out.status.success() {
                0
            } else if out.status.code().is_none() {
                2
            } else {
                out.status.code().unwrap_or(1)
            };
            (
                code,
                String::from_utf8_lossy(&out.stdout).to_string(),
                String::from_utf8_lossy(&out.stderr).to_string(),
            )
        }
        Err(err) => (2, String::new(), err.to_string()),
    }
}

// ------------------------------------------------------------- argument tools

struct Args {
    positionals: Vec<String>,
    flags: Vec<(String, Option<String>)>,
}

impl Args {
    fn parse(raw: &[String]) -> Args {
        let mut positionals = Vec::new();
        let mut flags: Vec<(String, Option<String>)> = Vec::new();
        let mut i = 0;
        while i < raw.len() {
            let arg = &raw[i];
            if let Some(rest) = arg.strip_prefix("--") {
                let (name, value) = match rest.split_once('=') {
                    Some((n, v)) => (n.to_string(), Some(v.to_string())),
                    None => (rest.to_string(), None),
                };
                if value.is_none()
                    && i + 1 < raw.len()
                    && !raw[i + 1].starts_with("--")
                {
                    flags.push((name, Some(raw[i + 1].clone())));
                    i += 2;
                    continue;
                }
                flags.push((name, value));
                i += 1;
            } else {
                positionals.push(arg.clone());
                i += 1;
            }
        }
        Args { positionals, flags }
    }

    fn has(&self, name: &str) -> bool {
        self.flags.iter().any(|(n, _)| n == name)
    }

    fn value(&self, name: &str) -> Option<String> {
        self.flags
            .iter()
            .find(|(n, _)| n == name)
            .and_then(|(_, v)| v.clone())
    }

    fn json(&self) -> bool {
        self.has("json")
    }
}

fn usage() {
    say!(
        "eos {VERSION} — Engineering OS

usage: eos <command> [options]

Product
  hook <script.py> [args...]           run one EOS hook script from the active engine (used by host hook files)
  open <path> [--host opencode|claude|codex|cursor|blackbox] [--no-integrate] [--print] [--json]
                                       integrate a project and start a host there
  workspace add <path> [--name N] | list [--json] | remove <id> | relocate <id> <path>
  workspace migrate [path] [--check] [--rollback [stamp]]   bring workspace mirrors to the active engine (backed up)
                                       project identity and relocation-safe registry
  hosts detect | doctor [--json]       which AI hosts exist and what they can really do
  nexus [--workspace PATH]             open the active Windows NEXUS desktop app
  install [--local <dir>] [--source D] [--version V] [--force] [--add-to-path] [--json]
                                       install program files; --local syncs a workspace
  uninstall [--purge-config] [--keep-versions]
  repair  [--source D] [--version V]
  update  [--source D] [--version V] [--force]
  rollback
  recover                                    resolve an incomplete version change
  trust status|approve|revoke                let a person approve workspace gate files
  doctor [--product] [--json]          core readiness, or product readiness
  version

Engineering (forwarded to the Python engine)
  skills discover | resolve | explain | doctor | verify <name> [--check C] | provenance <name>
  gate run --project P --suite S | gate verify --file F | gate list | gate show --file F
  promote ... | promote verify --file F
  graph report | fallback | invalidate
  scan [paths...] [--json]
  publish sync | verify | status
  agents install | status | uninstall | list [--json] | explain <name> [--prompt] | test | permissions [--json]
  orchestrators discover | doctor | test [--self-test] [--provider <id>] | run --provider <id> --plan <file> [--workspace DIR]
  route --task T
  snapshot create | verify | restore-test
  guardian scan | map | audit | verify | status

Environment: EOS_HOME (user data, default ~/.eos), EOS_WORKSPACE (project in scope),
EOS_ENGINE (engine directory), EOS_PYTHON (interpreter)."
    );
}

// ------------------------------------------------------------------ doctor

fn doctor_core(engine: &Engine, ws: &Path, as_json: bool) -> i32 {
    let mut checks: Vec<(String, String, String)> = Vec::new();
    let mut failures = 0usize;
    let mut warnings = 0usize;

    let (code, out, err) = capture(Command::new(&engine.python).arg("-c").arg(
        "import sys; print(sys.version.split()[0])",
    ));
    let python_detail = format!("{} ({})", out.trim(), engine.python_source);
    checks.push((
        if code == 0 { "PASS" } else { "FAIL" }.into(),
        "python".into(),
        if code == 0 { python_detail } else { err.trim().to_string() },
    ));
    if code != 0 {
        failures += 1;
    }

    for name in [
        "quality_gate.py",
        "promote.py",
        "skill_index.py",
        "graph_freshness.py",
        "agent_install.py",
        "_eos_paths.py",
    ] {
        let present = engine.tools.join(name).is_file();
        checks.push((
            if present { "PASS" } else { "FAIL" }.into(),
            format!("engine/{name}"),
            if present { "present".into() } else { "missing".into() },
        ));
        if !present {
            failures += 1;
        }
    }

    let baselines = engine.root.join("backups");
    let home_baselines = paths::eos_home().join("baselines");
    let has_baseline = [&baselines, &home_baselines].iter().any(|d| {
        fs::read_dir(d)
            .map(|rd| {
                rd.filter_map(|e| e.ok())
                    .any(|e| e.file_name().to_string_lossy().starts_with("baseline_"))
            })
            .unwrap_or(false)
    });
    checks.push((
        if has_baseline { "PASS" } else { "WARN" }.into(),
        "baseline".into(),
        if has_baseline {
            "snapshot present".into()
        } else {
            format!(
                "none in {} or {} — gates refuse to run without one",
                baselines.display(),
                home_baselines.display()
            )
        },
    ));
    if !has_baseline {
        warnings += 1;
    }

    // An installed engine is immutable: its index is generated per workspace under EOS_HOME.
    let packaged = engine.root.join("registry").join("SKILL_INDEX.json");
    let generated = paths::eos_home().join("state").join("skill-index");
    let index = if packaged.is_file() { packaged } else { generated };
    let has_index = index.is_file()
        || std::fs::read_dir(&index).map(|mut entries| entries.next().is_some()).unwrap_or(false);
    checks.push((
        if has_index { "PASS" } else { "WARN" }.into(),
        "skill index".into(),
        if has_index { index.display().to_string() } else { "not generated yet; run: eos skills discover".into() },
    ));
    if !has_index {
        warnings += 1;
    }

    let gates = engine.root.join("registry").join("GATES.json");
    let mut configured = 0usize;
    let mut declared = 0usize;
    if let Ok(text) = fs::read_to_string(&gates) {
        configured = text.matches("\"cmd\":").count();
        declared = text.matches("NOT_CONFIGURED").count();
    }
    checks.push((
        if configured > 0 { "PASS" } else { "FAIL" }.into(),
        "gate commands".into(),
        format!("{configured} executable command(s), {declared} suite(s) NOT_CONFIGURED"),
    ));
    if configured == 0 {
        failures += 1;
    }

    checks.push((
        "PASS".into(),
        "workspace".into(),
        ws.display().to_string(),
    ));

    if as_json {
        let verdict = if failures == 0 { "READY" } else { "NOT_READY" };
        let body = json!({
            "mode": "core",
            "verdict": verdict,
            "engine_root": engine.root.display().to_string(),
            "eos_home": paths::eos_home().display().to_string(),
            "workspace": ws.display().to_string(),
            "failures": failures,
            "warnings": warnings,
            "checks": checks.iter().map(|(s, n, d)| json!({"status": s, "check": n, "detail": d})).collect::<Vec<_>>(),
        });
        say!("{}", serde_json::to_string_pretty(&body).unwrap());
    } else {
        say!("EOS doctor (core) — engine {}", engine.root.display());
        for (status, name, detail) in &checks {
            say!("  {status:<4} {name:<20} {detail}");
        }
        say!(
            "\n{}: {} failure(s), {} warning(s)\nThis verdict covers the engineering core only. \
             Run `eos doctor --product` for install readiness.",
            if failures == 0 { "READY" } else { "NOT READY" },
            failures,
            warnings
        );
    }
    if failures == 0 {
        0
    } else {
        1
    }
}

fn doctor_product(engine: &Engine, ws: &Path, as_json: bool) -> i32 {
    let mut checks: Vec<(String, String, String)> = Vec::new();
    let mut failures = 0usize;
    let cfg = paths::load_config();

    // 1. installed and verified
    match cfg.active_version.clone() {
        Some(version) => match install::verify_install(&version) {
            Ok((ok, missing, changed)) => {
                let bad = missing.len() + changed.len();
                checks.push((
                    if bad == 0 { "PASS" } else { "FAIL" }.into(),
                    "installed version".into(),
                    format!("{version}: {ok} file(s) verified, {bad} problem(s)"),
                ));
                if bad > 0 {
                    failures += 1;
                }
            }
            Err(e) => {
                checks.push(("FAIL".into(), "installed version".into(), e));
                failures += 1;
            }
        },
        None => {
            checks.push((
                "FAIL".into(),
                "installed version".into(),
                "no version installed (run: eos install)".into(),
            ));
            failures += 1;
        }
    }

    // 2. runtime independent of the machine's Python
    let bundled = engine.python_source == "bundled";
    checks.push((
        if bundled { "PASS" } else { "FAIL" }.into(),
        "standalone runtime".into(),
        if bundled {
            format!("bundled interpreter: {}", engine.python.display())
        } else {
            format!(
                "using the machine's interpreter ({}) — a clean machine without Python cannot run this \
                 install; ship a packaged runtime",
                engine.python.display()
            )
        },
    ));
    if !bundled {
        failures += 1;
    }

    // 3. launcher on PATH
    let bin = paths::bin_dir();
    let on_path = env::var_os("PATH")
        .map(|p| {
            env::split_paths(&p).any(|d| {
                d.to_string_lossy()
                    .trim_end_matches('\\')
                    .eq_ignore_ascii_case(bin.to_string_lossy().trim_end_matches('\\'))
            })
        })
        .unwrap_or(false)
        || install::user_path_contains(&bin);
    checks.push((
        if on_path { "PASS" } else { "FAIL" }.into(),
        "launcher on PATH".into(),
        format!(
            "{} {}",
            bin.display(),
            if on_path {
                "is on PATH (persisted user PATH; a new shell picks it up)"
            } else {
                "is NOT on PATH"
            }
        ),
    ));
    if !on_path {
        failures += 1;
    }

    // 4. a real host, with a real adapter
    let detected = hosts::detect();
    let usable = detected.iter().find(|d| d.detected && d.caps.agents);
    match usable {
        Some(host) => checks.push((
            "PASS".into(),
            "host adapter".into(),
            format!("{} at {}", host.label, host.binary.clone().unwrap_or_default()),
        )),
        None => {
            checks.push((
                "FAIL".into(),
                "host adapter".into(),
                "no installed host declares agent support; the product cannot hand work to a runtime"
                    .into(),
            ));
            failures += 1;
        }
    }

    // 5. project identity exists somewhere
    let registry = workspace::load_registry();
    let with_identity = registry
        .workspaces
        .iter()
        .filter(|w| workspace::project_config_path(Path::new(&w.path)).is_file())
        .count();
    checks.push((
        if with_identity > 0 { "PASS" } else { "FAIL" }.into(),
        "project identity".into(),
        format!("{with_identity} registered project(s) with .eos/project.json"),
    ));
    if with_identity == 0 {
        failures += 1;
    }

    // 6. at least one real gate suite
    let gates = engine.root.join("registry").join("GATES.json");
    let mut configured = 0usize;
    if let Ok(text) = fs::read_to_string(&gates) {
        configured = text.matches("\"cmd\":").count();
    }
    checks.push((
        if configured > 0 { "PASS" } else { "FAIL" }.into(),
        "real gate suite".into(),
        format!("{configured} executable gate command(s) in GATES.json"),
    ));
    if configured == 0 {
        failures += 1;
    }

    // 7. the host integration is complete: the agent contracts and the
    //    activation plugin that makes EOS automatic in a native session.
    let dispatch = engine.root.join("tools").join("agent_dispatch_test.py");
    let plugin = engine.root.join("tools").join("plugin_install.py");
    if dispatch.is_file() {
        let out = Command::new(&engine.python)
            .arg(&dispatch)
            .current_dir(ws)
            .env("EOS_WORKSPACE", ws)
            .env("EOS_HOME", paths::eos_home())
            .output();
        match out {
            Ok(o) if o.status.success() => {
                let last = String::from_utf8_lossy(&o.stdout)
                    .lines()
                    .rev()
                    .find(|l| !l.trim().is_empty())
                    .unwrap_or("")
                    .trim()
                    .to_string();
                checks.push(("PASS".into(), "agent contracts".into(), last));
            }
            Ok(o) => {
                let last = String::from_utf8_lossy(&o.stdout)
                    .lines()
                    .rev()
                    .find(|l| !l.trim().is_empty())
                    .unwrap_or("the host did not accept the EOS agent contracts")
                    .trim()
                    .to_string();
                checks.push(("FAIL".into(), "agent contracts".into(), last));
                failures += 1;
            }
            Err(e) => {
                checks.push(("WARN".into(), "agent contracts".into(), format!("cannot verify: {e}")));
            }
        }
    }
    if plugin.is_file() {
        let global = env::var_os("OPENCODE_CONFIG_DIR").filter(|path| !path.is_empty())
            .map(PathBuf::from).unwrap_or_else(|| paths::home_dir().join(".config").join("opencode"));
        let workspace_config = ws.join(".opencode");
        let installed = [workspace_config.join("plugins"), workspace_config.join("plugin"),
                         global.join("plugins"), global.join("plugin")].into_iter()
            .filter(|dir| dir.join("eos-activation.js").is_file() || dir.join("eos-guard.js").is_file())
            .collect::<Vec<_>>();
        let plugin_source = engine.root.join("host-plugins").join("opencode");
        let current = installed.len() == 1 && ["eos-activation.js", "eos-guard.js"].iter().all(|name| {
            match (fs::read(installed[0].join(name)), fs::read(plugin_source.join(name))) {
                (Ok(actual), Ok(expected)) => actual == expected,
                _ => false,
            }
        });
        checks.push((
            if current { "PASS" } else { "WARN" }.into(),
            "activation plugin".into(),
            if current {
                format!("activation and guard match the engine in {}", installed[0].display())
            } else if installed.len() > 1 {
                "EOS plugins are present in more than one OpenCode plugin directory".into()
            } else {
                "activation and guard are missing or differ from the active engine".into()
            },
        ));
    }

    // 7b. a workspace mirror must not shadow the active engine: same version, same files
    {
        let manifest = ws.join(".agents").join(".eos-install.json");
        if manifest.is_file() {
            let mirror_version = fs::read_to_string(&manifest)
                .ok()
                .and_then(|text| serde_json::from_str::<serde_json::Value>(&text).ok())
                .and_then(|v| v.get("version").and_then(|x| x.as_str()).map(String::from));
            let active = cfg.active_version.clone().unwrap_or_default();
            let mut drift: Vec<String> = Vec::new();
            for (dir, mirror_dir) in [("tools", "tools"), ("router", "router")] {
                let engine_dir = engine.root.join(dir);
                let mirror_path = ws.join(".agents").join(mirror_dir);
                if let Ok(entries) = fs::read_dir(&engine_dir) {
                    for entry in entries.flatten() {
                        let name = entry.file_name();
                        let counterpart = mirror_path.join(&name);
                        if !counterpart.is_file() || !entry.path().is_file() {
                            continue;
                        }
                        match (fs::read(entry.path()), fs::read(&counterpart)) {
                            (Ok(a), Ok(b)) if a != b => {
                                drift.push(format!("{dir}/{}", name.to_string_lossy()))
                            }
                            _ => {}
                        }
                    }
                }
            }
            let version_ok = mirror_version.as_deref() == Some(active.as_str());
            if version_ok && drift.is_empty() {
                checks.push(("PASS".into(), "workspace mirror".into(),
                    format!("{} matches the active engine {active}", ws.join(".agents").display())));
            } else {
                failures += 1;
                let shown = drift.iter().take(5).cloned().collect::<Vec<_>>().join(", ");
                checks.push(("FAIL".into(), "workspace mirror".into(), format!(
                    "mirror is {} but the active engine is {active}; {} file(s) differ{}. Run: eos workspace migrate (backed up, keeps your skills and rules)",
                    mirror_version.unwrap_or_else(|| "unversioned".into()), drift.len(),
                    if shown.is_empty() { String::new() } else { format!(" ({shown})") })));
            }
        } else {
            checks.push(("PASS".into(), "workspace mirror".into(),
                "no workspace mirror; the active engine is the only EOS source".into()));
        }
    }

    // 8. install location is independent of user data
    let install_dir = cfg
        .versions
        .iter()
        .find(|v| Some(&v.version) == cfg.active_version.as_ref())
        .map(|v| PathBuf::from(&v.dir));
    let independent = install_dir
        .as_ref()
        .map(|d| {
            let s = d.to_string_lossy().to_lowercase();
            !s.starts_with(&ws.to_string_lossy().to_lowercase())
        })
        .unwrap_or(false);
    checks.push((
        if independent { "PASS" } else { "WARN" }.into(),
        "install/project separation".into(),
        match &install_dir {
            Some(d) => format!("install {} vs workspace {}", d.display(), ws.display()),
            None => "no install to compare".into(),
        },
    ));

    if as_json {
        let verdict = if failures == 0 { "PRODUCT_READY" } else { "NOT_PRODUCT_READY" };
        let body = json!({
            "mode": "product",
            "verdict": verdict,
            "failures": failures,
            "checks": checks.iter().map(|(s, n, d)| json!({"status": s, "check": n, "detail": d})).collect::<Vec<_>>(),
        });
        say!("{}", serde_json::to_string_pretty(&body).unwrap());
    } else {
        say!("EOS doctor (product) — installable-product readiness");
        for (status, name, detail) in &checks {
            say!("  {status:<4} {name:<26} {detail}");
        }
        say!(
            "\n{}: {} blocking item(s)",
            if failures == 0 { "PRODUCT READY" } else { "NOT PRODUCT READY" },
            failures
        );
    }
    if failures == 0 {
        0
    } else {
        1
    }
}

// -------------------------------------------------------------------- open

fn cmd_open(args: &Args, engine: &Engine) -> i32 {
    if args.has("help") || args.has("h") {
        say!("usage: eos open <path> [--host HOST] [--no-integrate] [--print] [--json]");
        return 0;
    }
    let target = match args.positionals.first() {
        Some(p) => resolve_workspace(Some(Path::new(p))),
        None => resolve_workspace(None),
    };
    if !target.is_dir() {
        warn!("BLOCKED: not a directory: {}", target.display());
        return 2;
    }
    let dry_run = args.has("print") || args.has("dry-run");
    let integrate = !args.has("no-integrate");

    let detected = hosts::detect();
    let host = match args.value("host") {
        Some(id) => match hosts::get(&id) {
            Some(h) => h,
            None => {
                warn!(
                    "BLOCKED: unknown host '{id}'. Known: {}",
                    hosts::HOSTS.iter().map(|h| h.id).collect::<Vec<_>>().join(", ")
                );
                return 2;
            }
        },
        None => {
            let pick = detected
                .iter()
                .filter(|d| d.detected)
                .filter_map(|d| hosts::get(&d.id))
                .next();
            match pick {
                Some(h) => h,
                None => {
                    warn!(
                        "BLOCKED: no supported host is installed. Install one of: {}",
                        hosts::HOSTS
                            .iter()
                            .map(|h| format!("{} ({})", h.label, h.binaries[0]))
                            .collect::<Vec<_>>()
                            .join(", ")
                    );
                    return 1;
                }
            }
        }
    };

    // project identity: written only where EOS owns the file (`<project>/.eos/`)
    let mut identity = workspace::read_project(&target);
    let mut identity_created = false;
    if identity.is_none() && integrate && !dry_run {
        match workspace::ensure(&target, None, VERSION) {
            Ok((cfg, created)) => {
                identity = Some(cfg);
                identity_created = created;
            }
            Err(e) => {
                warn!("BLOCKED: cannot establish project identity: {e}");
                return 1;
            }
        }
    }

    let integration = if integrate {
        hosts::integrate(&engine.root, &engine.python, &target, host, dry_run)
    } else {
        hosts::Integration {
            host: host.id.to_string(),
            status: "SKIPPED".into(),
            actions: Vec::new(),
            detail: "--no-integrate: no adapter files written".into(),
        }
    };

    if integrate && !dry_run && integration.status == "DONE" {
        let _ = workspace::bind_host(&target, host.id);
        // Registering is a convenience index, not the identity, so a failure
        // here must not fail the open.
        let _ = workspace::add(&target, None, VERSION);
    }

    let launch = hosts::launch_command(host, &target);
    let caps = serde_json::to_value((host.caps)()).unwrap_or(json!({}));

    if args.json() || args.has("print") {
        let body = json!({
            "host": host.id,
            "host_label": host.label,
            "cwd": target.display().to_string(),
            "project_id": identity.as_ref().map(|c| c.id.clone()),
            "project_name": identity.as_ref().map(|c| c.name.clone()),
            "identity_created": identity_created,
            "integration": integration,
            "capabilities": caps,
            "host_verification": host.verification,
            "launch": match &launch {
                Ok((bin, argv, cwd)) => json!({
                    "program": bin.display().to_string(),
                    "args": argv,
                    "cwd": cwd.display().to_string(),
                }),
                Err(e) => json!({"error": e}),
            },
        });
        say!("{}", serde_json::to_string_pretty(&body).unwrap());
        return 0;
    }

    say!("EOS open — {} in {}", host.label, target.display());
    say!("  project id : {}", identity.as_ref().map(|c| c.id.clone()).unwrap_or_else(|| "<unregistered>".into()));
    say!("  integration: {} — {}", integration.status, integration.detail);
    for action in &integration.actions {
        say!("    {:<8} {}  ({})", action.status, action.path, action.detail);
    }
    match launch {
        Ok((bin, mut argv, cwd)) => {
            if dry_run {
                say!("  would run  : {} {} (cwd {})", bin.display(), argv.join(" "), cwd.display());
                return 0;
            }
            say!("  launching  : {}", bin.display());
            let hook_file = if integrate && host.id == "claude" {
                match hosts::claude_session_hooks(&engine.root, &engine.python) {
                    Ok(Some(file)) => {
                        argv.extend(["--settings".into(), file.display().to_string()]);
                        Some(file)
                    }
                    Ok(None) => None,
                    Err(error) => {
                        warn!("EOS Claude session hooks unavailable: {error}");
                        None
                    }
                }
            } else {
                None
            };
            let result = hosts::spawn_host(&bin, &argv, &cwd);
            if let Some(file) = hook_file {
                let _ = fs::remove_file(file);
            }
            match result {
                Ok(status) => status.code().unwrap_or(0),
                Err(e) => {
                    warn!("BLOCKED: {e}");
                    1
                }
            }
        }
        Err(e) => {
            warn!("BLOCKED: {e}");
            1
        }
    }
}

// --------------------------------------------------------------- workspaces

fn cmd_workspace(args: &Args) -> i32 {
    let sub = args.positionals.first().map(String::as_str).unwrap_or("list");
    match sub {
        "add" => {
            let Some(path) = args.positionals.get(1) else {
                warn!("usage: eos workspace add <path> [--name N]");
                return 2;
            };
            match workspace::add(Path::new(path), args.value("name").as_deref(), VERSION) {
                Ok((entry, created)) => {
                    if args.json() {
                        say!("{}", serde_json::to_string_pretty(&json!({
                            "workspace": entry, "identity_created": created
                        })).unwrap());
                    } else {
                        say!("PASS: workspace {} ({})", entry.name, entry.path);
                        say!("  project id: {}", entry.project_id);
                        say!(
                            "  identity  : {}",
                            if created { "created .eos/project.json" } else { "already present" }
                        );
                    }
                    0
                }
                Err(e) => {
                    warn!("BLOCKED: {e}");
                    1
                }
            }
        }
        "migrate" => {
            // Bring workspace mirrors (program files only) to the active engine, with backup,
            // or put one back with --rollback [stamp]. Skills, rules and registry are never touched.
            let active = paths::load_config().active_version.unwrap_or_default();
            let engine = match paths::resolve_engine() {
                Ok(e) => e,
                Err(e) => {
                    warn!("BLOCKED: {e}");
                    return 1;
                }
            };
            // `--check C:\ws` makes the parser take the path as the flag's value.
            let path_arg = args.positionals.get(1).cloned()
                .or_else(|| if args.has("check") { args.value("check").filter(|v| !v.is_empty() && v != "true") } else { None })
                .or_else(|| if args.has("rollback") && args.value("rollback").map_or(false, |v| Path::new(&v).join(".agents").is_dir()) { args.value("rollback") } else { None });
            if path_arg.is_none() && (args.has("check") || args.has("rollback")) {
                warn!("BLOCKED: --check and --rollback need a workspace path: eos workspace migrate <path> --check");
                return 2;
            }
            if let Some(path) = path_arg.as_ref() {
                let target = Path::new(path).join(".agents");
                if args.has("rollback") {
                    let stamp = args.value("rollback").filter(|v| !v.is_empty() && v != "true");
                    return match install::rollback_local(&target, stamp.as_deref()) {
                        Ok(n) => {
                            say!("PASS: {n} file(s) restored in {}", target.display());
                            0
                        }
                        Err(e) => {
                            warn!("BLOCKED: {e}");
                            1
                        }
                    };
                }
                if args.has("check") {
                    let have = std::fs::read_to_string(target.join(".eos-install.json")).ok()
                        .and_then(|t| serde_json::from_str::<serde_json::Value>(&t).ok())
                        .and_then(|v| v.get("version").and_then(|x| x.as_str()).map(String::from));
                    say!("{}: mirror {} vs active {active}", target.display(), have.clone().unwrap_or_else(|| "none".into()));
                    return if have.as_deref() == Some(active.as_str()) { 0 } else { 1 };
                }
                return match install::install_local_scoped(&engine, &target, &active, true, install::PROGRAM_MAP) {
                    Ok(r) => {
                        say!("PASS: {} -> {active}: {} written, {} identical{}", target.display(), r.written, r.unchanged,
                            r.backup_dir.map(|d| format!(", backup {d}")).unwrap_or_default());
                        0
                    }
                    Err(e) => {
                        warn!("BLOCKED: {e}");
                        1
                    }
                };
            }
            let mut failed = 0;
            for o in install::migrate_registered_mirrors(&engine, &active) {
                match o.result {
                    Ok(r) => say!("PASS: {} {} -> {active}: {} written", o.workspace, o.from.unwrap_or_else(|| "unversioned".into()), r.written),
                    Err(e) => {
                        failed += 1;
                        warn!("BLOCKED: {}: {e}", o.workspace);
                    }
                }
            }
            if failed == 0 { 0 } else { 1 }
        }
        "list" => {
            let missing = workspace::mark_missing();
            let reg = workspace::load_registry();
            if args.json() {
                say!("{}", serde_json::to_string_pretty(&reg).unwrap());
            } else {
                say!(
                    "EOS workspaces — {} registered ({missing} missing), registry {}",
                    reg.workspaces.len(),
                    paths::workspaces_path().display()
                );
                for w in &reg.workspaces {
                    let identity = workspace::read_project(Path::new(&w.path));
                    say!(
                        "  {:<28} {:<10} {}{}",
                        w.name,
                        identity.map(|c| c.id[..8.min(c.id.len())].to_string()).unwrap_or_else(|| "<none>".into()),
                        w.path,
                        if w.missing { "  [MISSING]" } else { "" }
                    );
                }
            }
            0
        }
        "library" => {
            let Some(sel) = args.positionals.get(1) else {
                warn!("usage: eos workspace library <id|path> [--off]");
                return 2;
            };
            let on = !args.has("off");
            match workspace::set_library(sel, on) {
                Ok(entry) => {
                    say!(
                        "PASS: {} {} a skill library other projects may read ({})",
                        entry.name,
                        if on { "is now" } else { "is no longer" },
                        entry.path
                    );
                    0
                }
                Err(e) => {
                    warn!("BLOCKED: {e}");
                    1
                }
            }
        }
        "remove" => {
            let Some(sel) = args.positionals.get(1) else {
                warn!("usage: eos workspace remove <id|path>");
                return 2;
            };
            match workspace::remove(sel) {
                Ok(entry) => {
                    say!(
                        "PASS: removed {} from the registry ({})",
                        entry.name, entry.path
                    );
                    say!("  the project directory and its .eos/project.json were not touched");
                    0
                }
                Err(e) => {
                    warn!("BLOCKED: {e}");
                    1
                }
            }
        }
        "relocate" => {
            let (Some(id), Some(new_path)) = (args.positionals.get(1), args.positionals.get(2))
            else {
                warn!("usage: eos workspace relocate <id|old-path> <new-path>");
                return 2;
            };
            match workspace::relocate(id, Path::new(new_path)) {
                Ok((entry, cfg)) => {
                    if args.json() {
                        say!(
                            "{}",
                            serde_json::to_string_pretty(&json!({"workspace": entry, "project": cfg}))
                                .unwrap()
                        );
                    } else {
                        say!("PASS: workspace identity preserved across the move");
                        say!("  id         : {}", entry.project_id);
                        say!("  new path   : {}", entry.path);
                        say!("  identity   : .eos/project.json id {} unchanged", cfg.id);
                    }
                    0
                }
                Err(e) => {
                    warn!("BLOCKED: {e}");
                    1
                }
            }
        }
        other => {
            warn!("unknown workspace subcommand: {other}");
            warn!("usage: eos workspace add|list|remove|relocate|library");
            2
        }
    }
}

// -------------------------------------------------------------------- hosts

fn cmd_hosts(args: &Args) -> i32 {
    let sub = args.positionals.first().map(String::as_str).unwrap_or("detect");
    let detected = hosts::detect();
    match sub {
        "detect" | "doctor" => {
            if args.json() {
                let body = json!({
                    "hosts": detected,
                    "note": "capabilities are declared per host; a false value means EOS does not \
                             claim that interface for that host",
                });
                say!("{}", serde_json::to_string_pretty(&body).unwrap());
                return 0;
            }
            say!("EOS hosts — installed and declared capability");
            let mut supported = 0usize;
            for d in &detected {
                let binary = d.binary.clone().unwrap_or_else(|| "<not installed>".into());
                say!("\n  {} ({})  {}", d.label, d.id, binary);
                say!(
                    "    agents={} subagents={} permissions={} skills={} hooks={} mcp={} rules={}",
                    d.caps.agents,
                    d.caps.subagents,
                    d.caps.permission_enforcement,
                    d.caps.skills,
                    d.caps.hooks,
                    d.caps.mcp,
                    d.caps.rules
                );
                say!("    evidence: {}", d.verification);
                if d.detected && d.caps.agents {
                    supported += 1;
                }
            }
            say!("\n{supported} host(s) can receive delegated agent work");
            if sub == "doctor" && supported == 0 {
                say!("NOT READY: no host exposes an agent interface");
                return 1;
            }
            0
        }
        other => {
            warn!("unknown hosts subcommand: {other}");
            2
        }
    }
}

// ------------------------------------------------------------------ install

/// `eos skills resolve|explain "<task>"` is the ergonomic form of the engine's
/// `--task <text>`. The engine's own contract is untouched; only the product
/// surface accepts the shorter spelling, and an explicit `--task` always wins.
fn skills_argv(forwarded: &[String]) -> Vec<String> {
    let mut out: Vec<String> = Vec::with_capacity(forwarded.len() + 2);
    out.extend(forwarded.iter().cloned());
    let sub = forwarded.first().map(String::as_str).unwrap_or("");
    if !matches!(sub, "resolve" | "explain") {
        return out;
    }
    if out.iter().any(|a| a == "--task" || a.starts_with("--task=")) {
        return out;
    }
    if let Some(pos) = out.iter().skip(1).position(|a| !a.starts_with('-')) {
        out.insert(pos + 1, "--task".to_string());
    }
    out
}

/// Install the program files.
///
/// This command deliberately does not need an engine: installing the engine is
/// how a machine gets one in the first place. A CLI that refused to run
/// `eos install` because no engine was installed yet could never bootstrap a
/// fresh machine.
/// One installer at a time per user. The lock is an operating-system lock on `install.lock`: the kernel drops it
/// when the holder exits, crashes or is killed, so there is no stale lock to steal and no age to guess. The file
/// itself is never deleted, which removes the replace-and-delete races of a lock made from a file's existence.
struct InstallLock(fs::File);

impl InstallLock {
    fn acquire() -> Result<InstallLock, String> {
        let path = paths::eos_home().join("install.lock");
        if let Some(dir) = path.parent() {
            let _ = fs::create_dir_all(dir);
        }
        let mut file = fs::OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(&path)
            .map_err(|e| format!("could not open the install lock {}: {e}", path.display()))?;
        match file.try_lock() {
            Ok(()) => {
                let _ = file.set_len(0);
                let _ = writeln!(file, "pid {} command eos install", std::process::id());
                Ok(InstallLock(file))
            }
            Err(fs::TryLockError::WouldBlock) => Err(format!(
                "another eos install is running; retry when it finishes ({})",
                path.display()
            )),
            Err(fs::TryLockError::Error(e)) => Err(format!("could not take the install lock {}: {e}", path.display())),
        }
    }
}

impl Drop for InstallLock {
    fn drop(&mut self) {
        let _ = self.0.unlock();
    }
}

/// Commands that change the installed versions or config run under the installer's lock, so none of them can
/// interleave with an install or with `state_prune.py`.
fn locked(run: impl FnOnce() -> i32) -> i32 {
    match InstallLock::acquire() {
        Ok(_lock) => run(),
        Err(e) => {
            warn!("BLOCKED: {e}");
            1
        }
    }
}

fn cmd_install(args: &Args) -> i32 {
    let _lock = match InstallLock::acquire() {
        Ok(lock) => lock,
        Err(e) => {
            warn!("BLOCKED: {e}");
            return 1;
        }
    };
    cmd_install_locked(args)
}

fn cmd_install_locked(args: &Args) -> i32 {
    let version = args.value("version").unwrap_or_else(|| VERSION.to_string());
    let force = args.has("force");

    if let Some(target) = args.value("local") {
        // Canonical repository -> workspace control plane.
        let source = match args.value("source") {
            Some(s) => PathBuf::from(s),
            None => match install::resolve_source(None) {
                Ok(s) => s,
                Err(e) => {
                    warn!("BLOCKED: {e}");
                    return 1;
                }
            },
        };
        match install::install_local(&source, Path::new(&target), &version, force) {
            Ok(report) => {
                if args.json() {
                    say!("{}", serde_json::to_string_pretty(&report).unwrap());
                } else {
                    say!("PASS: local install into {}", report.target);
                    say!("  mode       : {} (in-place workspace layout)", report.runtime_mode);
                    say!("  written    : {} file(s), {} already identical", report.written, report.unchanged);
                    if let Some(dir) = &report.backup_dir {
                        say!("  backed up  : {} file(s) -> {}", report.backed_up.len(), dir);
                    }
                    say!("  manifest   : {}/.eos-install.json", report.target);
                }
                0
            }
            Err(e) => {
                warn!("BLOCKED: {e}");
                1
            }
        }
    } else {
        let source = match args.value("source") {
            Some(s) => PathBuf::from(s),
            None => match install::resolve_source(None) {
                Ok(s) => s,
                Err(e) => {
                    warn!("BLOCKED: {e}");
                    return 1;
                }
            },
        };
        match install::install(&source, &version, args.has("add-to-path"), force) {
            Ok(report) => {
                let mut log = vec![
                    "status: PASS".to_string(),
                    format!("version dir: {}", report.version_dir),
                    format!("engine: {} file(s), manifest {}", report.engine_files, report.engine_manifest_sha256),
                    format!("runtime: {}", report.runtime_mode),
                    format!("launcher: {}", report.bin),
                ];
                if let Some(entry) = &report.path_entry {
                    log.push(format!("PATH: {entry}"));
                } else {
                    log.push(format!("PATH: not modified ({})", paths::bin_dir().display()));
                }
                install::write_install_log(&version, &log);
                if args.json() {
                    say!("{}", serde_json::to_string_pretty(&report).unwrap());
                } else {
                    say!("PASS: installed eos {version}");
                    say!("  version dir: {}", report.version_dir);
                    say!("  engine     : {} file(s), manifest {}", report.engine_files, &report.engine_manifest_sha256[..16]);
                    say!("  runtime    : {}", report.runtime_mode);
                    say!("  launcher   : {}", report.bin);
                    if let Some(entry) = &report.path_entry {
                        say!("  PATH       : {entry}");
                    } else {
                        say!(
                            "  PATH       : not modified. Add {} to PATH, or re-run with --add-to-path",
                            paths::bin_dir().display()
                        );
                    }
                }
                0
            }
            Err(e) => {
                install::write_install_log(
                    &version,
                    &["status: BLOCKED".to_string(), format!("reason: {e}")],
                );
                warn!("BLOCKED: {e}");
                1
            }
        }
    }
}

fn cmd_uninstall(args: &Args) -> i32 {
    match install::uninstall(args.has("purge-config"), args.has("keep-versions")) {
        Ok(actions) => {
            if args.json() {
                say!("{}", serde_json::to_string_pretty(&json!({"actions": actions})).unwrap());
            } else {
                say!("PASS: eos uninstalled");
                for a in &actions {
                    say!("  - {a}");
                }
            }
            0
        }
        Err(e) => {
            warn!("BLOCKED: {e}");
            1
        }
    }
}

fn cmd_repair(args: &Args) -> i32 {
    let source = match args.value("source") {
        Some(s) => PathBuf::from(s),
        None => match install::resolve_source(None) {
            Ok(s) => s,
            Err(e) => {
                warn!("BLOCKED: {e}");
                return 1;
            }
        },
    };
    match install::repair(&source, args.value("version").as_deref()) {
        Ok((verified, restored, remaining)) => {
            say!("PASS: repair complete");
            say!("  verified files : {verified}");
            say!("  restored       : {restored}");
            say!("  still broken   : {remaining}");
            if remaining > 0 {
                warn!("BLOCKED: {remaining} file(s) could not be restored from {source:?}");
                return 1;
            }
            0
        }
        Err(e) => {
            warn!("BLOCKED: {e}");
            1
        }
    }
}

fn cmd_update(args: &Args) -> i32 {
    let version = args.value("version").unwrap_or_else(|| VERSION.to_string());
    let source = match args.value("source") {
        Some(s) => PathBuf::from(s),
        None => match install::resolve_source(None) {
            Ok(s) => s,
            Err(e) => {
                warn!("BLOCKED: {e}");
                return 1;
            }
        },
    };
    match install::update(&source, &version, args.has("force")) {
        Ok(report) => {
            say!("PASS: updated to {version} (previous kept for rollback)");
            say!("  version dir: {}", report.version_dir);
            say!("  engine     : {} file(s)", report.engine_files);
            0
        }
        Err(e) => {
            warn!("BLOCKED: {e}");
            1
        }
    }
}

fn cmd_recover() -> i32 {
    match install::recover() {
        Ok(true) => {
            say!("PASS: an incomplete version change was resolved");
            0
        }
        Ok(false) => {
            say!("PASS: nothing to recover");
            0
        }
        Err(e) => {
            warn!("BLOCKED: {e}");
            1
        }
    }
}

fn cmd_rollback() -> i32 {
    match install::rollback() {
        Ok(version) => {
            say!("PASS: rolled back to {version}");
            0
        }
        Err(e) => {
            warn!("BLOCKED: {e}");
            1
        }
    }
}

fn cmd_nexus(args: &Args) -> i32 {
    let launch = (|| -> Result<(), String> {
        if !cfg!(windows) {
            return Err("NEXUS desktop is currently packaged for Windows".into());
        }
        let home = args.value("eos-home").map(PathBuf::from).unwrap_or_else(paths::eos_home);
        if !home.is_absolute() || home.to_string_lossy().starts_with("\\\\") {
            return Err("NEXUS requires an absolute local EOS home".into());
        }
        if home.join("state/activation-txn.json").exists() {
            return Err("EOS version activation is incomplete".into());
        }
        let cfg: paths::Config = paths::read_json(&home.join("config.json"))?;
        let active = cfg.active_version.ok_or("EOS has no active installed version")?;
        if !paths::valid_version_name(&active) {
            return Err("the active EOS version has an invalid name".into());
        }
        let record = cfg.versions.iter().find(|v| v.version == active).ok_or("active version is missing")?;
        let prefix = home.join("versions").join(&active);
        let installed = fs::canonicalize(&prefix).map_err(|error| format!("cannot locate active version: {error}"))?;
        if fs::canonicalize(&record.dir).map_err(|error| format!("cannot locate install record: {error}"))? != installed {
            return Err("active EOS path is outside the versions directory".into());
        }
        let manifest: install::InstallManifest = paths::read_json(&prefix.join("install-manifest.json"))?;
        if manifest.version != active {
            return Err("NEXUS install manifest version mismatch".into());
        }
        let mut feed = String::new();
        for item in &manifest.entries {
            if let Some(rel) = item.rel.strip_prefix("engine/") {
                feed.push_str(&format!("{rel}:{}\n", item.sha256));
            }
        }
        if paths::sha256_bytes(feed.as_bytes()) != record.engine_manifest_sha256 {
            return Err("NEXUS engine manifest does not match the active version".into());
        }
        for rel in ["engine/nexus/desktop/EOS.Nexus.exe", "engine/nexus/observer.py", "engine/nexus/runtime.sha256"] {
            let entry = manifest.entries.iter().find(|item| item.rel == rel)
                .ok_or_else(|| format!("active EOS version does not package {rel}"))?;
            if paths::sha256_file(&prefix.join(rel))? != entry.sha256 {
                return Err(format!("NEXUS hash mismatch: {rel}"));
            }
        }
        let engine = prefix.join("engine");
        let observer = engine.join("nexus").join("observer.py");
        let exe = engine.join("nexus").join("desktop").join("EOS.Nexus.exe");
        let python = prefix.join("runtime/python/python.exe");
        let runtime_hash = fs::read_to_string(engine.join("nexus/runtime.sha256"))
            .map_err(|error| format!("cannot read the NEXUS interpreter hash: {error}"))?;
        if paths::sha256_file(&python)? != runtime_hash.trim() {
            return Err("NEXUS bundled interpreter hash mismatch".into());
        }
        if args.has("print") || args.json() {
            say!("{}", json!({"version": active, "program": exe, "python": python,
                              "observer": observer, "verified": true}));
            return Ok(());
        }
        let mut child = Command::new(exe);
        child.arg("--eos-home").arg(home).arg("--engine").arg(engine).arg("--observer").arg(observer)
             .arg("--python").arg(python).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
        if let Some(ws) = args.value("workspace") {
            child.arg("--workspace").arg(resolve_workspace(Some(Path::new(&ws))));
        }
        if args.has("auto") {
            let session = args.value("session").ok_or("automatic NEXUS open requires a session")?;
            let host = args.value("host").ok_or("automatic NEXUS open requires a host")?;
            child.args(["--auto", "--session", &session, "--host", &host]);
        }
        if args.has("startup") {
            child.arg("--startup");
        }
        child.spawn().map_err(|error| format!("cannot start NEXUS: {error}"))?;
        Ok(())
    })();
    if let Err(error) = launch {
        warn!("BLOCKED: {error}");
        return 1;
    }
    0
}

/// Engine scripts a host hook may run through the stable launcher.
const HOOK_SCRIPTS: &[&str] = &["host_guard.py", "eos_host_hooks.py", "nexus_event.py", "claude_route_hook.py"];

/// `eos hook <script.py> [args...]`: run one allow-listed hook script from the ACTIVE engine.
///
/// Host hook files name this launcher instead of a version directory, so a version change never
/// changes the hook text (hosts such as Codex keep per-hook trust keyed by that text). stdin,
/// stdout, stderr and the exit code pass straight through; cwd is the host's.
fn cmd_hook(raw: &[String]) -> i32 {
    let Some(name) = raw.first() else {
        warn!("BLOCKED: usage: eos hook <script.py> [args...]");
        return 2;
    };
    if !HOOK_SCRIPTS.contains(&name.as_str()) {
        warn!("BLOCKED: {name} is not an EOS hook script");
        return 2;
    }
    // Exit 2 means "block" to Claude Code and Codex. That is right for the write guard (fail closed) and
    // wrong for prompt context and telemetry hooks: a damaged engine must not stop the user's prompt.
    let failure = hook_failure_code(name);
    let (root, python) = match paths::resolve_hook_engine() {
        Ok(pair) => pair,
        Err(msg) => {
            warn!("{}: {msg}", if failure == 2 { "BLOCKED" } else { "EOS hook skipped" });
            return failure;
        }
    };
    let path = root.join("tools").join(name);
    if !path.is_file() {
        warn!("{}: engine script not found: {}", if failure == 2 { "BLOCKED" } else { "EOS hook skipped" }, path.display());
        return failure;
    }
    match Command::new(&python)
        .arg("-B")
        .arg(&path)
        .args(&raw[1..])
        .env_remove("EOS_ENGINE")
        .env_remove("EOS_PYTHON")
        .env("EOS_HOME", paths::eos_home())
        .env("PYTHONDONTWRITEBYTECODE", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .status()
    {
        Ok(status) => status.code().unwrap_or(failure),
        Err(err) => {
            warn!("{}: cannot start {}: {err}", if failure == 2 { "BLOCKED" } else { "EOS hook skipped" }, python.display());
            failure
        }
    }
}

/// What a hook reports when the launcher itself cannot run the script.
fn hook_failure_code(script: &str) -> i32 {
    if script == "host_guard.py" { 2 } else { 0 }
}

fn main() -> ExitCode {
    let raw: Vec<String> = env::args().skip(1).collect();
    if raw.is_empty() || raw[0] == "help" || raw[0] == "--help" || raw[0] == "-h" {
        usage();
        return ExitCode::SUCCESS;
    }
    if raw[0] == "version" || raw[0] == "--version" || raw[0] == "-v" {
        // The build version and the active installed version can differ after
        // an update or a rollback; reporting only one of them would hide which
        // product is actually answering.
        match paths::load_config().active_version {
            Some(active) if active != VERSION => say!("eos {VERSION} (active: {active})"),
            _ => say!("eos {VERSION}"),
        }
        return ExitCode::SUCCESS;
    }

    let args = Args::parse(&raw[1..]);
    let command = raw[0].as_str();
    // Engine commands are forwarded verbatim: re-serialising parsed flags would
    // silently drop them.
    let forwarded: Vec<String> = raw[1..].to_vec();

    let code = match command {
        "workspace" => cmd_workspace(&args),
        "hosts" => cmd_hosts(&args),
        "nexus" => cmd_nexus(&args),
        "uninstall" => locked(|| cmd_uninstall(&args)),
        "repair" => locked(|| cmd_repair(&args)),
        "update" => locked(|| cmd_update(&args)),
        "rollback" => locked(cmd_rollback),
        "recover" => locked(cmd_recover),
        // Install runs before the engine is required: a machine with no engine
        // is exactly the machine that has to be able to install one.
        "install" => cmd_install(&args),
        "hook" => cmd_hook(&forwarded),
        _ => {
            let engine = match load_engine() {
                Ok(e) => e,
                Err(msg) => {
                    warn!("BLOCKED: {msg}");
                    return ExitCode::from(2);
                }
            };
            let ws = resolve_workspace(args.value("root").map(PathBuf::from).as_deref());
            match command {
                "doctor" => {
                    if args.has("product") {
                        doctor_product(&engine, &ws, args.json())
                    } else {
                        doctor_core(&engine, &ws, args.json())
                    }
                }
                "open" => cmd_open(&args, &engine),
                "activate" => {
                    // The activation context for a host session: project, rules,
                    // relevant skills, the smallest competent specialist set and
                    // the gate that will judge the result. This is what a host
                    // plugin injects, so the user never has to pick a mode or an
                    // orchestrator by hand.
                    if forwarded.iter().any(|a| a == "--task" || a.starts_with("--task=")) {
                        run_script(&engine, "eos_activate.py", false, &forwarded, &ws)
                    } else {
                        warn!("usage: eos activate --task \"<task>\" [--project <id>] [--json]");
                        2
                    }
                }
                "skills" => match forwarded.first().map(String::as_str) {
                    Some(cmd @ ("discover" | "doctor" | "resolve" | "explain" | "verify" | "provenance")) => {
                        let _ = cmd;
                        let argv = skills_argv(&forwarded);
                        run_script(&engine, "skill_index.py", false, &argv, &ws)
                    }
                    Some("used" | "skipped") => run_script(&engine, "skill_usage.py", false, &forwarded, &ws),
                    _ => {
                        warn!("usage: eos skills discover|resolve|explain|doctor|verify|provenance|used|skipped");
                        2
                    }
                },
                "gate" => match forwarded.first().map(String::as_str) {
                    Some(cmd @ ("run" | "verify" | "list" | "show")) => {
                        let _ = cmd;
                        run_script(&engine, "quality_gate.py", false, &forwarded, &ws)
                    }
                    _ => {
                        warn!("usage: eos gate run|verify|list|show");
                        2
                    }
                },
                "promote" => match forwarded.first().map(String::as_str) {
                    Some("verify") => run_script(&engine, "promote.py", false, &forwarded, &ws),
                    _ => {
                        let mut argv = vec!["promote".to_string()];
                        argv.extend(forwarded.iter().cloned());
                        run_script(&engine, "promote.py", false, &argv, &ws)
                    }
                },
                "graph" => match forwarded.first().map(String::as_str) {
                    Some(cmd @ ("report" | "fallback" | "invalidate")) => {
                        let _ = cmd;
                        run_script(&engine, "graph_freshness.py", false, &forwarded, &ws)
                    }
                    _ => {
                        warn!("usage: eos graph report|fallback|invalidate");
                        2
                    }
                },
                "scan" => run_script(&engine, "secret_scan.py", false, &forwarded, &ws),
                "publish" => match forwarded.first().map(String::as_str) {
                    Some(cmd @ ("sync" | "verify" | "status")) => {
                        let _ = cmd;
                        run_script(&engine, "publish.py", false, &forwarded, &ws)
                    }
                    _ => {
                        warn!("usage: eos publish sync|verify|status");
                        2
                    }
                },
                "agents" => match forwarded.first().map(String::as_str) {
                    Some("install") => run_script(&engine, "agent_install.py", false, &forwarded, &ws),
                    Some("status") => run_script(&engine, "agent_install.py", false, &["status".to_string()], &ws),
                    Some("uninstall") => run_script(&engine, "agent_install.py", false, &forwarded, &ws),
                    Some(cmd @ ("list" | "explain")) => {
                        let _ = cmd;
                        run_script(&engine, "agent_install.py", false, &forwarded, &ws)
                    }
                    // `test` and `verify` are the same proof: the live runtime's
                    // view of every agent, not the files EOS wrote.
                    Some("test") | Some("verify") => {
                        run_script(&engine, "agent_dispatch_test.py", false, &forwarded[1..], &ws)
                    }
                    Some("permissions") => {
                        let mut argv = vec!["check-contracts".to_string()];
                        argv.extend(forwarded.iter().skip(1).cloned());
                        run_script(&engine, "runtime_permissions.py", false, &argv, &ws)
                    }
                    _ => {
                        warn!("usage: eos agents install|status|uninstall|list|explain|test|verify|permissions");
                        2
                    }
                },
                "orchestrators" => match forwarded.first().map(String::as_str) {
                    Some(cmd @ ("discover" | "doctor" | "test")) => {
                        let _ = cmd;
                        run_script(&engine, "orchestrator_registry.py", false, &forwarded, &ws)
                    }
                    Some("run") => {
                        run_script(&engine, "orchestrator_runtime.py", false, &forwarded, &ws)
                    }
                    _ => {
                        warn!("usage: eos orchestrators discover|doctor|test [--self-test] [--provider <id>] | run --provider <id> --plan <file> [--workspace DIR]");
                        2
                    }
                },
                "route" => run_script(&engine, "route_task.py", true, &forwarded, &ws),
                "trust" => match forwarded.first().map(String::as_str) {
                    Some("status" | "approve" | "revoke") => {
                        run_script(&engine, "workspace_trust.py", false, &forwarded, &ws)
                    }
                    _ => {
                        warn!("usage: eos trust status|approve|revoke [--workspace DIR] [--dev-engine]");
                        2
                    }
                },
                "snapshot" => match forwarded.first().map(String::as_str) {
                    Some(cmd @ ("create" | "verify" | "restore-test" | "restore")) => {
                        let _ = cmd;
                        run_script(&engine, "snapshot.py", false, &forwarded, &ws)
                    }
                    _ => {
                        warn!("usage: eos snapshot create|verify|restore-test|restore");
                        2
                    }
                },
                "guardian" => match forwarded.first().map(String::as_str) {
                    Some(cmd @ ("scan" | "map" | "audit" | "verify" | "status")) => {
                        let _ = cmd;
                        run_script(&engine, "guardian.py", false, &forwarded, &ws)
                    }
                    _ => {
                        warn!("usage: eos guardian scan|map|audit|verify|status");
                        2
                    }
                },
                other => {
                    warn!("unknown command: {other}");
                    usage();
                    2
                }
            }
        }
    };

    ExitCode::from(u8::try_from(code.clamp(0, 255)).unwrap_or(1))
}

#[cfg(test)]
mod hook_tests {
    use super::*;

    #[test]
    fn only_the_write_guard_fails_closed() {
        assert_eq!(hook_failure_code("host_guard.py"), 2);
        for name in ["eos_host_hooks.py", "nexus_event.py", "claude_route_hook.py"] {
            assert_eq!(hook_failure_code(name), 0, "{name} must not block the host when the engine is damaged");
        }
    }

    #[test]
    fn unknown_scripts_and_missing_arguments_are_refused() {
        assert_eq!(cmd_hook(&[]), 2);
        assert_eq!(cmd_hook(&["../evil.py".to_string()]), 2);
        assert_eq!(cmd_hook(&["host_guard.py/../x".to_string()]), 2);
        assert_eq!(cmd_hook(&["evil.py".to_string()]), 2);
    }

    #[test]
    fn the_allow_list_matches_the_python_side() {
        let python = include_str!("../../engine/tools/hook_repin.py");
        for name in HOOK_SCRIPTS {
            assert!(python.contains(&format!("\"{name}\"")), "{name} missing from hook_repin.HOOK_SCRIPTS");
        }
    }
}
