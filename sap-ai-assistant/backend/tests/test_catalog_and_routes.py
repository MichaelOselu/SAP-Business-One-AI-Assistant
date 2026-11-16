import ast
from pathlib import Path

from app.integrations.catalog import CATALOG

APP = Path(__file__).resolve().parents[1] / "app"


def _list_routes():
    """Read LIST_ROUTES from lists.py without importing FastAPI."""
    tree = ast.parse((APP / "api" / "lists.py").read_text())
    for node in tree.body:
        if isinstance(node, ast.Assign) and node.targets[0].id == "LIST_ROUTES":
            return ast.literal_eval(node.value)
    raise AssertionError("LIST_ROUTES not found")


LIST_ROUTES = _list_routes()


def test_catalog_entries_are_well_formed():
    for e in CATALOG.values():
        assert e.key_type in {"int", "str"}, e.slug
        assert e.entity and e.group, e.slug
        if e.is_document and e.default_select:
            assert "DocEntry" in e.default_select or e.entity.startswith("Inventory"), e.slug


def test_every_list_route_points_at_a_catalog_entity():
    for path, slug, _tag in LIST_ROUTES:
        assert slug in CATALOG, f"{path} -> unknown slug {slug}"


def _decorated_routes(file: Path, prefix: str):
    tree = ast.parse(file.read_text())
    out = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in node.decorator_list:
                if (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)
                        and d.func.attr in {"get", "post", "put", "patch", "delete"}
                        and d.args and isinstance(d.args[0], ast.Constant)):
                    out.append((d.func.attr.upper(), prefix + d.args[0].value, node.name))
    return out


def test_no_duplicate_routes_or_function_names_in_sap_py():
    routes = _decorated_routes(APP / "api" / "sap.py", "/api/sap")
    keys = [(m, p) for m, p, _ in routes]
    assert len(keys) == len(set(keys)), "duplicate route in sap.py"

    names = [n for _, _, n in routes]
    assert len(names) == len(set(names)), "duplicate handler name in sap.py"


def test_new_routes_do_not_collide_with_existing_ones():
    existing = {(m, p) for m, p, _ in _decorated_routes(APP / "api" / "sap.py", "/api/sap")}
    new = set()
    for f in ("explorer.py", "analytics.py"):
        new |= {(m, p) for m, p, _ in _decorated_routes(APP / "api" / f, "/api/sap")}
    new |= {("GET", "/api/sap" + path) for path, _, _ in LIST_ROUTES}

    assert not (existing & new), existing & new
