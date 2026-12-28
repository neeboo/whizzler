#!/usr/bin/env python3
"""Check shared Cargo fast edits against build-script inputs and option_env!.

Run python3 scripts/test_shared_cargo_inputs.py --whizzler PATH --cargo PATH
with the backend and toolchain configured as for test_shared_cargo.py.
The fixture uses a local path dependency and needs no network or registry.
"""

from __future__ import annotations

import argparse
import os
import tempfile
from pathlib import Path

from test_shared_cargo import environment, executable, library, run, shared_build_dir


def exercise(root: Path, whizzler: str, cargo: str) -> None:
    env = environment(root, cargo)
    env.update(PROBE_SCRIPT="s1", PROBE_LIB="l1", PROBE_BIN="b1")
    tree = root / "app"
    dep = tree / "dependency"
    (tree / "src").mkdir(parents=True)
    (dep / "src").mkdir(parents=True)
    (tree / "Cargo.toml").write_text(
        '[package]\nname = "input-probe"\nversion = "0.1.0"\nedition = "2021"\n'
        '[dependencies]\nprobe-lib = { path = "dependency" }\n'
    )
    (dep / "Cargo.toml").write_text(
        '[package]\nname = "probe-lib"\nversion = "0.1.0"\nedition = "2021"\n'
    )
    (dep / "build.rs").write_text(
        """fn main() {
    println!("cargo::rerun-if-env-changed=PROBE_SCRIPT");
    println!("cargo::rerun-if-changed=signal.txt");
    let script = std::env::var("PROBE_SCRIPT").unwrap_or_else(|_| "unset".into());
    let signal = std::fs::read_to_string("signal.txt").unwrap();
    println!("cargo::rustc-env=PROBE_EFFECT={}:{}", script, signal.trim());
}
"""
    )
    (tree / "src/main.rs").write_text(
        """fn main() {
    println!("{}|{}|{}|{}", probe_lib::value(), probe_lib::effect(),
             probe_lib::setting(), option_env!("PROBE_BIN").unwrap_or("unset"));
}
"""
    )
    signal = dep / "signal.txt"
    signal.write_text("v1")

    def edit(value: int) -> None:
        (dep / "src/lib.rs").write_text(
            library(value)
            + """pub fn effect() -> &'static str { env!("PROBE_EFFECT") }
pub fn setting() -> &'static str { option_env!("PROBE_LIB").unwrap_or("unset") }
"""
        )

    def build(step: str, value: int, *, patch: bool = False) -> None:
        out = run(tree, env, whizzler, "build")
        log = out.stdout + out.stderr
        binary = "input-probe.exe" if os.name == "nt" else "input-probe"
        actual = run(tree, env, str(tree / "target/debug" / binary)).stdout.strip()
        expected = (
            f"{value}|{env.get('PROBE_SCRIPT', 'unset')}:{signal.read_text()}|"
            f"{env.get('PROBE_LIB', 'unset')}|{env.get('PROBE_BIN', 'unset')}"
        )
        if actual != expected:
            raise SystemExit(f"{step}: printed {actual!r}, expected {expected!r}\n{log}")
        if ("Fast-patched " in log) != patch:
            raise SystemExit(f"{step}: expected Fast-patched={patch}\n{log}")
        print(f"{step}: {actual}" + (" (Fast-patched)" if patch else ""), flush=True)

    edit(11)
    shared = shared_build_dir(tree, env)
    build("cold", 11)
    if not any(shared.glob("debug/build/probe-lib/*/build/script/out")):
        raise SystemExit(f"No shared build-script OUT_DIR under {shared}")
    edit(12)
    build("ordinary edit", 12, patch=True)

    signal.write_text("v2")
    build("watched file", 12)
    stamp = signal.stat()
    signal.write_text("v3")
    os.utime(signal, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    build("watched file with unchanged length and mtime", 12)

    # Change each input in isolation. Empty and absent are different Rust values.
    for key in ("PROBE_SCRIPT", "PROBE_LIB", "PROBE_BIN"):
        env[key] = "new"
        build(f"{key} changed", 12)
        env[key] = ""
        build(f"{key} empty", 12)
        del env[key]
        build(f"{key} unset", 12)
        env[key] = ""
        build(f"{key} set to empty", 12)

    edit(13)
    env["PROBE_BIN"] = "b2"
    build("library edit plus binary environment change", 13)
    edit(14)
    build("ordinary edit after rebuild", 14, patch=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--whizzler", default="whizzler")
    parser.add_argument("--cargo", default=os.environ.get("WHIZZLER_PIN_CARGO", "cargo"))
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="wz-inputs-") as tmp:
        exercise(Path(tmp).resolve(), executable(args.whizzler), executable(args.cargo))


if __name__ == "__main__":
    main()
