#!/usr/bin/env python3
"""Run the bounded lease model, rejecting unreviewed implementation drift."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
WORKER = "orin/app/processors/worker.py"
TLC_VERSION = "1.7.4"
TLC_SHA256 = "936a262061c914694dfd669a543be24573c45d5aa0ff20a8b96b23d01e050e88"
JAVA_IMAGE = "eclipse-temurin:21-jre@sha256:227118764cccd3c3294617061aaa93a08309c63a395eefa83e6b35032992ea99"
PROPERTIES = ("NoSupersededCommit", "ObservedLeaseLossPreventsPublication")
GUARD = ast.dump(ast.parse(
    "job.lease_token != lease_token or job.status != DocumentJobStatus.PROCESSING",
    mode="eval",
).body, include_attributes=False)


def canonical_syntax(node):
    """Serialize semantics without version-specific ast.dump empty-field rules."""
    if isinstance(node, ast.AST):
        fields = {
            name: canonical_syntax(value)
            for name, value in ast.iter_fields(node)
            if value is not None and value != []
        }
        return [type(node).__name__, fields]
    if isinstance(node, list):
        return [canonical_syntax(value) for value in node]
    # repr also handles AST literal bytes, complex numbers, and Ellipsis.
    return repr(node)


def semantic_hash(path: Path) -> str:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    encoded = json.dumps(canonical_syntax(tree), sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def source_hashes(root: Path, expected: dict[str, str]) -> dict[str, str]:
    return {name: semantic_hash(root / name) for name in expected}


def changed_sources(root: Path, expected: dict[str, str]) -> list[str]:
    return [name for name, digest in source_hashes(root, expected).items() if digest != expected[name]]


def publication_guards(tree: ast.Module) -> list[ast.If]:
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == "_analyze_and_publish")
    return [node for node in ast.walk(function) if isinstance(node, ast.If)
            and ast.dump(node.test, include_attributes=False) == GUARD]


def tlc_jar() -> Path:
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "orin-verification"
    cache.mkdir(parents=True, exist_ok=True)
    jar = cache / f"tla2tools-{TLC_VERSION}.jar"
    if jar.exists():
        if hashlib.sha256(jar.read_bytes()).hexdigest() != TLC_SHA256:
            raise RuntimeError(f"TLC checksum mismatch: remove {jar} and retry")
        return jar
    url = f"https://github.com/tlaplus/tlaplus/releases/download/v{TLC_VERSION}/tla2tools.jar"
    print(f"Downloading TLC {TLC_VERSION} (checksum pinned)", flush=True)
    content = subprocess.run(
        ["curl", "--fail", "--location", "--silent", "--show-error",
         "--connect-timeout", "15", "--max-time", "120", url],
        stdout=subprocess.PIPE, check=True, timeout=130,
    ).stdout
    if hashlib.sha256(content).hexdigest() != TLC_SHA256:
        raise RuntimeError("Downloaded TLC checksum does not match the pinned release")
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as staged:
        staged.write(content)
        staged_path = Path(staged.name)
    try:
        staged_path.replace(jar)
    finally:
        staged_path.unlink(missing_ok=True)
    return jar


def run_check(jar: Path, invariant: str, check_lease: bool) -> bool:
    """Return whether the invariant holds; infrastructure/parser failures raise."""
    label = "current source" if check_lease else "scratch source: publication guard removed"
    print(f"\n=== {invariant} [{label}; 2 attempts, 1 recovery] ===", flush=True)
    with tempfile.TemporaryDirectory(prefix="orin-tlc-") as directory:
        work = Path(directory)
        shutil.copy2(HERE / "DocumentJobLease.tla", work / "DocumentJobLease.tla")
        (work / "DocumentJobLease.cfg").write_text(
            "CONSTANTS\n    MaxAttempts = 2\n"
            f"    CheckPublicationLease = {'TRUE' if check_lease else 'FALSE'}\n"
            f"INIT Init\nNEXT Next\nINVARIANT {invariant}\n",
            encoding="utf-8",
        )
        command = [
            "docker", "run", "--rm", "--network", "none", "--read-only",
            "--memory", "512m", "--cpus", "1", "--tmpfs", "/tmp:rw,size=128m",
            "-v", f"{work}:/model", "-v", f"{jar}:/tools/tla2tools.jar:ro", "-w", "/model",
            JAVA_IMAGE, "java", "-Xmx256m", "-XX:+UseParallelGC", "-cp", "/tools/tla2tools.jar",
            "tlc2.TLC", "-workers", "1", "-seed", "1", "-fp", "0", "-deadlock", "-metadir", "/tmp/states",
            "-config", "DocumentJobLease.cfg", "DocumentJobLease.tla",
        ]
        result = subprocess.run(command, text=True, capture_output=True, timeout=180)
        print(result.stdout, end="", flush=True)
        if result.stderr:
            print(result.stderr, end="", file=sys.stderr, flush=True)
        if result.returncode == 0 and "Model checking completed. No error has been found." in result.stdout:
            return True
        if result.returncode == 12 and f"Invariant {invariant} is violated." in result.stdout:
            return False
        raise RuntimeError(f"TLC did not finish a valid invariant check (exit {result.returncode})")


def check_current(jar: Path) -> tuple[bool, bool]:
    results = tuple(run_check(jar, name, True) for name in PROPERTIES)
    for name, holds in zip(PROPERTIES, results):
        print(f"{'PASS' if holds else 'COUNTEREXAMPLE'}: {name}", flush=True)
    return results


def mutation_smoke(jar: Path, expected: dict[str, str]) -> None:
    before = check_current(jar)
    if not before[1]:
        raise RuntimeError("Publication invariant must pass before mutation; review model/source correspondence")
    with tempfile.TemporaryDirectory(prefix="orin-lease-mutation-") as directory:
        scratch = Path(directory)
        for name in expected:
            destination = scratch / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, destination)
        worker = scratch / WORKER
        tree = ast.parse(worker.read_text(encoding="utf-8"))
        guards = publication_guards(tree)
        if len(guards) != 1:
            raise RuntimeError("Expected exactly one source publication guard for the documented mutation")
        target = guards[0]

        class RemoveGuard(ast.NodeTransformer):
            def visit_If(self, node):
                return None if node is target else self.generic_visit(node)

        mutated = ast.fix_missing_locations(RemoveGuard().visit(tree))
        worker.write_text(ast.unparse(mutated) + "\n", encoding="utf-8")
        if changed_sources(scratch, expected) != [WORKER]:
            raise RuntimeError("Source-drift gate failed to identify the real-code scratch mutation")
        # This is a deliberately supported source-to-model mutation, not general Python translation.
        mutated_tree = ast.parse(worker.read_text(encoding="utf-8"))
        if publication_guards(mutated_tree):
            raise RuntimeError("Scratch mutation did not remove the source guard")
        print("PASS: source-drift gate rejects scratch worker.py guard removal", flush=True)
        if run_check(jar, PROPERTIES[1], False):
            raise RuntimeError("Mutation survived: model did not catch removed publication guard")
    after = check_current(jar)
    if before != after:
        raise RuntimeError("Baseline result changed after scratch cleanup")
    print("PASS: real-code scratch mutation detected; baseline restored (existing counterexamples remain findings)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mutation-smoke", action="store_true",
        help="remove the real lease guard in a temp copy and check sensitivity",
    )
    parser.add_argument(
        "--print-source-hashes", action="store_true",
        help="print current semantic hashes; never accept drift automatically",
    )
    args = parser.parse_args()
    expected = json.loads((HERE / "sources.json").read_text(encoding="utf-8"))
    if args.print_source_hashes:
        print(json.dumps(source_hashes(ROOT, expected), indent=2))
        return 0
    changed = changed_sources(ROOT, expected)
    if changed:
        print("MODEL REVIEW REQUIRED: source changed; no verification claim is valid:\n" + "\n".join(changed))
        return 2
    tree = ast.parse((ROOT / WORKER).read_text(encoding="utf-8"))
    if len(publication_guards(tree)) != 1:
        raise RuntimeError("Reviewed model expects exactly one publication lease guard")
    jar = tlc_jar()
    if args.mutation_smoke:
        mutation_smoke(jar, expected)
        return 0
    return 0 if all(check_current(jar)) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, SyntaxError, StopIteration, RuntimeError, subprocess.SubprocessError) as error:
        print(f"VERIFICATION ERROR: {error}", file=sys.stderr)
        sys.exit(2)
