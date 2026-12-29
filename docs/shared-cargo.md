# Fast edits with huacnlee/cargo

This branch builds on Whizzler v1.0.5. It lets two worktrees share completed
Cargo builds while each worktree keeps a private baseline for fast edits.
The switch defaults to off. The upstream v1.0.5 binary lacks this feature.

## Build this fork

Tested on Apple Silicon macOS with [huacnlee/cargo](https://github.com/huacnlee/cargo)
0.103.0-6 (50f80389b) and `nightly-2026-11-13`. Install the shared Cargo
executable separately. The commands below use Rustup's standard Cargo to
build Whizzler, so you can leave your usual Cargo executable in place.

From the root of `feat/shared-cargo-hotedit`, run the following in Bash or Zsh.
The installation goes into `~/.whizzler-shared`. The last install step puts
the native compiler helper next to the driver.

```bash
rustup toolchain install nightly-2026-11-13 -c rustc-dev -c llvm-tools -c rust-src
export RUSTUP_TOOLCHAIN=nightly-2026-11-13
export WHIZZLER_HOME="$HOME/.whizzler-shared"
export PATH="$WHIZZLER_HOME/bin:$PATH"
CARGO_BIN="$(rustup which --toolchain "$RUSTUP_TOOLCHAIN" cargo)"
"$CARGO_BIN" build --locked --release -p whizzler-conductor -p whizzler-cc
"$CARGO_BIN" build --locked --release --manifest-path v2/crates/wz-mir/Cargo.toml \
  --lib --bin whizzlerd-v2
mir=v2/crates/wz-mir/target/release
target/release/whizzler kit deploy --toolchain "$RUSTUP_TOOLCHAIN" \
  --plugin "$mir/librustc_codegen_whizzler_v2.dylib" --whizzlerd "$mir/whizzlerd-v2"
install -m 755 target/release/whizzler-cc "$WHIZZLER_HOME/bin/whizzler-cc"
"$WHIZZLER_HOME/bin/whizzler" --version
```

## Run

In a project with a binary target, set `WHIZZLER_PIN_CARGO` to the absolute
path of the huacnlee/cargo executable. Use one shared `CARGO_HOME` and the
default local `target/` in each worktree. Replace `my-app` with your package
name. These exports affect only the current shell.

```bash
export WHIZZLER_HOME="$HOME/.whizzler-shared"
export RUSTUP_TOOLCHAIN=nightly-2026-11-13
export WHIZZLER_PIN_CARGO="$HOME/.cargo/bin/cargo"
export WHIZZLER_SHARED_CARGO=1 WHIZZLER_HOTEDIT_EXPLAIN=1
# Optional for repeat edits in larger libraries. Both were on in the README timings.
export WHIZZLER_COLD_INCREMENTAL=1 WHIZZLER_HOTEDIT_PRUNE_OFF=1
"$WHIZZLER_HOME/bin/whizzler" build -p my-app
# Change a synchronous function body, then repeat the same command.
"$WHIZZLER_HOME/bin/whizzler" build -p my-app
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
  and open a fresh shell for your usual Cargo and Rustup settings.

## What the timings cover

The README reports wall time for development builds of a Rust simulation
workspace on an M1 Max. Each edit series includes its first edit. The
benchmark ran the executable after every build and checked the simulated
world and the changed value. Execution time is excluded. A separate server
workload changed an async HTTP handler. The shared Cargo baseline used Rust
1.99.0. Both Whizzler runs used the same pinned nightly. The fork patched
15 of 15 synchronous changes, compared with 0 of 15 for upstream v1.0.5
paired with shared Cargo. Three fresh worktrees reused the original binary.

These local development results do not establish release performance.
The upstream absolute-time gate failed on this host for seven vector
kernels, BFS, Levenshtein and a cold Helix build. Unmodified v1.0.5 also
exceeded the BFS, Levenshtein and Helix time limits on the same machine.

## Reproduce the isolation checks

From this repository, with the same pinned toolchain and installation, run

```bash
for test in scripts/test_shared_cargo{,_multi,_inputs}.py; do
  python3 "$test" --whizzler "$WHIZZLER_HOME/bin/whizzler" \
    --cargo "$WHIZZLER_PIN_CARGO" || exit 1
done
```

The scripts use disposable Git worktrees and an isolated offline Cargo home.
They execute the binaries and check shared baseline identity, concurrent edits,
ordinary Cargo overwrites, interface and async changes, script triggers, library
and binary environment dependencies, and same-size edits with preserved mtime.
