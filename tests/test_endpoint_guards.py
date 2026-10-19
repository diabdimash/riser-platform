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
        path for path, node in PROJECT_ROUTES if "current_operator" not in ast.unparse(node)
    ]
    assert not unguarded, f"no authentication on: {unguarded}"


def test_every_project_route_checks_membership():
    """A token proves who you are, never which projects you may see.

    Either the route checks the role itself, or it calls a service function
    that does and translates the refusal (which the next test guarantees).
    """
    unchecked = [
        path
        for path, node in PROJECT_ROUTES
        if "require_role" not in ast.unparse(node) and "AccessDenied" not in ast.unparse(node)
    ]
    assert not unchecked, f"no membership check on: {unchecked}"


# ---------------------------------------------------------------------------
# Roles, at the service layer (ADR-0014)
# ---------------------------------------------------------------------------

APP = API.parent
# Every module that acts for a named operator.
CORE = [
    *sorted((APP / "inspection").glob("*.py")),
    APP / "merit.py",
    APP / "drive_sync.py",
    APP / "access.py",
    APP / "projects.py",
    APP / "scratch.py",
    *sorted((APP / "reports").glob("*.py")),
]
ROLE_NAMES = ("viewer", "editor", "reviewer", "admin")


def _operator_facing_functions():
    """Public service functions that act for a named operator."""
    for path in CORE:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if (
                isinstance(node, ast.FunctionDef)
                and not node.name.startswith("_")
                and "operator_id" in [a.arg for a in node.args.args]
            ):
                yield f"{path.name}:{node.name}", node


def _literal_role_calls(node):
    return [
        c.args[3].value
        for c in ast.walk(node)
        if isinstance(c, ast.Call)
        and getattr(c.func, "attr", getattr(c.func, "id", None))
        in ("require_role", "checked_access")
        and len(c.args) >= 4
        and isinstance(c.args[3], ast.Constant)
    ]


def _role_helpers():
    """Every function that checks a literal role, directly or through others.

    Followed to a fixed point, so a function that hands off to one that
    checks (save_findings -> correct_joint -> joint_for_editing) counts.
    """
    bodies = {}
    for path in CORE:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                bodies[node.name] = node
    roles = {n: _literal_role_calls(b) for n, b in bodies.items()}
    changed = True
    while changed:
        changed = False
        for name, node in bodies.items():
            if roles[name]:
                continue
            for c in ast.walk(node):
                if isinstance(c, ast.Call):
                    callee = getattr(c.func, "attr", getattr(c.func, "id", None))
                    if callee != name and roles.get(callee):
                        roles[name] = list(roles[callee])
                        changed = True
                        break
    return {n: r for n, r in roles.items() if r}


def _required_roles(node):
    """Literal roles checked directly, or through functions that check one."""
    roles = _literal_role_calls(node)
    helpers = _role_helpers()
    for c in ast.walk(node):
        if isinstance(c, ast.Call):
            name = getattr(c.func, "attr", getattr(c.func, "id", None))
            if name != node.name:
                roles += helpers.get(name, [])
    return roles


def _checks_system_admin(node):
    """Creating a project needs a company-wide role, not a project one."""
    return "is_system_admin(" in ast.unparse(node)


def test_every_operator_facing_function_names_its_minimum_role():
    """No default to forget: each says which role it needs, as a literal."""
    missing = [
        n
        for n, node in _operator_facing_functions()
        if n.split(":")[1]
        not in (
            # The guards themselves.
            "require_role",
            "checked_access",
            "role_allows",
            # Called only after the caller has checked; also unattended.
            "rebuild_if_complete",
            "extract_photo",
            "read_photo",
            "generate_sheets",
            # The writes behind a checked change; also used by the CLI.
            "record_project",
            "record_role",
            "file_report",
        )
        and not _required_roles(node)
        and not _checks_system_admin(node)
    ]
    assert not missing, f"no role check in: {missing}"


def test_changes_need_more_than_a_viewer():
    """Viewer means read-only. A function that writes and asks only for
    viewer has handed edit rights to everyone in the project."""
    writers = (
        "add_extraction",
        "add_sheet",
        "set_claim",
        "release_claim",
        "approve_sheets",
        "set_project_merit_site",
        "set_joint_serial",
        "start_merit_upload",
        "add_member",
        "remove_member",
        "set_project_autonomy",
    )
    lax = [
        n
        for n, node in _operator_facing_functions()
        if any(f".{w}(" in ast.unparse(node) for w in writers) and "viewer" in _required_roles(node)
    ]
    assert not lax, f"these write but only require viewer: {lax}"


# ---------------------------------------------------------------------------
# The pages (ADR-0015)
# ---------------------------------------------------------------------------

WEB = APP / "web"
PUBLIC_PAGES = {"/", "/login", "/auth/google", "/auth/callback", "/logout"}


def _page_routes():
    """Every route in every module of the web package."""
    for module in sorted(WEB.glob("*.py")):
        yield from _routes_in(module)


def _routes_in(module):
    tree = ast.parse(module.read_text(encoding="utf-8"))
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        for d in node.decorator_list:
            if (
                isinstance(d, ast.Call)
                and isinstance(d.func, ast.Attribute)
                and d.args
                and isinstance(d.args[0], ast.Constant)
            ):
                yield d.func.attr, d.args[0].value, node


def test_there_are_pages_to_check():
    assert len(list(_page_routes())) >= 15


def test_every_page_but_sign_in_needs_a_signed_in_operator():
    open_pages = [
        path
        for _, path, node in _page_routes()
        if path not in PUBLIC_PAGES and "web_operator" not in ast.unparse(node)
    ]
    assert not open_pages, f"pages anyone can open: {open_pages}"


def test_every_project_page_checks_the_role():
    unchecked = [
        path
        for _, path, node in _page_routes()
        if "{project_id}" in path and "require_page_role(" not in ast.unparse(node)
    ]
    assert not unchecked, f"project pages without a role check: {unchecked}"


def test_every_change_must_come_from_our_own_pages():
    """Cookies travel with any site's form; same_origin is what stops that."""
    unguarded = [
        path
        for method, path, node in _page_routes()
        if method in ("post", "put", "patch", "delete") and "same_origin" not in ast.unparse(node)
    ]
    assert not unguarded, f"state-changing pages without the origin check: {unguarded}"
