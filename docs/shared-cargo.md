# Fast edits with huacnlee/cargo

This branch builds on Whizzler v1.0.5. It lets two worktrees share completed
Cargo builds while each worktree keeps a private baseline for fast edits.
The switch defaults to off. The upstream v1.0.5 binary lacks this feature.

## Run

Tested on Apple Silicon macOS with `huacnlee/cargo` 0.103.0-6 (50f80389b)
and `nightly-2026-11-13`. Build the driver, companion tools, daemon and
codegen backend from **this checkout** using the pinned nightly as described
in [the repository instructions](../AGENTS.md). Keep them in a separate
Whizzler installation. Use the actual shared Cargo executable, with a normal
per-worktree `target/` and the same `CARGO_HOME` for all worktrees.

```sh
# In an application checkout, in a subshell.
(
  export WHIZZLER_HOME=/absolute/path/to/this-fork
  export RUSTUP_TOOLCHAIN=nightly-2026-11-13
  export WHIZZLER_PIN_CARGO=/absolute/path/to/huacnlee/cargo
  export WHIZZLER_SHARED_CARGO=1
  export WHIZZLER_HOTEDIT_EXPLAIN=1
  # Optional for repeated edits in larger libraries. Measure the first edit too.
  export WHIZZLER_COLD_INCREMENTAL=1 WHIZZLER_HOTEDIT_PRUNE_OFF=1
  "$WHIZZLER_HOME/bin/whizzler" build -p my-app
  # Change a synchronous function body, then repeat the same command.
  "$WHIZZLER_HOME/bin/whizzler" build -p my-app
)
```

A `Fast-patched` message indicates a private edit. Run the resulting executable
to check the change. A new checkout can reuse the original shared build.
Its first unique revision may need a normal build before it can patch.
The optional flags keep incremental compilation active from the first build
and compile full bodies during fast edits. This trades disk space and some
first-edit latency for faster repeat edits on the tested workspace.

## Boundaries

* The adapter targets host dev `build` / `b` with the Splice backend, the
  default target directory, a local binary and compatible workspace rlibs.
  Tests, explicit cross targets, release profiles and custom target directories
  go through normal builds. Linux and Windows have no end-to-end validation here.
* Cargo owns the content-keyed build directories. Only matching workspace
  `.out/<crate>-<metadata>` links under `CARGO_HOME/targets` are eligible.
  The compiler writes to `target/debug/build/.wz-shared` in its own checkout.
  For a full build, the wrapper copies metadata when rustc signals readiness
  and publishes the final artifacts on success. Fast edits keep patched
  executables local. The shared baseline remains available to other checkouts.
* Whole-tree replay is disabled in shared mode. The fast path verifies binary
  and library identities and tracks rustc dep-info, build script output,
  watched files and environment variables, including empty versus unset.
  A missing input, ambiguous script provenance or changed binary causes a miss.
  ABI changes and changes to async function bodies can require a normal build.
  Use the usual Cargo command for workflows where this is faster.
* Never point two worktrees at the same local `target/`. To leave this mode,
  stop the private pool with `"$WHIZZLER_HOME/bin/whizzler" pool shutdown`
  and return to the original Cargo invocation. No global wrapper is required.

## Reproduce the isolation checks

From this repository, with the same pinned toolchain and installation, run

```sh
for test in scripts/test_shared_cargo{,_multi,_inputs}.py; do
  python3 "$test" --whizzler "$WHIZZLER_HOME/bin/whizzler" \
    --cargo "$WHIZZLER_PIN_CARGO" || exit 1
done
```

The scripts use disposable Git worktrees and an isolated offline Cargo home.
They execute the binaries and check shared baseline identity, concurrent edits,
ordinary Cargo overwrites, interface and async changes, script triggers, library
and binary environment dependencies, and same-size edits with preserved mtime.
