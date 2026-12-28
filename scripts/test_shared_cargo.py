#!/usr/bin/env python3
"""Exercise Whizzler with huacnlee/cargo in two disposable Git worktrees.

Set WHIZZLER_HOME and RUSTUP_TOOLCHAIN for the installed backend and daemon.
Run python3 scripts/test_shared_cargo.py --whizzler PATH --cargo PATH.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path


def executable(name: str) -> str:
    path = shutil.which(os.path.expanduser(name))
    if not path:
        raise SystemExit(f"Executable not found: {name}")
    return os.path.abspath(path)


def environment(root: Path, cargo: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "CARGO_"))}
    for name in ("RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER", "RUSTFLAGS"):
        env.pop(name, None)
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        CARGO_HOME=str(root / "cargo-home"),
        CARGO_FORK_AUTO_UPDATE="0",
        CARGO_NET_OFFLINE="true",
        CARGO_TERM_COLOR="never",
        RUSTUP_AUTO_INSTALL="0",
        WHIZZLER_PIN_CARGO=cargo,
        WHIZZLER_SHARED_CARGO="1",
        WHIZZLER_HOTEDIT_EXPLAIN="1",
        WHIZZLER_STORE=str(root / "depot"),
    )
    return env


def run(cwd: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    out = subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=120)
    if out.returncode:
        raise SystemExit(f"{cwd.name}: {args} exited {out.returncode}\n{out.stdout}{out.stderr}")
    return out


def library(value: int, ty: str = "u32") -> str:
    return f"#[inline(never)]\npub fn value() -> {ty} {{ {value} }}\n"


def fixture(root: Path, env: dict[str, str]) -> tuple[Path, Path]:
    a, b = root / "first", root / "second"
    (a / "src").mkdir(parents=True)
    (a / "Cargo.toml").write_text(
        '[package]\nname = "shared-probe"\nversion = "0.1.0"\nedition = "2021"\n'
    )
    (a / "src/lib.rs").write_text(library(11))
    (a / "src/main.rs").write_text('fn main() { println!("{}", shared_probe::value()); }\n')
    run(a, env, "git", "init", "-q")
    run(a, env, "git", "add", "Cargo.toml", "src")
    run(
        a, env, "git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-qm", "Initial fixture",
    )
    run(a, env, "git", "worktree", "add", "--detach", str(b), "HEAD")
    return a, b


def shared_build_dir(tree: Path, env: dict[str, str]) -> Path:
    out = run(tree, env, env["WHIZZLER_PIN_CARGO"], "metadata", "--format-version=1", "--no-deps")
    meta = json.loads(out.stdout)
    target = Path(meta["target_directory"]).resolve()
    shared = Path(meta.get("build_directory") or target).resolve()
    if target != tree / "target" or Path(env["CARGO_HOME"]) not in shared.parents:
        raise SystemExit(
            f"{tree.name}: expected huacnlee/cargo with local target and shared build "
            f"directory, got {target} and {shared}"
        )
    return shared


def exercise(root: Path, whizzler: str, cargo: str) -> None:
    env = environment(root, cargo)
    a, b = fixture(root, env)
    shared = shared_build_dir(a, env)
    if shared != shared_build_dir(b, env):
        raise SystemExit("Worktrees have different Cargo build directories")
    print(f"Shared Cargo build directory: {shared}", flush=True)
    expected: dict[Path, int] = {}
    binary = "shared-probe.exe" if os.name == "nt" else "shared-probe"

    def build(tree: Path, step: str, value: int, *, patch: bool, ty: str = "u32") -> None:
        source = tree / "src/lib.rs"
        content = library(value, ty)
        if source.read_text() != content:
            source.write_text(content)
        out = run(tree, env, whizzler, "build")
        log = out.stdout + out.stderr
        expected[tree] = value
        for checkout, want in expected.items():
            exe = checkout / "target/debug" / binary
            actual = run(checkout, env, str(exe)).stdout.strip()
            if actual != str(want):
                raise SystemExit(f"{step}: {checkout.name} printed {actual!r}, expected {want}\n{log}")
        if ("Fast-patched " in log) != patch:
            raise SystemExit(f"{tree.name} {step}: expected Fast-patched={patch}\n{log}")
        if step in ("unchanged", "shared hit") and "Compiling shared-probe " in log:
            raise SystemExit(f"{tree.name}: rebuilt unchanged sources\n{log}")
        print(f"{tree.name} {step}: {value}" + (" (Fast-patched)" if patch else ""), flush=True)

    build(a, "cold", 11, patch=False)
    if not any(shared.rglob("*.rlib")):
        raise SystemExit(f"Whizzler did not build the library in {shared}")
    shared_bin, = shared.glob("debug/build/shared-probe/*/out/" + binary.replace("-", "_"))
    original = hashlib.sha256(shared_bin.read_bytes()).digest()
    original_inode = shared_bin.stat().st_ino
    private_out, = (a / "target/debug/build/.wz-shared").glob("*/out/lib*.rlib")
    sentinel = private_out.parent / "unrelated.rcgu.o"
    sentinel.write_bytes(b"unrelated")
    build(a, "edit", 12, patch=True)
    build(a, "unchanged", 12, patch=False)
    build(a, "revert", 11, patch=True)
    build(a, "edit", 13, patch=True)
    # B can reuse the pristine Cargo result without trusting any of A's private
    # ABI or linker state. B's first new content key establishes its own base.
    build(b, "shared hit", 11, patch=False)
    if shared_bin.stat().st_ino != original_inode or hashlib.sha256(shared_bin.read_bytes()).digest() != original:
        raise SystemExit("Fast edits replaced the original shared binary")
    local_bin = b / "target/debug" / binary
    if hashlib.sha256(local_bin.read_bytes()).digest() != original:
        raise SystemExit("The second worktree did not receive the pristine executable")
    if (b / "target/debug/build/.wz-shared").exists():
        raise SystemExit("The second worktree rebuilt a private baseline on a fresh Cargo hit")
    build(b, "first local baseline", 21, patch=False)
    build(b, "edit", 22, patch=True)
    build(a, "edit", 14, patch=True)
    build(b, "unchanged", 22, patch=False)
    build(b, "revert", 21, patch=True)
    # Changing the public return type forces the caller to rebuild too.
    build(a, "signature change", 2**32 + 1, patch=False, ty="u64")
    build(a, "edit after fallback", 2**32 + 2, patch=True, ty="u64")
    if sentinel.read_bytes() != b"unrelated" or any(shared.rglob(sentinel.name)):
        raise SystemExit("Unrelated local files must not be deleted or published")

    # Check both the async fast-rejection path and an ordinary function in
    # the same module. Poll the ready future so we check the generated code.
    main = a / "src/main.rs"
    main.write_text("""use std::{future::Future, task::{Context, Poll, Waker}};
async fn offset() -> u64 { 10 }
#[inline(never)]
fn extra() -> u64 { 20 }
fn main() {
    let mut cx = Context::from_waker(Waker::noop());
    let Poll::Ready(n) = std::pin::pin!(offset()).poll(&mut cx) else { panic!() };
    println!("{}", n + extra());
}
""")
    for old, new, value, patched in [("10", "10", 30, False), ("10", "11", 31, False), ("20", "21", 32, True)]:
        main.write_text(main.read_text().replace(old, new))
        out = run(a, env, whizzler, "build")
        log = out.stdout + out.stderr
        actual = run(a, env, str(a / "target/debug" / binary)).stdout.strip()
        if actual != str(value) or ("Fast-patched " in log) != patched or "delta refused:" in log:
            raise SystemExit(f"Async fixture printed {actual}, expected {value}, patch={patched}\n{log}")
        print(f"async fixture: {actual}, patched={patched}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--whizzler", default="whizzler", help="driver executable (default: PATH)")
    parser.add_argument("--cargo", default=os.environ.get("WHIZZLER_PIN_CARGO", "cargo"),
                        help="huacnlee/cargo executable (default: WHIZZLER_PIN_CARGO or PATH)")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="wz-shared-") as tmp:
        exercise(Path(tmp).resolve(), executable(args.whizzler), executable(args.cargo))


if __name__ == "__main__":
    main()
