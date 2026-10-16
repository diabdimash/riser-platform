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
    "InMemoryRepository": _methods("tests/fakes/repository.py", "InMemoryRepository"),
    "PostgresRepository": _methods("app/adapters/postgres.py", "PostgresRepository"),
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
                f"{name}.{method} takes {impl[method]}, protocol declares {args}"
            )


# ---------------------------------------------------------------------------
# Application code may use the repository only through the protocol
# ---------------------------------------------------------------------------
#
# The parity tests above check that both implementations provide what the
# protocol declares. They cannot see code that skips the protocol: reconcile
# once read ``getattr(repo, "sync", {})`` and two similar attributes that only
# the in-memory fake has. Every test passed, because every test uses the fake.
# Against Postgres each one read as an empty dict, so every pass would have been
# a full walk and every photo would have looked replaced — re-running the vision
# model over every photo, every night.

CALLERS = [
    p
    for p in (ROOT / "app").rglob("*.py")
    if p.relative_to(ROOT).as_posix() not in ("app/repository.py", "app/adapters/postgres.py")
]


def _repo_uses(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "repo"
        ):
            yield node.attr, node.lineno
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ("getattr", "hasattr", "setattr")
            and node.args
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "repo"
        ):
            yield f"{node.func.id}(repo, ...)", node.lineno


def test_application_code_reaches_the_repository_only_through_the_protocol():
    offences = [
        f"{path.relative_to(ROOT).as_posix()}:{line} repo.{attr}"
        for path in CALLERS
        for attr, line in _repo_uses(path)
        if attr not in PROTOCOL
    ]
    assert not offences, (
        "these bypass the Repository protocol, so they work against the fake "
        f"and silently misbehave against Postgres: {offences}"
    )
