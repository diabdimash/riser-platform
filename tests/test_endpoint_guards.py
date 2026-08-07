"""Every project-scoped endpoint must be authenticated and membership-checked.

This exists because three endpoints were silently unauthenticated for two
phases. They were written before sign-in existed, worked perfectly, and had
passing tests — nothing about them looked wrong. The gap was only visible by
asking the question of every route at once.

Authentication alone is insufficient and that is the subtle part: the backend
connects as the service role and bypasses row-level security, so a valid token
belonging to anybody would otherwise reach every project in the database.
"""

import ast
import pathlib

API = pathlib.Path(__file__).resolve().parent.parent / "app" / "api.py"


def _routes():
    tree = ast.parse(API.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for d in node.decorator_list:
            if isinstance(d, ast.Call) and d.args:
                path = getattr(d.args[0], "value", None)
                if isinstance(path, str):
                    yield path, node


PROJECT_ROUTES = [(p, n) for p, n in _routes() if "{project_id}" in p]


def test_there_are_project_scoped_routes_to_check():
    assert len(PROJECT_ROUTES) >= 5


def test_every_project_route_requires_a_signed_in_operator():
    unguarded = [
        path for path, node in PROJECT_ROUTES
        if "current_operator" not in ast.unparse(node)
    ]
    assert not unguarded, f"no authentication on: {unguarded}"


def test_every_project_route_checks_membership():
    """A token proves who you are, never which projects you may see."""
    unchecked = [
        path for path, node in PROJECT_ROUTES
        if "require_member" not in ast.unparse(node)
        and "NotAMember" not in ast.unparse(node)
    ]
    assert not unchecked, f"no membership check on: {unchecked}"
