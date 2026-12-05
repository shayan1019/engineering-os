//! Installation, versioning, repair and rollback.
//!
//! Layout produced on disk (documented in README):
//!
//! ```text
//! %EOS_HOME%/                      user data, never inside a project
//!   bin/eos.exe                    the active launcher on PATH
//!   config.json                    active version, PATH ownership flag
//!   versions/<version>/
//!     eos.exe
//!     engine/**                    Python engineering core (hashed)
//!     runtime/python/**            bundled interpreter, when packaged
//!     install-manifest.json        per-file SHA-256 + manifest hash
//!   inactive/<version>/            parked versions (see activation.rs)
//!   evidence/**                    gate + promotion records, per project id
//!   state/**                       caches (skill index, logs)
//! ```
//!
//! Uninstall removes files that appear in an install manifest, and nothing else.
//! That is the safety property: it cannot delete a user project.

use crate::activation;
use crate::paths;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct ManifestEntry {
    pub rel: String,
    pub sha256: String,
    pub size: u64,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct InstallManifest {
    pub schema: u32,
    pub version: String,
    pub installed_at: String,
    pub runtime_mode: String,
    pub engine_root_rel: String,
    pub entries: Vec<ManifestEntry>,
    pub manifest_sha256: String,
}

/// `at_root` distinguishes EOS's own user data from a skill's own documents.
///
/// `<engine>/evidence` is gate output and must never ship. A skill package's
/// `skills/<name>/evidence/` is part of the skill: fable-5-1 links three files
/// there, and a name-only rule silently installed a skill with broken links.
fn skip(name: &str, at_root: bool) -> bool {
    (at_root && matches!(name, "evidence" | "backups"))
        || matches!(
            name,
            "__pycache__" | ".git" | "target" | "node_modules" | ".DS_Store"
        ) || name.ends_with(".pyc")
        || name.ends_with(".db")
        || name.ends_with(".log")
        || name.ends_with(".tmp")
        // Generated per workspace by `eos skills discover`; copying one
        // workspace's index over another's would record wrong paths.
        || name == "SKILL_INDEX.json"
        || name == "SKILL_CATALOG.json"
}

fn collect(dir: &Path, base: &Path, out: &mut Vec<PathBuf>, at_root: bool) -> Result<(), String> {
    let rd = fs::read_dir(dir).map_err(|e| format!("cannot read {}: {e}", dir.display()))?;
    for entry in rd.flatten() {
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        if skip(&name, at_root) {
            continue;
        }
        if path.is_dir() {
            collect(&path, base, out, false)?;
        } else if path.is_file() {
            let rel = path
                .strip_prefix(base)
                .map_err(|_| "path escaped base".to_string())?
                .to_string_lossy()
                .replace('\\', "/");
            out.push(PathBuf::from(rel));
        }
    }
    Ok(())
}

pub fn hash_relative(base: &Path) -> Result<(Vec<ManifestEntry>, String), String> {
    let mut rels = Vec::new();
    collect(base, base, &mut rels, true)?;
    rels.sort();
    let mut entries = Vec::new();
    let mut feed = String::new();
    for rel in rels {
        let full = base.join(&rel);
        let hash = paths::sha256_file(&full)?;
        let size = fs::metadata(&full).map(|m| m.len()).unwrap_or(0);
        let rel_s = rel.to_string_lossy().replace('\\', "/");
        feed.push_str(&format!("{rel_s}:{hash}\n"));
        entries.push(ManifestEntry {
            rel: rel_s,
            sha256: hash,
            size,
        });
    }
    Ok((entries, paths::sha256_bytes(feed.as_bytes())))
}

fn copy_tree(src: &Path, dst: &Path, at_root: bool) -> Result<usize, String> {
    fs::create_dir_all(dst).map_err(|e| format!("cannot create {}: {e}", dst.display()))?;
    let mut n = 0usize;
    for entry in fs::read_dir(src)
        .map_err(|e| format!("cannot read {}: {e}", src.display()))?
        .flatten()
    {
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        if skip(&name, at_root) {
            continue;
        }
        let target = dst.join(entry.file_name());
        if path.is_dir() {
            n += copy_tree(&path, &target, false)?;
        } else {
            fs::copy(&path, &target)
                .map_err(|e| format!("cannot copy {} -> {}: {e}", path.display(), target.display()))?;
            n += 1;
        }
    }
    Ok(n)
}

/// Where does an install get its program files from?
///
/// Order: explicit `--source`, then an installation staged next to this binary
/// (`../` for a `cli/target/release` dev build, or the release staging folder),
/// then the directory this binary sits in.
pub fn resolve_source(explicit: Option<&Path>) -> Result<PathBuf, String> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Some(p) = explicit {
        candidates.push(p.to_path_buf());
    }
    let exe = paths::exe_dir();
    candidates.push(exe.clone());
    candidates.push(exe.join("..").to_path_buf());
    candidates.push(exe.join("..").join("..").to_path_buf());
    candidates.push(exe.join("..").join("..").join("..").to_path_buf());
    let mut last_err = String::new();
    for cand in &candidates {
        let engine = if cand.join("engine").join("tools").join("quality_gate.py").is_file() {
            cand.join("engine")
        } else if paths::is_engine(cand) {
            cand.clone()
        } else {
            last_err = format!("no engine under {}", cand.display());
            continue;
        };
        let root = engine.parent().unwrap_or(Path::new(".")).to_path_buf();
        return Ok(root);
    }
    Err(format!(
        "cannot find installable program files. Pass --source <repo-or-release-dir>. \
         Last attempt: {last_err}"
    ))
}

#[derive(Serialize, Clone, Debug)]
pub struct InstallReport {
    pub version: String,
    pub version_dir: String,
    pub runtime_mode: String,
    pub engine_files: usize,
    pub engine_manifest_sha256: String,
    pub bin: String,
    pub path_entry: Option<String>,
    pub switched_from: Option<String>,
    pub total_bytes: u64,
}

/// Install program files into a version directory and activate them.
/// Durable record of an install attempt.
///
/// The NSIS installer runs the CLI without a console, so this file is the only
/// evidence a user can read after a failed install. It is written for success
/// as well: "it worked" is a claim that should be checkable later.
pub fn write_install_log(version: &str, lines: &[String]) -> Option<PathBuf> {
    let dir = paths::eos_home().join("state");
    if fs::create_dir_all(&dir).is_err() {
        return None;
    }
    let path = dir.join(format!("install-{version}.log"));
    let mut body = String::new();
    body.push_str(&format!("eos install {version}\n"));
    body.push_str(&format!("at {}\n", paths::now_iso()));
    for line in lines {
        body.push_str(line);
        body.push('\n');
    }
    let _ = fs::write(&path, body);
    Some(path)
}

pub fn install(
    source: &Path,
    version: &str,
    add_to_path: bool,
    force: bool,
) -> Result<InstallReport, String> {
    if !activation::valid_version(version) || !paths::valid_version_name(version) || version.ends_with('.') {
        return Err(format!("invalid version name: {version}"));
    }
    let (guard, _) = activation::begin()?;
    let cfg = activation::strict_config()?;
    let final_dir = paths::versions_dir().join(version);
    for existing in [final_dir.clone(), activation::inactive_dir().join(version)] {
        if !existing.exists() {
            continue;
        }
        if !force {
            return Err(format!(
                "version {version} is already installed at {}. Use --force to reinstall.",
                existing.display()
            ));
        }
        let source_root = fs::canonicalize(source).map_err(|error| error.to_string())?;
        let target_root = fs::canonicalize(&existing).map_err(|error| error.to_string())?;
        if source_root.starts_with(&target_root) {
            return Err("reinstallation needs a source outside the target version".into());
        }
    }
    // Built out of sight: a directory under `versions/` is visible to guards up
    // to 1.0.2 the moment it exists, long before it is complete.
    let version_dir = paths::eos_home().join("staging").join(version);
    if version_dir.exists() {
        fs::remove_dir_all(&version_dir)
            .map_err(|e| format!("cannot clear {}: {e}", version_dir.display()))?;
    }
    fs::create_dir_all(&version_dir)
        .map_err(|e| format!("cannot create {}: {e}", version_dir.display()))?;
    let outcome = build_and_activate(source, version, add_to_path, &version_dir, &final_dir, cfg, &guard);
    if !paths::eos_home().join("state").join("activation-txn.json").exists() {
        let _ = fs::remove_dir_all(&version_dir);
        let _ = fs::remove_dir(paths::eos_home().join("staging"));
    }
    outcome
}

/// True when installing from `runtime_src` would replace a bundled active version with a system-Python one.
pub fn would_drop_bundled_runtime(active_dir: Option<&Path>, runtime_src: &Path) -> bool {
    let has = |base: &Path| {
        let python = base.join("python");
        python.join("python.exe").is_file() || python.join("bin").join("python3").is_file()
    };
    active_dir.map_or(false, |dir| has(&dir.join("runtime"))) && !has(runtime_src)
}

fn build_and_activate(
    source: &Path,
    version: &str,
    add_to_path: bool,
    version_dir: &Path,
    final_dir: &Path,
    mut cfg: paths::Config,
    guard: &activation::Guard,
) -> Result<InstallReport, String> {
    let engine_src = if source.join("engine").is_dir() {
        source.join("engine")
    } else {
        source.to_path_buf()
    };
    if !paths::is_engine(&engine_src) {
        return Err(format!("source {} does not contain an EOS engine", engine_src.display()));
    }
    let staged_nexus = source.join("nexus");
    let embedded_nexus = engine_src.join("nexus");
    let nexus_src = if staged_nexus.join("desktop/EOS.Nexus.exe").is_file() {
        Some(staged_nexus)
    } else if embedded_nexus.is_dir() {
        Some(embedded_nexus)
    } else {
        None
    };
    let runtime_src = source.join("runtime");
    // A version without the bundled interpreter makes every guarded hook fail closed (host_guard has no
    // interpreter to run), which locks the host's own tools. Never replace a bundled version with one.
    let active_dir = cfg
        .active_version
        .as_ref()
        .and_then(|active| cfg.versions.iter().find(|v| &v.version == active))
        .map(|record| PathBuf::from(&record.dir));
    if would_drop_bundled_runtime(active_dir.as_deref(), &runtime_src) {
        return Err(format!(
            "source {} has no runtime/python but the active version is bundled; installing it would lock every guarded host tool. Stage the engine, NEXUS and runtime (installer/build.ps1) and install from that stage",
            source.display()
        ));
    }
    let runtime_hash = if let Some(nexus) = nexus_src.as_ref().filter(|_| cfg!(windows)) {
        if !nexus.join("desktop/EOS.Nexus.exe").is_file() || !nexus.join("observer.py").is_file() {
            return Err("NEXUS payload is incomplete".into());
        }
        Some(paths::sha256_file(&runtime_src.join("python/python.exe"))?)
    } else {
        None
    };

    // 1. the CLI binary itself, so the version is self-contained
    let me = std::env::current_exe().map_err(|e| format!("cannot locate own binary: {e}"))?;
    let dest_exe = version_dir.join(if cfg!(windows) { "eos.exe" } else { "eos" });
    fs::copy(&me, &dest_exe).map_err(|e| format!("cannot copy CLI: {e}"))?;

    // 2. engine
    let engine_dst = version_dir.join("engine");
    copy_tree(&engine_src, &engine_dst, true)?;

    // 3. optional bundled runtime
    let runtime_mode = if runtime_src.join("python").is_dir() {
        copy_tree(&runtime_src, &version_dir.join("runtime"), true)?;
        "bundled".to_string()
    } else {
        "system".to_string()
    };

    if let Some(nexus_src) = nexus_src.as_ref().filter(|_| cfg!(windows)) {
        let nexus_dst = engine_dst.join("nexus");
        let desktop = nexus_dst.join("desktop");
        fs::create_dir_all(&desktop).map_err(|error| format!("cannot stage NEXUS: {error}"))?;
        fs::copy(nexus_src.join("desktop/EOS.Nexus.exe"), desktop.join("EOS.Nexus.exe"))
            .map_err(|error| format!("cannot copy NEXUS: {error}"))?;
        fs::copy(nexus_src.join("observer.py"), nexus_dst.join("observer.py"))
            .map_err(|error| format!("cannot copy NEXUS observer: {error}"))?;
        let runtime_hash = runtime_hash.as_ref().ok_or("missing bundled NEXUS interpreter")?;
        fs::write(nexus_dst.join("runtime.sha256"), format!("{runtime_hash}\n"))
            .map_err(|error| format!("cannot seal the NEXUS interpreter: {error}"))?;
    }

    // 4. manifest
    let (engine_entries, engine_manifest_sha256) = hash_relative(&engine_dst)?;
    let (file_entries, _) = hash_relative(&version_dir)?;
    let mut entries = file_entries;
    let total_bytes = entries.iter().map(|e| e.size).sum();
    let mut manifest = InstallManifest {
        schema: paths::SCHEMA,
        version: version.to_string(),
        installed_at: paths::now_iso(),
        runtime_mode: runtime_mode.clone(),
        engine_root_rel: "engine".into(),
        entries: std::mem::take(&mut entries),
        manifest_sha256: String::new(),
    };
    let feed: String = manifest
        .entries
        .iter()
        .map(|e| format!("{}:{}\n", e.rel, e.sha256))
        .collect();
    manifest.manifest_sha256 = paths::sha256_bytes(feed.as_bytes());
    paths::write_json(&version_dir.join("install-manifest.json"), &manifest)?;

    // 5. activate, as one transaction (see activation.rs)
    let previous = cfg.active_version.clone();
    // Re-installing the version that is already active is not a rollback
    // target. The recorded previous version is kept, otherwise a repair of the
    // active version would silently destroy the way back.
    let previous = match previous {
        Some(p) if p == version => cfg.previous_version.clone(),
        other => other,
    };
    cfg.versions.retain(|v| v.version != version);
    cfg.versions.push(paths::VersionRecord {
        version: version.to_string(),
        dir: final_dir.display().to_string(),
        installed_at: paths::now_iso(),
        engine_files: engine_entries.len(),
        engine_manifest_sha256: engine_manifest_sha256.clone(),
        runtime_mode: runtime_mode.clone(),
    });
    cfg.previous_version = previous.clone();
    let mut path_entry = cfg.path_entry.clone().filter(|_| cfg.path_entry_added);
    let mut path_added = false;
    if add_to_path {
        let had = cfg.path_entry_added;
        path_entry = Some(add_path_entry()?);
        path_added = !had;
        cfg.path_entry_added = true;
        cfg.path_entry = path_entry.clone();
    }
    if let Err(e) = activation::activate(guard, cfg, version, Some(version_dir)) {
        if path_added {
            let _ = remove_path_entry();
        }
        return Err(e);
    }
    // A gate refuses to run without a baseline, and the installed engine is the
    // thing that must not drift. Record its manifest as a baseline so
    // `eos gate run` works on a machine that has no workspace at all.
    write_engine_baseline(final_dir, version, &engine_entries)
        .map_err(|e| format!("version {version} is active and verified, but its gate baseline failed: {e}"))?;
    repin_hooks(final_dir, version);
    for outcome in migrate_registered_mirrors(&final_dir.join("engine"), version) {
        match &outcome.result {
            Ok(r) if r.written == 0 => {}
            Ok(r) => eprintln!("mirror: {} {} -> {version} ({} file(s), backup {})", outcome.workspace,
                outcome.from.clone().unwrap_or_else(|| "unversioned".into()), r.written,
                r.backup_dir.clone().unwrap_or_else(|| "none".into())),
            Err(e) => eprintln!("mirror: {} left unchanged ({e})", outcome.workspace),
        }
    }
    Ok(InstallReport {
        version: version.to_string(),
        version_dir: final_dir.display().to_string(),
        runtime_mode,
        engine_files: engine_entries.len(),
        engine_manifest_sha256,
        bin: activation::launcher_path().display().to_string(),
        path_entry,
        switched_from: previous,
        total_bytes,
    })
}

/// Move EOS-owned host hook commands (user and registered workspaces) to the version that was
/// just activated. Best effort and idempotent: a failure is reported and never fails the install,
/// because the previous pin still runs a complete engine.
fn repin_hooks(version_dir: &Path, version: &str) {
    let python = if cfg!(windows) {
        version_dir.join("runtime").join("python").join("python.exe")
    } else {
        version_dir.join("runtime").join("python").join("bin").join("python3")
    };
    let script = version_dir.join("engine").join("tools").join("hook_repin.py");
    if !python.is_file() || !script.is_file() {
        return;
    }
    let result = std::process::Command::new(&python)
        .arg("-I")
        .arg(&script)
        .args(["apply", "--version", version, "--home"])
        .arg(paths::eos_home())
        .output();
    match result {
        Ok(out) if out.status.success() => eprintln!("hooks: pinned to {version}"),
        Ok(out) => eprintln!("hooks: not all repinned ({})", String::from_utf8_lossy(&out.stdout).chars().take(300).collect::<String>()),
        Err(error) => eprintln!("hooks: repin could not run: {error}"),
    }
}

/// Verify every file in the install manifest. Returns (ok, missing, changed).
pub fn verify_install(version: &str) -> Result<(usize, Vec<String>, Vec<String>), String> {
    let cfg = paths::load_config();
    let record = cfg
        .versions
        .iter()
        .find(|v| v.version == version)
        .ok_or_else(|| format!("version {version} is not installed"))?;
    verify_dir(&PathBuf::from(&record.dir), version)
}

pub fn verify_dir(dir: &Path, version: &str) -> Result<(usize, Vec<String>, Vec<String>), String> {
    let manifest: InstallManifest = paths::read_json(&dir.join("install-manifest.json"))
        .map_err(|e| format!("cannot read install manifest: {e}"))?;
    if manifest.version != version {
        return Err(format!("{} holds version {}, not {version}", dir.display(), manifest.version));
    }
    let mut ok = 0usize;
    let mut missing = Vec::new();
    let mut changed = Vec::new();
    for entry in &manifest.entries {
        let full = dir.join(entry.rel.replace('/', std::path::MAIN_SEPARATOR_STR));
        if !full.is_file() {
            missing.push(entry.rel.clone());
            continue;
        }
        match paths::sha256_file(&full) {
            Ok(h) if h == entry.sha256 => ok += 1,
            Ok(_) => changed.push(entry.rel.clone()),
            Err(e) => changed.push(format!("{} ({e})", entry.rel)),
        }
    }
    Ok((ok, missing, changed))
}

/// Re-copy damaged or missing files from a source tree.
pub fn repair(source: &Path, version: Option<&str>) -> Result<(usize, usize, usize), String> {
    let cfg = paths::load_config();
    let version = version
        .map(|s| s.to_string())
        .or_else(|| cfg.active_version.clone())
        .ok_or_else(|| "no installed version to repair".to_string())?;
    let record = cfg
        .versions
        .iter()
        .find(|v| v.version == version)
        .ok_or_else(|| format!("version {version} is not installed"))?
        .clone();
    let dir = PathBuf::from(&record.dir);
    let manifest: InstallManifest = paths::read_json(&dir.join("install-manifest.json"))?;
    let engine_src = if source.join("engine").is_dir() {
        source.join("engine")
    } else {
        source.to_path_buf()
    };

    let (_, missing, changed) = verify_install(&version)?;
    let mut restored = 0usize;
    for rel in missing.iter().chain(changed.iter()) {
        let rel = rel.split(" (").next().unwrap_or(rel);
        let target = dir.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR));
        // engine files come from the source tree; anything else from the CLI dir
        let candidate = if let Some(rest) = rel.strip_prefix("engine/nexus/") {
            let relative = rest.replace('/', std::path::MAIN_SEPARATOR_STR);
            let staged = source.join("nexus").join(&relative);
            if staged.is_file() { staged } else { engine_src.join("nexus").join(&relative) }
        } else if let Some(rest) = rel.strip_prefix("engine/") {
            engine_src.join(rest.replace('/', std::path::MAIN_SEPARATOR_STR))
        } else if rel == "eos.exe" || rel == "eos" {
            std::env::current_exe().map_err(|e| e.to_string())?
        } else {
            source.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR))
        };
        if candidate.is_file() {
            if let Some(parent) = target.parent() {
                fs::create_dir_all(parent).map_err(|e| e.to_string())?;
            }
            fs::copy(&candidate, &target).map_err(|e| e.to_string())?;
            restored += 1;
        } else if rel == "engine/nexus/runtime.sha256" {
            if let Ok(hash) = paths::sha256_file(&source.join("runtime/python/python.exe")) {
                let content = format!("{hash}\n");
                let matches = manifest.entries.iter().any(|entry| entry.rel == rel
                    && paths::sha256_bytes(content.as_bytes()) == entry.sha256);
                if matches {
                    if let Some(parent) = target.parent() {
                        fs::create_dir_all(parent).map_err(|error| error.to_string())?;
                    }
                    fs::write(&target, content).map_err(|error| error.to_string())?;
                    restored += 1;
                }
            }
        }
    }
    let (ok, still_missing, still_changed) = verify_install(&version)?;
    Ok((ok, restored, still_missing.len() + still_changed.len()))
}

pub fn uninstall(purge_config: bool, keep_versions: bool) -> Result<Vec<String>, String> {
    let cfg = paths::load_config();
    let mut actions = Vec::new();

    if cfg.path_entry_added {
        match remove_path_entry() {
            Ok(removed) => actions.push(format!(
                "PATH entry {}",
                if removed { "removed" } else { "was already absent" }
            )),
            Err(e) => actions.push(format!("PATH entry removal failed: {e}")),
        }
    } else {
        actions.push("PATH entry not owned by EOS: left untouched".into());
    }

    let bin = paths::bin_dir();
    if bin.is_dir() {
        let mut n = 0;
        let mut pending: Vec<String> = Vec::new();
        for entry in fs::read_dir(&bin).map_err(|e| e.to_string())?.flatten() {
            let name = entry.file_name().to_string_lossy().to_string();
            if !name.starts_with("eos") {
                continue;
            }
            // Windows refuses to delete a running executable. `eos uninstall` is
            // usually run *from* that executable, so the launcher is renamed
            // first (which Windows allows) and then removed.
            let renamed = entry.path().with_file_name(format!("{name}.removing"));
            let _ = fs::rename(entry.path(), &renamed);
            match fs::remove_file(&renamed) {
                Ok(()) => n += 1,
                Err(_) => pending.push(renamed.display().to_string()),
            }
        }
        actions.push(format!("{n} launcher file(s) removed from {}", bin.display()));
        if !pending.is_empty() {
            actions.push(format!(
                "launcher file(s) still in use, delete after closing eos: {}",
                pending.join(", ")
            ));
        }
    }

    if !keep_versions {
        if paths::versions_dir().is_dir() {
            // Same Windows rule as the launcher: a version directory can hold
            // the running executable, so it is renamed out of the way first.
            let stamp = paths::now_iso().replace([':', '-'], "");
            let quarantine = paths::eos_home().join(format!("versions.removing-{stamp}"));
            let renamed = match fs::rename(paths::versions_dir(), &quarantine) {
                Ok(()) => Some(quarantine),
                Err(_) => None,
            };
            let target = renamed.clone().unwrap_or_else(paths::versions_dir);
            match fs::remove_dir_all(&target) {
                Ok(()) => actions.push(format!("removed {}", target.display())),
                Err(e) => actions.push(format!(
                    "could not remove {}: {e} (delete it once eos is closed)",
                    target.display()
                )),
            }
        }
        for dir in [activation::inactive_dir(), paths::eos_home().join("staging")] {
            if dir.is_dir() {
                match fs::remove_dir_all(&dir) {
                    Ok(()) => actions.push(format!("removed {}", dir.display())),
                    Err(e) => actions.push(format!("could not remove {}: {e}", dir.display())),
                }
            }
        }
    } else {
        actions.push("installed versions kept (--keep-versions)".into());
    }

    if purge_config {
        if paths::eos_home().is_dir() {
            fs::remove_dir_all(paths::eos_home())
                .map_err(|e| format!("cannot remove EOS_HOME: {e}"))?;
            actions.push(format!("removed user data {}", paths::eos_home().display()));
        }
    } else {
        let keep = paths::Config {
            schema: paths::SCHEMA,
            active_version: None,
            previous_version: cfg.active_version.clone(),
            versions: cfg.versions.clone(),
            path_entry_added: false,
            path_entry: None,
        };
        paths::save_config(&keep)?;
        actions.push(format!(
            "user data kept at {} (evidence and config preserved)",
            paths::eos_home().display()
        ));
    }
    actions.push("no project directory was touched".into());
    Ok(actions)
}

/// Install a newer version. Verification happens inside the activation
/// transaction, so a failure restores the version that was active before: engine,
/// launcher, host plugins and config together.
pub fn update(source: &Path, version: &str, force: bool) -> Result<InstallReport, String> {
    install(source, version, false, force)
}

pub fn rollback() -> Result<String, String> {
    let (guard, _) = activation::begin()?;
    let mut cfg = activation::strict_config()?;
    let current = cfg
        .active_version
        .clone()
        .ok_or_else(|| "no active version".to_string())?;
    let target = cfg
        .previous_version
        .clone()
        .ok_or_else(|| "no previous version recorded; nothing to roll back to".to_string())?;
    if !cfg.versions.iter().any(|v| v.version == target) {
        return Err(format!("previous version {target} is no longer installed"));
    }
    cfg.previous_version = Some(current);
    activation::activate(&guard, cfg, &target, None)?;
    Ok(target)
}

/// Undo a version change that was interrupted. Returns whether there was one.
///
/// Launchers up to 1.0.2 change only `config.json` and themselves. When one of
/// them selected a parked version, finishing that selection as a transaction is
/// the recovery.
pub fn recover() -> Result<bool, String> {
    let (guard, recovered) = activation::begin()?;
    let cfg = activation::strict_config()?;
    if let Some(active) = cfg.active_version.clone() {
        let parked = activation::inactive_dir().join(&active);
        if cfg.versions.iter().any(|v| v.version == active && Path::new(&v.dir) == parked) {
            activation::activate(&guard, cfg, &active, None)?;
            return Ok(true);
        }
    }
    Ok(recovered)
}

/// Publish the launcher into the bin directory.
///
/// The file being replaced is usually the program that is running right now:
/// Windows refuses to overwrite a running executable, but it does allow one to
/// be renamed. The old launcher is moved aside, the new one is put in place,
/// and the old file is deleted as soon as the operating system releases it.
pub fn publish_launcher(src: &Path) -> Result<(), String> {
    let bin = paths::bin_dir().join(if cfg!(windows) { "eos.exe" } else { "eos" });
    fs::create_dir_all(paths::bin_dir()).map_err(|e| format!("cannot create bin dir: {e}"))?;
    let name = bin.file_name().unwrap_or_default().to_string_lossy().to_string();
    // Unique per call: an earlier one may still be a running image, and one
    // transaction can publish twice (change, then restore).
    for entry in fs::read_dir(paths::bin_dir()).map_err(|e| e.to_string())?.flatten() {
        let stale = entry.file_name().to_string_lossy().to_string();
        if stale.starts_with(&name) && stale.ends_with(".removing") {
            let _ = fs::remove_file(entry.path());
        }
    }
    let aside = bin.with_file_name(format!("{name}.{}.removing", uuid::Uuid::new_v4()));
    if bin.is_file() {
        fs::rename(&bin, &aside)
            .map_err(|e| format!("cannot replace the launcher {}: {e}", bin.display()))?;
    }
    if let Err(e) = fs::copy(src, &bin) {
        let _ = fs::rename(&aside, &bin); // put the previous launcher back
        return Err(format!("cannot publish launcher: {e}"));
    }
    // The old image may still be mapped by a running process. In that case the
    // file stays and the next uninstall removes it.
    let _ = fs::remove_file(&aside);
    Ok(())
}

// ---------------------------------------------------------------- PATH edits//
// Windows: HKCU\Environment is the per-user, no-admin location. The entry is
// stored as a literal `%USERPROFILE%\.eos\bin` expansion so it survives profile
// relocation. Only the string EOS appended is ever removed.
fn path_entry_literal() -> String {
    if cfg!(windows) {
        "%USERPROFILE%\\.eos\\bin".to_string()
    } else {
        "$HOME/.eos/bin".to_string()
    }
}

fn read_user_path() -> Result<(String, String), String> {
    if !cfg!(windows) {
        return Err("PATH editing is implemented for Windows in ALPHA".into());
    }
    let out = Command::new("reg")
        .args(["query", "HKCU\\Environment", "/v", "Path"])
        .output()
        .map_err(|e| format!("reg query failed: {e}"))?;
    let text = String::from_utf8_lossy(&out.stdout).to_string();
    for line in text.lines() {
        let line = line.trim();
        if line.starts_with("Path") {
            let parts: Vec<&str> = line.splitn(3, "REG_EXPAND_SZ").collect();
            let value = if parts.len() > 1 {
                parts[1].trim().to_string()
            } else {
                let parts: Vec<&str> = line.splitn(3, "REG_SZ").collect();
                if parts.len() > 1 {
                    parts[1].trim().to_string()
                } else {
                    String::new()
                }
            };
            let kind = if line.contains("REG_EXPAND_SZ") {
                "REG_EXPAND_SZ"
            } else {
                "REG_SZ"
            };
            return Ok((value, kind.to_string()));
        }
    }
    Ok((String::new(), "REG_EXPAND_SZ".to_string()))
}

/// Whether a *new* shell will find this directory on PATH.
///
/// A running process keeps the environment it started with, so an install that
/// has just updated the user PATH must not report itself as broken. Both the
/// process environment and the persisted user value are consulted; the persisted
/// value is authoritative for anything started later.
pub fn user_path_contains(dir: &std::path::Path) -> bool {
    let Ok((current, _)) = read_user_path() else {
        return false;
    };
    let target = dir.to_string_lossy().to_lowercase();
    let target = target.trim_end_matches('\\').to_string();
    let literal = path_entry_literal().to_lowercase();
    let literal = literal.trim_end_matches('\\').to_string();
    current.split(';').any(|part| {
        let p = part.trim().to_lowercase();
        let p = p.trim_end_matches('\\');
        !p.is_empty() && (p == target || p == literal)
    })
}

pub fn add_path_entry() -> Result<String, String> {
    let literal = path_entry_literal();
    let (current, kind) = read_user_path()?;
    if current.to_lowercase().contains(&literal.to_lowercase()) {
        return Ok(literal);
    }
    let new_value = if current.trim().is_empty() {
        literal.clone()
    } else {
        format!("{};{}", current.trim_end_matches(';'), literal)
    };
    let status = Command::new("reg")
        .args([
            "add",
            "HKCU\\Environment",
            "/v",
            "Path",
            "/t",
            &kind,
            "/d",
            &new_value,
            "/f",
        ])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|e| format!("reg add failed: {e}"))?;
    if !status.success() {
        return Err("reg add returned a failure status".into());
    }
    Ok(literal)
}

pub fn remove_path_entry() -> Result<bool, String> {
    let literal = path_entry_literal();
    let (current, kind) = read_user_path()?;
    if current.trim().is_empty() || !current.to_lowercase().contains(&literal.to_lowercase()) {
        return Ok(false);
    }
    let mut parts: Vec<String> = current
        .split(';')
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .collect();
    let before = parts.len();
    parts.retain(|p| !p.eq_ignore_ascii_case(&literal));
    if parts.len() == before {
        return Ok(false);
    }
    let new_value = parts.join(";");
    let status = Command::new("reg")
        .args([
            "add",
            "HKCU\\Environment",
            "/v",
            "Path",
            "/t",
            &kind,
            "/d",
            &new_value,
            "/f",
        ])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map_err(|e| format!("reg add failed: {e}"))?;
    if !status.success() {
        return Err("reg add returned a failure status".into());
    }
    Ok(true)
}

// ------------------------------------------------- local (in-place) installs
//
// A workspace keeps its engine at `<workspace>/.agents`, which is not the
// product layout. `eos install --local <dir>` is how the canonical repository
// becomes the source of truth for such a workspace: the mapped program files are
// copied in, replaced files are backed up first, and nothing outside the mapping
// is touched. The workspace stays an independently recoverable installation.

/// (source relative to `<repo>/engine`, destination relative to `<dir>`)
/// The workspace's own project list and gate suites. The engine only seeds them:
/// replacing them would drop the projects and gates a user registered.
const WORKSPACE_OWNED: &[&str] = &["registry/GATES.json", "registry/PROJECT_PROFILES.json"];

const LOCAL_MAP: &[(&str, &str)] = &[
    ("tools", "tools"),
    ("router", "router"),
    ("registry", "registry"),
    ("core", "core"),
    ("agents", "eos/agents"),
    ("selftest", "eos/selftest"),
    ("skills", "skills"),
];

#[derive(Serialize, Clone, Debug)]
pub struct LocalReport {
    pub target: String,
    pub runtime_mode: String,
    pub written: usize,
    pub unchanged: usize,
    pub backed_up: Vec<String>,
    pub backup_dir: Option<String>,
}

pub fn install_local(
    source: &Path,
    target: &Path,
    version: &str,
    force: bool,
) -> Result<LocalReport, String> {
    install_local_scoped(source, target, version, force, LOCAL_MAP)
}

/// Program files only. A workspace's skills, rules (`core`), agents and registry are the user's;
/// an automatic migration never rewrites them, only the engine code that runs the guard and router.
pub const PROGRAM_MAP: &[(&str, &str)] = &[("tools", "tools"), ("router", "router")];

const RESTORE_FILE: &str = "restore.json";

#[derive(Serialize, serde::Deserialize, Default)]
struct RestoreRecord {
    version_before: Option<String>,
    replaced: Vec<String>,
    created: Vec<String>,
}

/// One planned change: where, what bytes, and whether a file is replaced (needs a backup).
struct Change {
    rel: String,
    to: PathBuf,
    bytes: Vec<u8>,
    replaces: bool,
}

fn write_atomically(path: &Path, bytes: &[u8]) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("create {}: {e}", parent.display()))?;
    }
    let tmp = path.with_extension(format!(
        "{}.eos-tmp",
        path.extension().and_then(|e| e.to_str()).unwrap_or("")
    ));
    fs::write(&tmp, bytes).map_err(|e| format!("write {}: {e}", tmp.display()))?;
    fs::rename(&tmp, path).map_err(|e| {
        let _ = fs::remove_file(&tmp);
        format!("replace {}: {e}", path.display())
    })
}

/// Plan first, back up, then apply; any failure restores every file already touched, so a
/// workspace is never left half old and half new. Running it again changes nothing.
pub fn install_local_scoped(
    source: &Path,
    target: &Path,
    version: &str,
    force: bool,
    map: &[(&str, &str)],
) -> Result<LocalReport, String> {
    let engine = if source.join("engine").join("tools").join("quality_gate.py").is_file() {
        source.join("engine")
    } else {
        source.to_path_buf()
    };
    if !paths::is_engine(&engine) {
        return Err(format!(
            "source {} is not an engine (no tools/quality_gate.py)",
            engine.display()
        ));
    }
    fs::create_dir_all(target).map_err(|e| format!("cannot create {}: {e}", target.display()))?;

    // Phase 1: plan, touching nothing.
    let mut plan: Vec<Change> = Vec::new();
    let mut unchanged = 0usize;
    for (src_rel, dst_rel) in map {
        let src_root = engine.join(src_rel);
        if !src_root.is_dir() {
            continue;
        }
        let mut rels = Vec::new();
        collect(&src_root, &src_root, &mut rels, true)?;
        for rel in rels {
            let rel_s = rel.to_string_lossy().replace('\\', "/");
            let from = src_root.join(&rel);
            let to = target
                .join(dst_rel.replace('/', std::path::MAIN_SEPARATOR_STR))
                .join(&rel);
            if WORKSPACE_OWNED.contains(&format!("{dst_rel}/{rel_s}").as_str()) && to.is_file() {
                unchanged += 1;
                continue;
            }
            let new_bytes = fs::read(&from).map_err(|e| format!("read {}: {e}", from.display()))?;
            match fs::read(&to) {
                Ok(existing) if existing == new_bytes => unchanged += 1,
                Ok(_) => {
                    if !force {
                        return Err(format!(
                            "{} differs from the canonical copy. Re-run with --force to replace it \
                             (the previous file is backed up first).",
                            to.display()
                        ));
                    }
                    plan.push(Change { rel: format!("{dst_rel}/{rel_s}"), to, bytes: new_bytes, replaces: true });
                }
                Err(_) => plan.push(Change { rel: format!("{dst_rel}/{rel_s}"), to, bytes: new_bytes, replaces: false }),
            }
        }
    }

    let manifest_path = target.join(".eos-install.json");
    let version_before = fs::read_to_string(&manifest_path)
        .ok()
        .and_then(|t| serde_json::from_str::<serde_json::Value>(&t).ok())
        .and_then(|v| v.get("version").and_then(|x| x.as_str()).map(String::from));
    let mapping_now: Vec<String> = map.iter().map(|(s, d)| format!("{s} -> {d}")).collect();
    let previous_mapping: Vec<String> = fs::read_to_string(&manifest_path)
        .ok()
        .and_then(|t| serde_json::from_str::<serde_json::Value>(&t).ok())
        .and_then(|v| v.get("mapping").cloned())
        .and_then(|m| serde_json::from_value(m).ok())
        .unwrap_or_default();
    let mut mapping = previous_mapping;
    for item in &mapping_now {
        if !mapping.contains(item) {
            mapping.push(item.clone());
        }
    }
    let manifest_changes = version_before.as_deref() != Some(version) || !manifest_path.is_file();
    if plan.is_empty() && !manifest_changes {
        return Ok(LocalReport {
            target: target.display().to_string(),
            runtime_mode: "in-place".into(),
            written: 0,
            unchanged,
            backed_up: Vec::new(),
            backup_dir: None,
        });
    }

    // Phase 2: back up what will be replaced.
    let stamp = paths::now_iso().replace([':', '-'], "");
    let backup_dir = target.join(format!("_eos-backup-{stamp}"));
    let mut backed_up: Vec<String> = Vec::new();
    let mut record = RestoreRecord { version_before: version_before.clone(), ..Default::default() };
    for change in plan.iter().filter(|c| c.replaces) {
        let backup_path = backup_dir.join(&change.rel);
        if let Some(parent) = backup_path.parent() {
            fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        fs::copy(&change.to, &backup_path)
            .map_err(|e| format!("backup {}: {e}", change.to.display()))?;
        backed_up.push(change.rel.clone());
        record.replaced.push(change.rel.clone());
    }
    for change in plan.iter().filter(|c| !c.replaces) {
        record.created.push(change.rel.clone());
    }
    if manifest_path.is_file() {
        fs::create_dir_all(&backup_dir).map_err(|e| e.to_string())?;
        fs::copy(&manifest_path, backup_dir.join(".eos-install.json")).map_err(|e| e.to_string())?;
    }
    if !plan.is_empty() || manifest_changes {
        fs::create_dir_all(&backup_dir).map_err(|e| e.to_string())?;
        paths::write_json(&backup_dir.join(RESTORE_FILE), &record)?;
    }

    // Phase 3: apply, undoing everything if any step fails.
    let mut applied = 0usize;
    let mut failure: Option<String> = None;
    for change in &plan {
        if let Err(e) = write_atomically(&change.to, &change.bytes) {
            failure = Some(e);
            break;
        }
        applied += 1;
    }
    if failure.is_none() {
        #[derive(Serialize)]
        struct LocalManifest<'a> {
            schema: u32,
            version: &'a str,
            installed_at: String,
            target: String,
            mapping: Vec<String>,
        }
        let manifest = LocalManifest {
            schema: paths::SCHEMA,
            version,
            installed_at: paths::now_iso(),
            target: target.display().to_string(),
            mapping,
        };
        if let Err(e) = paths::write_json(&manifest_path, &manifest) {
            failure = Some(e);
        }
    }
    if let Some(error) = failure {
        let undone = restore_from(target, &backup_dir, &record, plan.iter().take(applied + 1).map(|c| c.rel.as_str()));
        return Err(format!("{error}; the workspace was restored ({undone} file(s) put back)"));
    }
    Ok(LocalReport {
        target: target.display().to_string(),
        runtime_mode: "in-place".into(),
        written: plan.len(),
        unchanged,
        backed_up: backed_up.clone(),
        backup_dir: if plan.is_empty() && backed_up.is_empty() { None } else { Some(backup_dir.display().to_string()) },
    })
}

fn restore_from<'a>(
    target: &Path,
    backup_dir: &Path,
    record: &RestoreRecord,
    touched: impl Iterator<Item = &'a str>,
) -> usize {
    let mut restored = 0usize;
    for rel in touched {
        let path = target.join(rel.replace('/', std::path::MAIN_SEPARATOR_STR));
        if record.replaced.iter().any(|r| r == rel) {
            if fs::copy(backup_dir.join(rel), &path).is_ok() {
                restored += 1;
            }
        } else if record.created.iter().any(|r| r == rel) && fs::remove_file(&path).is_ok() {
            restored += 1;
        }
    }
    let saved = backup_dir.join(".eos-install.json");
    let manifest = target.join(".eos-install.json");
    if saved.is_file() {
        let _ = fs::copy(&saved, &manifest);
    } else if record.version_before.is_none() {
        let _ = fs::remove_file(&manifest);
    }
    restored
}

/// Put a workspace back exactly as it was before one local install. `stamp` is the backup folder
/// name suffix; with none, the newest backup is used.
pub fn rollback_local(target: &Path, stamp: Option<&str>) -> Result<usize, String> {
    let mut folders: Vec<PathBuf> = fs::read_dir(target)
        .map_err(|e| format!("cannot read {}: {e}", target.display()))?
        .flatten()
        .map(|e| e.path())
        .filter(|p| {
            p.is_dir()
                && p.file_name().and_then(|n| n.to_str()).map(|n| n.starts_with("_eos-backup-")).unwrap_or(false)
                && p.join(RESTORE_FILE).is_file()
        })
        .collect();
    folders.sort();
    let chosen = match stamp {
        Some(s) => folders.into_iter().find(|p| p.file_name().and_then(|n| n.to_str()) == Some(&format!("_eos-backup-{s}"))),
        None => folders.pop(),
    }
    .ok_or_else(|| "no local-install backup to roll back to".to_string())?;
    let record: RestoreRecord = paths::read_json_or_default(&chosen.join(RESTORE_FILE));
    let all: Vec<String> = record.replaced.iter().chain(record.created.iter()).cloned().collect();
    Ok(restore_from(target, &chosen, &record, all.iter().map(|s| s.as_str())))
}

pub struct MigrationOutcome {
    pub workspace: String,
    pub from: Option<String>,
    pub result: Result<LocalReport, String>,
}

/// Bring every registered workspace that carries an EOS mirror to `version`, program files only.
/// A workspace without a mirror, a missing folder and an already-current mirror are left alone.
pub fn migrate_registered_mirrors(engine_source: &Path, version: &str) -> Vec<MigrationOutcome> {
    let mut out = Vec::new();
    for entry in crate::workspace::load_registry().workspaces {
        let target = PathBuf::from(&entry.path).join(".agents");
        let manifest = target.join(".eos-install.json");
        if entry.missing || !manifest.is_file() {
            continue;
        }
        let from = fs::read_to_string(&manifest)
            .ok()
            .and_then(|t| serde_json::from_str::<serde_json::Value>(&t).ok())
            .and_then(|v| v.get("version").and_then(|x| x.as_str()).map(String::from));
        out.push(MigrationOutcome {
            workspace: entry.path.clone(),
            from,
            result: install_local_scoped(engine_source, &target, version, true, PROGRAM_MAP),
        });
    }
    out
}

/// Record the installed engine as a baseline in the `HASHES.txt` format the
/// gate expects (`sha256|relpath`). Without this, a fresh machine has no
/// baseline and every gate refuses to run — which would be a product defect,
/// not a safety property.
pub fn write_engine_baseline(
    version_dir: &Path,
    version: &str,
    entries: &[ManifestEntry],
) -> Result<PathBuf, String> {
    let dir = paths::eos_home()
        .join("baselines")
        .join(format!("baseline_engine_{version}"));
    fs::create_dir_all(&dir).map_err(|e| format!("cannot create {}: {e}", dir.display()))?;
    let mut lines: Vec<String> = entries
        .iter()
        .map(|e| format!("{}|engine/{}", e.sha256, e.rel))
        .collect();
    lines.sort();
    let mut body = lines.join("\n");
    body.push('\n');
    fs::write(dir.join("HASHES.txt"), body).map_err(|e| format!("write HASHES.txt: {e}"))?;
    let meta = serde_json::json!({
        "schema": paths::SCHEMA,
        "kind": "engine_baseline",
        "version": version,
        "created_at": paths::now_iso(),
        "source": version_dir.display().to_string(),
        "file_count": entries.len(),
        "total_bytes": entries.iter().map(|e| e.size).sum::<u64>(),
        "note": "Hashes of the installed engine. The gate records this file's hash and entry \
                 count, so editing the engine after install is detected rather than trusted.",
    });
    paths::write_json(&dir.join("SNAPSHOT.json"), &meta)?;
    Ok(dir)
}

#[cfg(test)]
mod local_migration_tests {
    use super::*;

    fn scratch(tag: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("eos-mig-{tag}-{}-{}", std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn engine(root: &Path, body: &str) -> PathBuf {
        let e = root.join("engine");
        fs::create_dir_all(e.join("tools")).unwrap();
        fs::create_dir_all(e.join("router")).unwrap();
        fs::write(e.join("tools").join("quality_gate.py"), body).unwrap();
        fs::write(e.join("tools").join("host_guard.py"), body).unwrap();
        fs::write(e.join("router").join("route_task.py"), body).unwrap();
        e
    }

    fn tree(dir: &Path) -> String {
        let mut rels = Vec::new();
        collect(dir, dir, &mut rels, false).unwrap();
        rels.sort();
        rels.iter().filter(|r| !r.to_string_lossy().contains("_eos-backup-"))
            .map(|r| format!("{}={}", r.display(), fs::read_to_string(dir.join(r)).unwrap_or_default()))
            .collect::<Vec<_>>().join("|")
    }

    #[test]
    fn migrate_is_idempotent_keeps_user_files_and_rolls_back() {
        let root = scratch("a");
        let e = engine(&root, "new");
        let ws = root.join("ws").join(".agents");
        fs::create_dir_all(ws.join("tools")).unwrap();
        fs::create_dir_all(ws.join("skills").join("mine")).unwrap();
        fs::write(ws.join("tools").join("host_guard.py"), "old").unwrap();
        fs::write(ws.join("skills").join("mine").join("SKILL.md"), "mine").unwrap();
        fs::write(ws.join(".eos-install.json"), r#"{"version":"old","mapping":[]}"#).unwrap();
        let before = tree(&ws);

        let first = install_local_scoped(&e, &ws, "9.9.9", true, PROGRAM_MAP).unwrap();
        assert!(first.written > 0 && first.backup_dir.is_some());
        assert_eq!(fs::read_to_string(ws.join("tools").join("host_guard.py")).unwrap(), "new");
        assert_eq!(fs::read_to_string(ws.join("skills").join("mine").join("SKILL.md")).unwrap(), "mine");

        let second = install_local_scoped(&e, &ws, "9.9.9", true, PROGRAM_MAP).unwrap();
        assert_eq!(second.written, 0);
        assert!(second.backup_dir.is_none());

        rollback_local(&ws, None).unwrap();
        assert_eq!(tree(&ws), before);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn a_failure_part_way_restores_every_file() {
        let root = scratch("b");
        let e = engine(&root, "new");
        let ws = root.join("ws").join(".agents");
        fs::create_dir_all(ws.join("tools")).unwrap();
        fs::create_dir_all(ws.join("router").join("route_task.py")).unwrap(); // a directory blocks the write
        fs::write(ws.join("tools").join("host_guard.py"), "old").unwrap();
        fs::write(ws.join(".eos-install.json"), r#"{"version":"old","mapping":[]}"#).unwrap();
        let before = tree(&ws);
        assert!(install_local_scoped(&e, &ws, "9.9.9", true, PROGRAM_MAP).is_err());
        assert_eq!(tree(&ws), before);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn without_force_a_differing_file_is_refused_and_nothing_changes() {
        let root = scratch("c");
        let e = engine(&root, "new");
        let ws = root.join("ws").join(".agents");
        fs::create_dir_all(ws.join("tools")).unwrap();
        fs::write(ws.join("tools").join("host_guard.py"), "old").unwrap();
        let before = tree(&ws);
        assert!(install_local_scoped(&e, &ws, "9.9.9", false, PROGRAM_MAP).is_err());
        assert_eq!(tree(&ws), before);
        let _ = fs::remove_dir_all(&root);
    }
}

#[cfg(test)]
mod bundled_runtime_guard_tests {
    use super::*;

    #[test]
    fn a_bundled_version_is_never_replaced_by_one_without_the_interpreter() {
        let base = std::env::temp_dir().join(format!("eos-bundled-{}", std::process::id()));
        let active = base.join("active");
        let source_with = base.join("with");
        let source_without = base.join("without");
        fs::create_dir_all(active.join("runtime").join("python")).unwrap();
        fs::write(active.join("runtime").join("python").join("python.exe"), b"x").unwrap();
        fs::create_dir_all(source_with.join("python")).unwrap();
        fs::write(source_with.join("python").join("python.exe"), b"x").unwrap();
        fs::create_dir_all(&source_without).unwrap();
        assert!(would_drop_bundled_runtime(Some(&active), &source_without));
        assert!(!would_drop_bundled_runtime(Some(&active), &source_with));
        assert!(!would_drop_bundled_runtime(None, &source_without));
        assert!(!would_drop_bundled_runtime(Some(&source_without), &source_without));
        let _ = fs::remove_dir_all(&base);
    }
}
