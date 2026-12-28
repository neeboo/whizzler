//! Collect the dependency closure used to validate a fast edit.

use super::*;

pub(super) fn env_matches(plan: &BuildPlan, name: &str, expected: Option<&str>) -> bool {
    if plan.env.get(names::TREE_SHARED).is_some() {
        plan.env.get(name) == expected.map(std::ffi::OsStr::new)
    } else {
        plan.env.text(name) == expected
    }
}

/// The hot-state of a listed build, or `None` when any part cannot be pinned down.
pub(super) fn gather_state_with(
    ctx: &Ctx,
    plan: &BuildPlan,
    shape: String,
    listing: &[u8],
    started: SystemTime,
    recipes: &[Recipe],
    precomputed_env_names: Option<&std::collections::BTreeSet<String>>,
) -> Option<HotState> {
    use whizzler_depot::UnitRole;
    let tree_top = plan.env.present_value(names::TREE_TOP).map(PathBuf::from)?;
    let handed = plan.env.pairs();
    let frozen = whizzler_depot::frozen_roots(&handed);
    let yard = canonical_or_same(&plan.yard);
    let outside = |p: &Path| {
        if p.starts_with(&plan.yard) || p.starts_with(&yard) || frozen.iter().any(|f| p.starts_with(f)) {
            return true;
        }
        let canonical = canonical_or_same(p);
        canonical.starts_with(&plan.yard) || canonical.starts_with(&yard) || frozen.iter().any(|f| canonical.starts_with(f))
    };
    let delta_dir = plan.shelf.join(wz_runtime::conductor::driver_contract::DELTA_DIR_NAME);
    let recorded_bins = SpliceTicket::read_all(&delta_dir);
    let mut sources: Vec<(PathBuf, Option<SourceStamp>)> = Vec::new();
    let mut index: std::collections::HashMap<PathBuf, usize> = std::collections::HashMap::new();
    let mut gears = Vec::new();
    let mut manifests = std::collections::BTreeSet::new();
    let shared = plan.env.get(names::TREE_SHARED).is_some();
    let mut shared_envs = std::collections::BTreeSet::new();
    let allow_harnesses = matches!(plan.subcommand.as_str(), "test" | "t") && is_no_run_test_build(&plan.cargo_words);
    for unit in whizzler_depot::listed_units(listing) {
        if shared && !matches!(unit.role, UnitRole::Bin | UnitRole::Example) {
            shared_envs.extend(unit.read_deps_env().ok()?);
        }
        if !unit.local {
            continue;
        }
        manifests.insert(unit.package_dir.join("Cargo.toml"));
        let role = match unit.role {
            UnitRole::Lib => GearRole::Lib,
            UnitRole::Bin | UnitRole::Example => GearRole::Bin,
            UnitRole::Harness if allow_harnesses => GearRole::Bin,
            // A harness in a plain `build`: its relink needs Cargo.
            UnitRole::Harness => return None,
            _ => GearRole::Fixed,
        };
        let mut outputs = match role {
            GearRole::Bin => vec![unit.executable.clone()?],
            _ => unit.filenames.clone(),
        };
        if shared && role == GearRole::Lib {
            for path in &mut outputs {
                if let Some(private) = shared::private_rlib(&plan.shelf, path) {
                    *path = private;
                }
            }
        }
        // Cargo's local <bin>.d is a combined dependency list. Only rustc's
        // private .d includes the environment read by the executable itself.
        let prefer_recipe = shared && role == GearRole::Bin;
        let dep_info = match unit.dep_info.as_deref().filter(|_| !prefer_recipe) {
            Some(path) => path,
            None if role == GearRole::Bin => {
                let exe = unit.executable.as_deref()?;
                recipes
                    .iter()
                    .find(|r| {
                        r.exe
                            && r.setup_print == plan.setup_print
                            && recorded_bins.iter().any(|b| {
                                b.setup == plan.setup_print
                                    && paths_match(&b.output, &r.rlib)
                                    && uplift_path(b).is_some_and(|u| paths_match(&u, exe))
                            })
                    })
                    .or_else(|| recipes.iter().find(|r| r.exe && r.setup_print == plan.setup_print && paths_match(&r.rlib, exe)))
                    .and_then(|r| r.depinfo.as_deref())?
            }
            None => return None,
        };
        if prefer_recipe {
            shared_envs.extend(whizzler_depot::ListedUnit::read_deps_env_at(dep_info).ok()?);
        }
        let mut input_paths = whizzler_depot::dep_info_inputs(dep_info).ok()?;
        if prefer_recipe && let Some(aggregate) = &unit.dep_info {
            input_paths.extend(whizzler_depot::dep_info_inputs(aggregate).ok()?);
        }
        let mut inputs = Vec::new();
        for given in input_paths {
            let path = tree_top.join(&given);
            if outside(&path) {
                continue;
            }
            let at = match index.get(&path) {
                Some(&at) => at,
                None => {
                    // Single metadata lookup checks both mid-build modification (mtime OR ctime)
                    // and SourceStamp so same-size, same-mtime edits racing the build fail closed.
                    let meta = std::fs::metadata(&path).ok()?;
                    let modified = meta.modified().ok()?;
                    if meta_changed_at_or_after(&meta, started) {
                        return None;
                    }
                    let stamp = source_stamp_from_meta(&path, &meta, modified, None);
                    let at = sources.len();
                    sources.push((path.clone(), stamp));
                    index.insert(path, at);
                    at
                }
            };
            inputs.push(at);
        }
        inputs.sort_unstable();
        inputs.dedup();
        gears.push(HotGear { role, name: unit.name, outputs, inputs });
    }
    let mut pinned: Vec<PathBuf> = vec![tree_top.join("Cargo.lock")];
    pinned.extend(manifests);
    let mut open_packages = Vec::new();
    let mut open_scripts = Vec::new();
    let (watches, feeds) = if shared {
        whizzler_depot::ScriptWatch::collect_with_shared_feeds(listing, &tree_top, &plan.yard, &frozen)
    } else {
        whizzler_depot::ScriptWatch::collect_with_feeds(listing, &tree_top, &plan.yard, &frozen)
    }.ok()?;
    for watch in watches {
        if shared {
            shared_envs.extend(watch.env_names);
        }
        match watch.watched {
            Some(paths) => pinned.extend(paths),
            // Never run a script using a different checkout's saved cwd/env.
            None if shared && !outside(&watch.package_dir) => return None,
            None if !outside(&watch.package_dir) => {
                if let Some(script) = read_open_script_receipt(&watch.package_dir, &watch.out_dir) {
                    let build_rs = watch.package_dir.join("build.rs");
                    if build_rs.is_file() {
                        pinned.push(build_rs);
                    }
                    open_scripts.push(script);
                }
                open_packages.push(watch.package_dir);
            }
            None => {}
        }
    }
    if shared {
        pinned.extend(feeds.ok()?);
    } else if let Ok(feeds) = feeds {
        pinned.extend(feeds);
    }
    pinned.sort();
    pinned.dedup();
    let env_seen = match precomputed_env_names {
        _ if shared => shared_envs.into_iter().map(|n| {
            let value = match plan.env.get(&n) {
                Some(raw) => Some(raw.to_str()?.to_owned()),
                None => None,
            };
            Some((n, value))
        }).collect::<Option<Vec<_>>>()?,
        Some(names) => names
            .iter()
            .map(|n| (n.clone(), plan.env.text(n).map(str::to_string)))
            .collect(),
        None => whizzler_depot::build_env_names(&plan.shelf)
            .ok()?
            .into_iter()
            .map(|n| {
                let value = plan.env.text(&n).map(str::to_string);
                (n, value)
            })
            .collect(),
    };
    Some(HotState {
        shape,
        cwd: ctx.cwd.clone(),
        cargo_words: words_without_jobs(&plan.cargo_words),
        sources,
        pinned: pinned.into_iter().map(|p| {
            let stamp = SourceStamp::of(&p);
            (p, stamp)
        }).collect(),
        gears,
        open_packages,
        open_scripts,
        env_seen,
    })
}
