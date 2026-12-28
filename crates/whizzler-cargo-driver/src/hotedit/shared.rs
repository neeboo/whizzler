//! Private fast-edit baselines for huacnlee/cargo. Its locked .out link moves
//! between content keys. No mutable recipe, splice image or patch may follow it.

use super::{forget_baseline, same_bytes, uplift_path, ImageDir, SpliceTicket};
use crate::envplan::{child::ConductorEnv, names};
use crate::hotedit::state::{GearRole, HotState};
use crate::rustcwrap::invocation::{read_rustc_line, RustcLine};
use crate::seams::BuildPlan;
use crate::splice::image::{self, publish_copy};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

pub(crate) const PRIVATE_ROOT: &str = "build/.wz-shared";

pub(crate) fn private_unit(line: &RustcLine, env: &ConductorEnv) -> bool {
    env.get(names::TREE_SHARED).is_some()
        && env.present_value(names::TREE_YARD).is_some_and(|yard| {
            line.out_dir.as_ref().is_some_and(|p| p.starts_with(Path::new(yard).join("debug").join(PRIVATE_ROOT)))
        })
}

fn hash16(word: &str) -> bool {
    word.len() == 16 && word.bytes().all(|b| b.is_ascii_hexdigit())
}

fn local_file(shelf: &Path, path: &Path) -> bool {
    path.starts_with(shelf.join(PRIVATE_ROOT))
        && path.is_file()
        && fs::canonicalize(path).is_ok_and(|actual| actual == path)
}

fn object_for(stem: &str, name: &str) -> bool {
    name.strip_prefix(stem).is_some_and(|suffix| suffix.starts_with('.') && suffix.ends_with(".rcgu.o"))
}

fn shared_dir(line: &RustcLine, env: &ConductorEnv) -> Option<PathBuf> {
    let home = fs::canonicalize(env.present_value(names::CARGO_HOME)?).ok()?;
    let root = fs::canonicalize(env.present_value(names::TREE_TOP)?).ok()?;
    let manifest = fs::canonicalize(env.present_value(names::CARGO_MANIFEST_DIR)?).ok()?;
    if !manifest.starts_with(&root) || manifest.starts_with(&home) {
        return None;
    }
    let out = line.out_dir.as_deref()?;
    let link = out.file_name()?.to_str()?;
    let meta = line.knob("metadata")?;
    let krate = line.crate_name.as_deref()?;
    if !hash16(meta) || link != format!("{krate}-{meta}") || !out.is_symlink()
        || out.parent()?.file_name()? != ".out" {
        return None;
    }
    let profile = fs::canonicalize(out.parent()?.parent()?).ok()?;
    let ws = profile.parent()?;
    if profile.file_name()? != "debug" || ws.parent()? != home.join("targets")
        || ws.file_name()? == "shared-deps" {
        return None;
    }
    let actual = fs::canonicalize(out).ok()?;
    let key = actual.parent()?;
    let package = key.parent()?;
    if actual.file_name()? != "out" || !hash16(key.file_name()?.to_str()?)
        || package.file_name()? != env.present_value(names::CARGO_PKG_NAME)?
        || package.parent()? != profile.join("build") || !actual.is_dir() {
        return None;
    }
    Some(actual)
}

/// Mapping for a single full compile. Cargo holds the unit lock until the
/// wrapper exits. Only the compiler's normal outputs are exported, by value.
pub(crate) struct SharedOutput {
    private: PathBuf,
    public: PathBuf,
    stem: String,
    artifact: PathBuf,
    metadata: Option<PathBuf>,
    metadata_published: bool,
}

impl SharedOutput {
    pub(crate) fn prepare(line: &RustcLine, env: &ConductorEnv) -> Option<(Self, RustcLine)> {
        if env.get(names::TREE_SHARED).is_none() || env.text(names::DELTA) == Some("0")
            || line.test_harness || line.target.is_some() || line.is_setup_script()
            || line.out_file.is_some() || !line.emits_link() || line.depinfo_path().is_none()
            || line.opt_level().is_some_and(|o| o != "0")
            || !(line.only_rlib() || line.crate_types == ["bin"])
            || line.emits.iter().any(|e| !matches!(e.as_str(), "metadata" | "link" | "dep-info")) {
            return None;
        }
        let public = shared_dir(line, env)?;
        let top = fs::canonicalize(env.present_value(names::TREE_TOP)?).ok()?;
        let yard = PathBuf::from(env.present_value(names::TREE_YARD)?);
        let meta = line.knob("metadata")?;
        if line.only_rlib() && line.extra_filename() != format!("-{meta}")
            || line.yields_exe() && !line.extra_filename().is_empty() {
            return None;
        }
        let tag = line.out_dir.as_ref()?.file_name()?;
        let mut dir = top.clone();
        for segment in [Path::new("target"), Path::new("debug"), Path::new("build"),
            Path::new(".wz-shared"), Path::new(tag), Path::new("out")] {
            dir.push(segment);
            if !dir.exists() {
                whizzler_depot::mint_owner_dirs(&dir).ok()?;
            }
            if !fs::symlink_metadata(&dir).ok()?.is_dir() {
                return None;
            }
        }
        if fs::canonicalize(yard).ok()? != top.join("target") {
            return None;
        }
        let mut words = line.words.clone();
        let incremental = dir.parent()?.join("incremental");
        if incremental.is_symlink() || (incremental.exists() && !incremental.is_dir()) {
            return None;
        }
        let mut next_out = false;
        for word in &mut words {
            if next_out {
                *word = dir.to_str()?.to_string();
                next_out = false;
            } else if word == "--out-dir" {
                next_out = true;
            } else if word.starts_with("--out-dir=") {
                *word = format!("--out-dir={}", dir.to_str()?);
            } else if let Some((prefix, _)) = word.split_once("incremental=")
                && matches!(prefix, "" | "-C" | "--codegen=") {
                *word = format!("{prefix}incremental={}", incremental.to_str()?);
            }
        }
        let local = read_rustc_line(words)?;
        if local.out_dir.as_ref()? != &dir {
            return None;
        }
        let stem = local.artifact_stem()?;
        let exe = local.yields_exe();
        let artifact = if exe {
            dir.join(format!("{stem}{}", std::env::consts::EXE_SUFFIX))
        } else {
            local.rlib_target()?
        };
        let metadata = local.emits.iter().any(|e| e == "metadata")
            .then(|| dir.join(format!("lib{stem}.rmeta")));
        let this = Self { private: dir, public, stem, artifact, metadata, metadata_published: false };
        this.clear_outputs().ok()?;
        forget_baseline(&this.artifact, exe);
        if exe {
            ImageDir::of(&this.artifact).forget();
            let _ = fs::remove_file(image::fast_bin_path(&this.artifact));
        }
        Some((this, local))
    }

    // Unlink the previous executable before rustc opens it: target/debug
    // may still hard-link it. Do not sweep unrelated files or symlink targets.
    fn clear_outputs(&self) -> io::Result<()> {
        let dep = format!("{}.d", self.stem);
        let mut stale = Vec::new();
        for item in fs::read_dir(&self.private)? {
            let item = item?;
            let leaf = item.file_name();
            let Some(name) = leaf.to_str() else { continue };
            let name = name.strip_suffix(".wzid").unwrap_or(name);
            let path = self.private.join(name);
            if path == self.artifact || Some(&path) == self.metadata.as_ref() || name == dep || object_for(&self.stem, name) {
                if !item.file_type()?.is_file() {
                    return Err(io::Error::other("unexpected private output type"));
                }
                stale.push(item.path());
            }
        }
        for path in stale {
            fs::remove_file(path)?;
        }
        Ok(())
    }

    fn publish(&self, path: &Path) -> io::Result<()> {
        let leaf = path.file_name().ok_or_else(|| io::Error::other("missing artifact name"))?;
        publish_copy(path, &self.public.join(leaf))
    }

    /// Cargo may start dependent compiles as soon as rustc reports metadata.
    pub(crate) fn on_diagnostic(&mut self, line: &[u8]) -> io::Result<()> {
        if let Some(meta) = &self.metadata
            && line.windows(b"\"artifact\"".len()).any(|part| part == b"\"artifact\"")
            && serde_json::from_slice::<serde_json::Value>(line).ok()
                .is_some_and(|v| v["emit"] == "metadata") {
            self.publish(meta)?;
            self.metadata_published = true;
        }
        Ok(())
    }

    pub(crate) fn finish(&self) -> io::Result<()> {
        self.publish(&self.artifact)?;
        self.publish(&self.private.join(format!("{}.d", self.stem)))?;
        if !self.metadata_published && let Some(meta) = &self.metadata {
            self.publish(meta)?;
        }
        for item in fs::read_dir(&self.private)? {
            let item = item?;
            if item.file_type()?.is_file() && object_for(&self.stem, &item.file_name().to_string_lossy()) {
                self.publish(&item.path())?;
            }
        }
        Ok(())
    }
}

/// Never infer ownership from a crate name alone. A sibling checkout may
/// have built the same crate/metadata with completely different source.
pub(crate) fn private_rlib(shelf: &Path, external: &Path) -> Option<PathBuf> {
    if external.extension()? != "rlib" {
        return None;
    }
    let tag = external.file_stem()?.to_str()?.strip_prefix("lib")?;
    if !hash16(tag.rsplit_once('-')?.1) {
        return None;
    }
    let candidate = shelf.join(PRIVATE_ROOT).join(tag).join("out").join(external.file_name()?);
    if !local_file(shelf, &candidate) {
        return None;
    }
    let actual = fs::canonicalize(external).ok()?;
    let out = actual.parent()?;
    let key = out.parent()?;
    if out.file_name()? != "out" || !hash16(key.file_name()?.to_str()?) || key.parent()?.parent()?.file_name()? != "build" {
        return None;
    }
    same_bytes(&candidate, &actual).then_some(candidate)
}

pub(super) fn binaries_match(plan: &BuildPlan, state: &HotState) -> bool {
    let delta_dir = plan.shelf.join(wz_runtime::conductor::driver_contract::DELTA_DIR_NAME);
    let tickets = SpliceTicket::read_all(&delta_dir);
    state.gears.iter().filter(|g| g.role == GearRole::Bin).all(|gear| {
        gear.outputs.iter().all(|path| tickets.iter().any(|bin| {
            bin.setup == plan.setup_print
                && local_file(&plan.shelf, &bin.output)
                && bin.rlibs.iter().all(|r| local_file(&plan.shelf, r))
                && super::inode_stamp(&bin.output) == bin.stamp
                && uplift_path(bin).as_ref() == Some(path)
        }))
    })
}
