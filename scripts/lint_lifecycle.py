"""Keep direct persisted lifecycle writes with their transition owners."""

import ast
import sys
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "orin" / "app"
FIELDS = {"status", "review_status", "scan_status"}
OWNERS = {
    "jobs.py": {
        "redrive_job": {"status"},
        "_recover_stale_lease": {"status"},
        "_fail_undelivered": {"status"},
        "_release_retry": {"status"},
    },
    "processors/worker.py": {
        "_start_attempt": {"status"},
        "_retire_if_reviewed": {"status"},
        "_process_document": {"status"},
        "_analyze_and_publish": {"review_status"},
        "_mark_queued": {"status"},
        "_mark_terminal": {"status"},
    },
    "api/routes.py": {"update_document": {"review_status"}},
}


class LifecycleWrites(ast.NodeVisitor):
    def __init__(self, path):
        self.path = path
        self.scope = []
        self.violations = []

    def visit_FunctionDef(self, node):
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef

    def visit_Attribute(self, node):
        if isinstance(node.ctx, (ast.Store, ast.Del)) and node.attr in FIELDS:
            owner = ".".join(self.scope)
            if node.attr not in OWNERS.get(self.path, {}).get(owner, ()):
                self.violations.append(
                    f"orin/app/{self.path}:{node.lineno}:{node.col_offset + 1}: "
                    f"LD001 direct {node.attr} write outside its lifecycle owner"
                )
        self.generic_visit(node)


def main():
    failed = False
    for path in sorted(APP.rglob("*.py")):
        visitor = LifecycleWrites(path.relative_to(APP).as_posix())
        visitor.visit(ast.parse(path.read_bytes(), filename=str(path)))
        for violation in visitor.violations:
            print(violation, file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
