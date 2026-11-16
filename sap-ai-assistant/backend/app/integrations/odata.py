"""Safe OData query building.

Nothing here accepts a raw $filter string. Callers pass structured
conditions; field names are validated against an identifier pattern and
values are escaped. This is what lets an LLM tool build queries without
being able to inject arbitrary OData.
"""
import re
from datetime import date

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
_KEY_STR = re.compile(r"^[A-Za-z0-9_\-\.\/ ]{1,64}$")
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

OPERATORS = {"eq", "ne", "gt", "ge", "lt", "le", "contains", "startswith"}


class QueryError(ValueError):
    """Invalid user/LLM-supplied query input (maps to HTTP 400)."""


def ident(name: str) -> str:
    if not _IDENT.match(name or ""):
        raise QueryError(f"Invalid field name: {name!r}")
    return name


def quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def literal(value: str) -> str:
    """Render a value: numbers and ISO dates/booleans stay typed, the rest are quoted strings."""
    v = str(value).strip()

    if _NUMBER.match(v):
        return v

    if _DATE.match(v):
        return quote(v)

    if v.lower() in {"true", "false"}:
        return v.lower()

    return quote(v)


def condition(field: str, op: str, value: str, *, v2: bool = True) -> str:
    field = ident(field)
    op = op.lower()

    if op not in OPERATORS:
        raise QueryError(
            f"Unsupported operator {op!r}. Use one of: {', '.join(sorted(OPERATORS))}"
        )

    if op in {"contains", "startswith"}:
        text = quote(value)
        if op == "contains":
            return f"contains({field},{text})" if v2 else f"substringof({text},{field})"
        return f"startswith({field},{text})"

    return f"{field} {op} {literal(value)}"


def parse_condition(text: str, *, v2: bool = True) -> str:
    """Parse 'Field op value' (e.g. 'DocTotal gt 1000', "CardName contains ltd")."""
    parts = (text or "").strip().split(None, 2)

    if len(parts) != 3:
        raise QueryError(
            f"Bad filter {text!r}. Use the form 'Field operator value', "
            "e.g. 'DocTotal gt 1000'."
        )

    return condition(parts[0], parts[1], parts[2], v2=v2)


def date_range(field: str, start: date | str | None, end: date | str | None) -> list[str]:
    out = []
    field = ident(field)

    if start:
        out.append(f"{field} ge {quote(_iso(start))}")
    if end:
        out.append(f"{field} le {quote(_iso(end))}")

    return out


def _iso(d) -> str:
    return d.isoformat() if hasattr(d, "isoformat") else str(d)


def key_literal(key: str, key_type: str) -> str:
    """Render the key inside Entity(<key>) for GET-by-key."""
    if key_type == "int":
        if not re.fullmatch(r"\d{1,12}", key or ""):
            raise QueryError("This entity needs a numeric key.")
        return key

    if not _KEY_STR.match(key or ""):
        raise QueryError("Invalid key.")

    return quote(key)


def select_clause(fields: str | None) -> str | None:
    if not fields:
        return None

    cleaned = [ident(f.strip()) for f in fields.split(",") if f.strip()]
    return ",".join(cleaned) if cleaned else None


def orderby_clause(text: str | None) -> str | None:
    """'DocDate desc,CardCode' -> validated $orderby."""
    if not text:
        return None

    parts = []

    for chunk in text.split(","):
        bits = chunk.strip().split()

        if not bits or len(bits) > 2:
            raise QueryError(f"Bad orderby: {chunk!r}")

        direction = bits[1].lower() if len(bits) == 2 else "asc"

        if direction not in {"asc", "desc"}:
            raise QueryError(f"Bad sort direction: {direction!r}")

        parts.append(f"{ident(bits[0])} {direction}")

    return ",".join(parts)
