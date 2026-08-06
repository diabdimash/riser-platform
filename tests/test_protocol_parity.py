"""The two repository implementations must present the same interface.

Neither can be type-checked against the Protocol at runtime — the in-memory one
is duck-typed and the Postgres one cannot even be imported without psycopg
installed. So this compares the source directly.

It exists because the drift is silent: a method added to one implementation and
not the other passes every test that uses the fake, and fails only in
production. That is precisely the failure the seam is supposed to prevent, so
the seam itself is worth a test.
"""

import ast
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _methods(path, cls):
    tree = ast.parse((ROOT / path).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == cls:
            return {
                n.name: [a.arg for a in n.args.args[1:]]
                for n in node.body
                if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")
            }
    raise AssertionError(f"{cls} not found in {path}")


PROTOCOL = _methods("app/repository.py", "Repository")
IMPLEMENTATIONS = {
    "InMemoryRepository": _methods("app/repository.py", "InMemoryRepository"),
    "PostgresRepository": _methods("app/postgres.py", "PostgresRepository"),
}


def test_the_protocol_is_not_empty():
    assert len(PROTOCOL) >= 10


def test_every_implementation_covers_the_protocol():
    for name, impl in IMPLEMENTATIONS.items():
        missing = sorted(set(PROTOCOL) - set(impl))
        assert not missing, f"{name} is missing {missing}"


def test_signatures_agree_with_the_protocol():
    for name, impl in IMPLEMENTATIONS.items():
        for method, args in sorted(PROTOCOL.items()):
            assert impl[method] == args, (
                f"{name}.{method} takes {impl[method]}, "
                f"protocol declares {args}"
            )
