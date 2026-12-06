//! Project identity and the workspace registry.
//!
//! Two separate things, deliberately:
//!
//! * **Project identity** lives *inside* the project, at `.eos/project.json`.
//!   It holds a UUID. That is what makes relocation lossless: moving the folder
//!   changes a path, never an identity.
//! * **Workspace registry** lives in user data (`%EOS_HOME%/workspaces.json`) and
//!   is only a convenience index for `eos workspace list`. Deleting it loses no
//!   project knowledge.
//!
//! The shipped `PROJECT_PROFILES.json` must therefore never be the only place a
//! project path exists: an installed EOS resolves projects from the registry and
//! from `.eos/project.json`, and treats the bundled profiles as hints only.

use crate::paths;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct ProjectConfig {
    pub schema: u32,
    pub id: String,
    pub name: String,
    pub created_at: String,
    #[serde(default)]
    pub hosts: Vec<String>,
    #[serde(default)]
    pub eos_version: Option<String>,
    #[serde(default)]
    pub notes: Option<String>,
}

pub fn project_dir(project: &Path) -> PathBuf {
    project.join(".eos")
}

pub fn project_config_path(project: &Path) -> PathBuf {
    project_dir(project).join("project.json")
}

pub fn read_project(project: &Path) -> Option<ProjectConfig> {
    paths::read_json(&project_config_path(project)).ok()
}

/// Walk up from `start` looking for `.eos/project.json`.
pub fn discover(start: &Path) -> Option<(PathBuf, ProjectConfig)> {
    let start = if start.is_absolute() {
        start.to_path_buf()
    } else {
        std::env::current_dir().ok()?.join(start)
    };
    let start = fs::canonicalize(&start).unwrap_or(start);
    for ancestor in start.ancestors() {
        if let Some(cfg) = read_project(ancestor) {
            return Some((ancestor.to_path_buf(), cfg));
        }
    }
    None
}

/// Create or return the identity for a project directory.
pub fn ensure(project: &Path, name: Option<&str>, version: &str) -> Result<(ProjectConfig, bool), String> {
    let project = fs::canonicalize(project).unwrap_or_else(|_| project.to_path_buf());
    if !project.is_dir() {
        return Err(format!("not a directory: {}", project.display()));
    }
    if let Some(existing) = read_project(&project) {
        return Ok((existing, false));
    }
    let name = name
        .map(|s| s.to_string())
        .or_else(|| {
            project
                .file_name()
                .map(|s| s.to_string_lossy().to_string())
        })
        .unwrap_or_else(|| "project".into());
    let cfg = ProjectConfig {
        schema: paths::SCHEMA,
        id: uuid::Uuid::new_v4().to_string(),
        name,
        created_at: paths::now_iso(),
        hosts: Vec::new(),
        eos_version: Some(version.to_string()),
        notes: None,
    };
    paths::write_json(&project_config_path(&project), &cfg)?;
    Ok((cfg, true))
}

pub fn bind_host(project: &Path, host_id: &str) -> Result<(), String> {
    let path = project_config_path(project);
    let mut cfg: ProjectConfig = paths::read_json(&path)?;
    if !cfg.hosts.iter().any(|h| h == host_id) {
        cfg.hosts.push(host_id.to_string());
        paths::write_json(&path, &cfg)?;
    }
    Ok(())
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct WorkspaceEntry {
    pub id: String,
    pub path: String,
    pub name: String,
    pub added_at: String,
    #[serde(default)]
    pub project_id: String,
    #[serde(default)]
    pub last_open: Option<String>,
    #[serde(default)]
    pub missing: bool,
    /// Only a workspace the user marked as a skill library shares its skills with other projects.
    #[serde(default)]
    pub library: bool,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Registry {
    pub schema: u32,
    pub workspaces: Vec<WorkspaceEntry>,
}

impl Default for Registry {
    fn default() -> Self {
        Registry {
            schema: paths::SCHEMA,
            workspaces: Vec::new(),
        }
    }
}

pub fn load_registry() -> Registry {
    let path = paths::workspaces_path();
    // A read error (sharing violation, antivirus, a replace in flight) is retried and never moves the file;
    // only text that was read and does not parse counts as damage.
    let mut text = None;
    for attempt in 0..6 {
        match fs::read_to_string(&path) {
            Ok(t) => {
                text = Some(t);
                break;
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => break,
            Err(_) => std::thread::sleep(std::time::Duration::from_millis(40 * (attempt + 1))),
        }
    }
    let mut r: Registry = match text {
        None if path.exists() => paths::read_json::<Registry>(&path.with_extension("bak")).unwrap_or_default(),
        None => Registry::default(),
        Some(t) => match serde_json::from_str::<Registry>(t.trim_start_matches('\u{feff}')) {
            Ok(r) => r,
            Err(_) => {
                // A damaged file is set aside (never silently replaced by an empty list); the last good copy is used.
                eprintln!("warning: the workspace registry was damaged; it was set aside and the last good copy is used");
                let aside = path.with_extension(format!("corrupt-{}", std::process::id()));
                let _ = fs::rename(&path, aside);
                paths::read_json::<Registry>(&path.with_extension("bak")).unwrap_or_default()
            }
        },
    };
    if r.schema == 0 {
        r.schema = paths::SCHEMA;
    }
    r
}

pub fn save_registry(r: &Registry) -> Result<(), String> {
    let path = paths::workspaces_path();
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("cannot create {}: {e}", parent.display()))?;
    }
    let text = serde_json::to_string_pretty(r).map_err(|e| format!("serialize: {e}"))?;
    // A temp name no other process shares, then an atomic replace; the previous good file stays as .bak.
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let tmp = path.with_extension(format!("tmp-{}-{nanos}", std::process::id()));
    {
        use std::io::Write;
        let mut fh = fs::File::create(&tmp).map_err(|e| format!("cannot write {}: {e}", tmp.display()))?;
        fh.write_all(text.as_bytes()).map_err(|e| format!("write: {e}"))?;
        fh.write_all(b"\n").map_err(|e| format!("write: {e}"))?;
        fh.sync_all().ok();
    }
    if path.is_file() {
        let _ = fs::copy(&path, path.with_extension("bak"));
    }
    fs::rename(&tmp, &path).map_err(|e| {
        let _ = fs::remove_file(&tmp);
        format!("cannot replace {}: {e}", path.display())
    })
}

/// Holds the OS-level exclusive lock on the registry lock file; the OS releases it if the process dies,
/// so there is no stale-lock takeover to race on.
struct RegistryLock(fs::File);

impl Drop for RegistryLock {
    fn drop(&mut self) {
        let _ = self.0.unlock();
    }
}

fn lock_registry() -> Result<RegistryLock, String> {
    let lock = paths::workspaces_path().with_extension("lock");
    if let Some(parent) = lock.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let file = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(&lock)
        .map_err(|e| format!("cannot open the workspace registry lock: {e}"))?;
    let started = std::time::Instant::now();
    loop {
        match file.try_lock() {
            Ok(()) => return Ok(RegistryLock(file)),
            Err(fs::TryLockError::WouldBlock) => {
                if started.elapsed().as_secs() >= 20 {
                    return Err("workspace registry is busy: another EOS process holds the lock".to_string());
                }
                std::thread::sleep(std::time::Duration::from_millis(25));
            }
            Err(fs::TryLockError::Error(e)) => return Err(format!("cannot lock the workspace registry: {e}")),
        }
    }
}

/// Read, change and write the registry as one step no other process can interleave with.
fn registry_txn<R>(change: impl FnOnce(&mut Registry) -> Result<R, String>) -> Result<R, String> {
    let _guard = lock_registry()?;
    let mut reg = load_registry();
    let out = change(&mut reg)?;
    save_registry(&reg)?;
    Ok(out)
}

fn normalize(p: &Path) -> PathBuf {
    let abs = if p.is_absolute() {
        p.to_path_buf()
    } else {
        std::env::current_dir()
            .unwrap_or_else(|_| PathBuf::from("."))
            .join(p)
    };
    // canonicalize resolves `..`, case and short names where the path exists.
    // `clean` strips the `\\?\` verbatim prefix Windows adds, so stored paths stay
    // comparable with paths typed by a user or reported by another tool.
    paths::clean(&fs::canonicalize(&abs).unwrap_or(abs))
}

pub fn add(path: &Path, name: Option<&str>, version: &str) -> Result<(WorkspaceEntry, bool), String> {
    let abs = normalize(path);
    if !abs.is_dir() {
        return Err(format!("not a directory: {}", abs.display()));
    }
    let (cfg, created) = ensure(&abs, name, version)?;
    let key = abs.to_string_lossy().to_lowercase();
    let entry = registry_txn(|reg| {
        if let Some(existing) = reg
            .workspaces
            .iter_mut()
            .find(|w| w.path.to_lowercase() == key || w.project_id == cfg.id)
        {
            existing.path = abs.display().to_string();
            existing.missing = false;
            return Ok(existing.clone());
        }
        let entry = WorkspaceEntry {
            id: uuid::Uuid::new_v4().to_string(),
            path: abs.display().to_string(),
            name: cfg.name.clone(),
            added_at: paths::now_iso(),
            project_id: cfg.id.clone(),
            last_open: None,
            missing: false,
            library: false,
        };
        reg.workspaces.push(entry.clone());
        Ok(entry)
    })?;
    Ok((entry, created))
}

/// Mark (or unmark) a registered workspace as a skill library other projects may read.
pub fn set_library(id_or_path: &str, on: bool) -> Result<WorkspaceEntry, String> {
    let key = normalize(Path::new(id_or_path)).to_string_lossy().to_lowercase();
    let raw = id_or_path.to_lowercase();
    registry_txn(|reg| {
        let w = reg
            .workspaces
            .iter_mut()
            .find(|w| w.id.to_lowercase() == raw || w.path.to_lowercase() == raw || w.path.to_lowercase() == key)
            .ok_or_else(|| format!("no registered workspace matches {id_or_path}"))?;
        w.library = on;
        Ok(w.clone())
    })
}

pub fn remove(id_or_path: &str) -> Result<WorkspaceEntry, String> {
    let key = id_or_path.to_lowercase();
    registry_txn(|reg| {
        let idx = reg
            .workspaces
            .iter()
            .position(|w| w.id.to_lowercase() == key || w.path.to_lowercase() == key)
            .or_else(|| {
                let n = normalize(Path::new(id_or_path));
                let n = n.to_string_lossy().to_lowercase();
                reg.workspaces.iter().position(|w| w.path.to_lowercase() == n)
            })
            .ok_or_else(|| format!("no registered workspace matches {id_or_path}"))?;
        Ok(reg.workspaces.remove(idx))
    })
}

pub fn relocate(id: &str, new_path: &Path) -> Result<(WorkspaceEntry, ProjectConfig), String> {
    let abs = normalize(new_path);
    if !abs.is_dir() {
        return Err(format!("not a directory: {}", abs.display()));
    }
    let _guard = lock_registry()?;
    let mut reg = load_registry();
    let key = id.to_lowercase();
    let idx = reg
        .workspaces
        .iter()
        .position(|w| w.id.to_lowercase() == key || w.path.to_lowercase() == key)
        .ok_or_else(|| format!("no registered workspace matches {id}"))?;
    // The identity must travel with the files. If the moved project carries the
    // same UUID we keep it; if it carries none we stamp the old id; if it carries
    // a *different* UUID that is a genuine conflict and we refuse.
    let cfg = match read_project(&abs) {
        Some(cfg) if cfg.id == reg.workspaces[idx].project_id => cfg,
        Some(cfg) => {
            return Err(format!(
                "refusing: {} already carries project id {} but workspace {} has id {}. \
                 Remove the stale registry entry or drop --force.",
                abs.display(),
                cfg.id,
                reg.workspaces[idx].id,
                reg.workspaces[idx].project_id
            ))
        }
        None => {
            let cfg = ProjectConfig {
                schema: paths::SCHEMA,
                id: reg.workspaces[idx].project_id.clone(),
                name: reg.workspaces[idx].name.clone(),
                created_at: reg.workspaces[idx].added_at.clone(),
                hosts: Vec::new(),
                eos_version: None,
                notes: Some(format!("relocated from {}", reg.workspaces[idx].path)),
            };
            paths::write_json(&project_config_path(&abs), &cfg)?;
            cfg
        }
    };
    reg.workspaces[idx].path = abs.display().to_string();
    reg.workspaces[idx].missing = false;
    let entry = reg.workspaces[idx].clone();
    save_registry(&reg)?;
    Ok((entry, cfg))
}

pub fn mark_missing() -> usize {
    registry_txn(|reg| {
        let mut n = 0usize;
        for w in reg.workspaces.iter_mut() {
            let missing = !Path::new(&w.path).is_dir();
            if missing {
                n += 1;
            }
            w.missing = missing;
        }
        Ok(n)
    })
    .unwrap_or(0)
}

pub fn touch_open(id: &str) -> Result<(), String> {
    registry_txn(|reg| {
        if let Some(w) = reg.workspaces.iter_mut().find(|w| w.id == id) {
            w.last_open = Some(paths::now_iso());
        }
        Ok(())
    })
}

/// Resolve `--project` style selectors: a registry id, a registry path, or a
/// filesystem path. Returns the project root plus its identity.
pub fn resolve_selector(selector: &str) -> Result<(PathBuf, Option<ProjectConfig>), String> {
    let reg = load_registry();
    let key = selector.to_lowercase();
    if let Some(w) = reg
        .workspaces
        .iter()
        .find(|w| w.id.to_lowercase() == key || w.name.to_lowercase() == key)
    {
        let path = PathBuf::from(&w.path);
        return Ok((path.clone(), read_project(&path)));
    }
    let abs = normalize(Path::new(selector));
    if abs.is_dir() {
        return Ok((abs.clone(), read_project(&abs)));
    }
    if let Some(found) = discover(&abs) {
        return Ok((found.0, Some(found.1)));
    }
    Err(format!("cannot resolve project '{selector}'"))
}

#[cfg(test)]
mod registry_tests {
    use super::*;

    fn scratch(tag: &str) -> PathBuf {
        let base = std::env::temp_dir().join(format!("eos-reg-{tag}-{}-{}", std::process::id(), uuid::Uuid::new_v4()));
        fs::create_dir_all(&base).unwrap();
        base
    }

    #[test]
    fn parallel_adds_lose_no_registration_and_a_damaged_file_recovers_from_the_backup() {
        let _env = paths::TEST_ENV.lock().unwrap_or_else(|e| e.into_inner());
        let home = scratch("home");
        std::env::set_var("EOS_HOME", &home);
        let dirs: Vec<PathBuf> = (0..16).map(|i| { let d = scratch(&format!("ws{i}")); d }).collect();
        let handles: Vec<_> = dirs
            .iter()
            .cloned()
            .map(|d| std::thread::spawn(move || add(&d, None, "test").map(|_| ())))
            .collect();
        for h in handles {
            h.join().unwrap().unwrap();
        }
        assert_eq!(load_registry().workspaces.len(), 16, "a parallel add was lost");
        // One more change makes the previous good file the backup, then the live file is damaged.
        let extra = scratch("extra");
        add(&extra, None, "test").unwrap();
        fs::write(paths::workspaces_path(), b"{ not json").unwrap();
        let recovered = load_registry();
        assert!(recovered.workspaces.len() >= 16, "the backup was not used");
        {
            let first = lock_registry().expect("a free lock must be takeable");
            let second = fs::OpenOptions::new().read(true).write(true).open(paths::workspaces_path().with_extension("lock")).unwrap();
            assert!(second.try_lock().is_err(), "a second holder got the lock while it was held");
            drop(first);
            assert!(second.try_lock().is_ok(), "the lock was not released on drop");
        }
        std::env::remove_var("EOS_HOME");
    }

    #[test]
    fn library_flag_is_off_until_the_user_sets_it() {
        let _env = paths::TEST_ENV.lock().unwrap_or_else(|e| e.into_inner());
        let home = scratch("home2");
        std::env::set_var("EOS_HOME", &home);
        let ws = scratch("lib");
        let (entry, _) = add(&ws, None, "test").unwrap();
        assert!(!entry.library);
        assert!(set_library(&entry.path, true).unwrap().library);
        assert!(!set_library(&entry.path, false).unwrap().library);
        std::env::remove_var("EOS_HOME");
    }
}
