#!/usr/bin/env python3
"""Test shared Cargo builds with two binaries on a Whizzler splice host.

Use the same toolchain, WHIZZLER_HOME, --whizzler and --cargo as test_shared_cargo.py.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from test_shared_cargo import environment, executable, fixture, library, run, shared_build_dir

EXE = ".exe" if os.name == "nt" else ""


def fingerprint(shared: Path) -> dict:
    # Track real Cargo slots, not the mutable .out links or GC/lock bookkeeping.
    files = {}
    for path in (shared / "debug/build/shared-probe").glob("*/*/*"):
        if path.parent.name in ("out", "fingerprint") and path.is_file():
            stat = path.stat()
            files[path.relative_to(shared)] = (
                stat.st_ino, stat.st_mtime_ns, hashlib.sha256(path.read_bytes()).digest()
            )
    outputs = {p.name for p in files if p.parent.name == "out"}
    if not {f"alpha{EXE}", f"sibling{EXE}"} <= outputs:
        raise SystemExit(f"Missing shared executables in {shared}")
    if not any(p.suffix == ".rlib" for p in files) or not any(p.parent.name == "fingerprint" for p in files):
        raise SystemExit(f"Missing shared library or Cargo fingerprints in {shared}")
    return files


def check_pristine(shared: Path, before: dict) -> None:
    after = fingerprint(shared)
    changed = sorted(p for p in before.keys() | after.keys() if before.get(p) != after.get(p))
    if changed:
        raise SystemExit(f"Fast edit modified shared Cargo files: {changed}")


def exercise(root: Path, whizzler: str, cargo: str, *, parallel: bool) -> None:
    env = environment(root, cargo)
    a, b = fixture(root, env)
    for tree in (a, b):
        bins = tree / "src/bin"
        bins.mkdir()
        (tree / "src/main.rs").rename(bins / "alpha.rs")
        (bins / "sibling.rs").write_text(
            'fn main() { println!("second={}", shared_probe::value()); }\n'
        )
    shared = shared_build_dir(a, env)
    if shared != shared_build_dir(b, env):
        raise SystemExit("Worktrees have different Cargo build directories")

    def verify(tree: Path, alpha: int, sibling: int, log: str) -> None:
        for name, want in (("alpha", str(alpha)), ("sibling", f"second={sibling}")):
            exe = tree / "target/debug" / (name + EXE)
            actual = run(tree, env, str(exe)).stdout.strip()
            if actual != want:
                raise SystemExit(f"{tree.name}/{name}: got {actual!r}, expected {want!r}\n{log}")

    def build(tree: Path, value: int, *, patch: bool, fresh: bool = False) -> None:
        src = tree / "src/lib.rs"
        if src.read_text() != library(value):
            src.write_text(library(value))
        out = run(tree, env, whizzler, "build")
        log = out.stdout + out.stderr
        verify(tree, value, value, log)
        if log.count("Fast-patched ") != (2 if patch else 0):
            raise SystemExit(f"{tree.name}: expected both binaries patched={patch}\n{log}")
        if fresh and "Compiling shared-probe " in log:
            raise SystemExit(f"{tree.name}: unexpectedly recompiled shared-probe\n{log}")
        print(f"{tree.name}: both binaries output {value}, patched={patch}", flush=True)

    build(a, 11, patch=False)
    if parallel:
        build(b, 21, patch=False)
        before = fingerprint(shared)
        with ThreadPoolExecutor(max_workers=2) as pool:
            # Each round starts new driver processes against the same two local baselines.
            for left, right, patch in ((12, 22, True), (12, 22, False), (13, 23, True)):
                first = pool.submit(build, a, left, patch=patch, fresh=not patch)
                second = pool.submit(build, b, right, patch=patch, fresh=not patch)
                first.result()
                second.result()
                verify(a, left, left, "after both parallel builds exited")
                verify(b, right, right, "after both parallel builds exited")
                check_pristine(shared, before)
        return

    # Keep the original Cargo slot live via B. Otherwise Cargo may evict A's
    # old metadata and accidentally force a full rebuild, masking a partial patch.
    build(b, 11, patch=False, fresh=True)
    before = fingerprint(shared)
    build(a, 12, patch=True)
    check_pristine(shared, before)
    verify(b, 11, 11, "after first edit")

    (a / "src/lib.rs").write_text(library(19))
    out = run(a, env, cargo, "build", "--bin", "sibling")
    verify(a, 12, 19, out.stdout + out.stderr)
    verify(b, 11, 11, "after Cargo replaced only A/sibling")
    build(a, 13, patch=False)
    verify(b, 11, 11, "after recovery")
    build(a, 14, patch=True)
    verify(b, 11, 11, "after next edit")

    # Restore the exact last Whizzler source. An unchanged-source shortcut must
    # still notice that a different compiler replaced the other binary.
    (a / "src/lib.rs").write_text(library(29))
    out = run(a, env, cargo, "build", "--bin", "alpha")
    verify(a, 29, 14, out.stdout + out.stderr)
    build(a, 14, patch=False)
    verify(b, 11, 11, "after restoring the last source")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--whizzler", default="whizzler")
    parser.add_argument("--cargo", default=os.environ.get("WHIZZLER_PIN_CARGO", "cargo"))
    args = parser.parse_args()
    whizzler, cargo = executable(args.whizzler), executable(args.cargo)
    with tempfile.TemporaryDirectory(prefix="wz-multi-") as tmp:
        root = Path(tmp).resolve()
        exercise(root / "parallel", whizzler, cargo, parallel=True)
        exercise(root / "overwrite", whizzler, cargo, parallel=False)


if __name__ == "__main__":
    main()
