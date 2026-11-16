"""Numeric grounding check: is every figure in the answer backed by tool data?

A figure counts as grounded when it
  * appears in a tool result (within display-rounding tolerance), or
  * is derivable from two tool-result numbers (sum, difference, product, ratio, percentage), or
  * equals the sum of a field over a list of results, or a list length, or
  * appears in the user's own question.

This does not prove an answer correct, but it catches the typical LLM failure
of stating a plausible number it never retrieved. Report fields:
checked, grounded, ungrounded[], score, verdict.
"""
import re
from bisect import bisect_left

_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}:\d{2}(?::\d{2})?\b")
_NUM = re.compile(r"(?<![\w.])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s?(%|[kKmM]\b|bn\b)?")
_ORDINAL = re.compile(r"^\s*(?:[-*]\s*)?\d+[.)]\s", re.M)

MAX_DERIVE_BASE = 150


def _parse(token: str):
    """-> (value, decimals, is_abbreviated) or None"""
    m = _NUM.fullmatch(token.strip())
    if not m:
        return None

    suffix = m.group(1)
    raw = re.sub(r"[%kKmM]|bn|\s", "", token).replace(",", "")
    try:
        value = abs(float(raw))
    except ValueError:
        return None

    decimals = len(raw.split(".")[1]) if "." in raw else 0
    abbreviated = False

    if suffix:
        s = suffix.lower()
        if s == "k":
            value *= 1e3; abbreviated = True
        elif s == "m":
            value *= 1e6; abbreviated = True
        elif s == "bn":
            value *= 1e9; abbreviated = True

    return value, decimals, abbreviated


def numbers_in_text(text: str) -> list[tuple[float, int, bool, str]]:
    """(value, decimals, abbreviated, context) for each figure worth checking."""
    cleaned = _DATE.sub(" ", text)
    cleaned = _ORDINAL.sub(lambda m: " " * len(m.group(0)), cleaned)
    out = []

    for m in _NUM.finditer(cleaned):
        parsed = _parse(m.group(0))
        if not parsed:
            continue
        value, decimals, abbr = parsed

        is_plain_int = decimals == 0 and not m.group(1)
        if is_plain_int and value < 3:                    # "one or two", "1 customer"
            continue
        if is_plain_int and 1990 <= value <= 2100 and "," not in m.group(0):   # years
            continue

        start = max(0, m.start() - 25)
        out.append((value, decimals, abbr, cleaned[start:m.end() + 15].strip()))

    return out


class EvidenceNumbers:
    def __init__(self):
        self.base: list[float] = []
        self.derived: list[float] = []
        self._sums: dict[str, float] = {}
        self._sorted: list[float] | None = None

    def add(self, obj):
        self._walk(obj)
        self._sorted = None

    def add_text(self, text: str):
        for value, *_ in numbers_in_text(text):
            self.base.append(value)
        self._sorted = None

    def _walk(self, obj, key=None):
        if isinstance(obj, bool) or obj is None:
            return
        if isinstance(obj, (int, float)):
            v = abs(float(obj))
            self.base.append(v)
            if key:
                self._sums[key] = self._sums.get(key, 0.0) + float(obj)
        elif isinstance(obj, str):
            for value, *_ in numbers_in_text(obj):
                self.base.append(value)
        elif isinstance(obj, list):
            self.base.append(float(len(obj)))
            for v in obj:
                self._walk(v, key)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                self._walk(v, k)

    def finalize(self):
        self.derived = [abs(v) for v in self._sums.values()]
        uniq = sorted({round(v, 6) for v in self.base + self.derived})
        self._sorted = uniq
        self._base_unique = sorted({round(v, 6) for v in self.base})[:MAX_DERIVE_BASE]

    def _near(self, target: float, tol: float) -> bool:
        arr = self._sorted
        i = bisect_left(arr, target)
        for j in (i - 1, i, i + 1):
            if 0 <= j < len(arr) and abs(arr[j] - target) <= tol:
                return True
        return False

    def supports(self, value: float, decimals: int, abbreviated: bool) -> bool:
        if self._sorted is None:
            self.finalize()

        half = 0.5 * 10 ** (-decimals)          # display rounding of the answer's figure
        slack = 0.005                           # evidence itself is usually rounded to 2 dp

        # 1. direct match (relative slack when the answer used k / M / bn)
        direct = max(half, 0.006 * value if abbreviated else 0.0) + 1e-9
        if self._near(value, direct + slack):
            return True

        # 2. derivable from one evidence number and one other: solve for the other number
        #    and look it up. Skipped for small plain integers, where coincidences are common.
        if decimals == 0 and not abbreviated and value < 20:
            return False

        for a in self._base_unique:
            candidates = [
                (value - a, half),                                   # value = a + b
                (a - value, half),                                   # value = a - b
                (value + a, half),                                   # value = b - a
                (value * a, half * a),                               # value = b / a
                (value / a if a else -1, half / a if a else 0),      # value = a * b
                (a / value if value else -1, half * a / value ** 2 if value else 0),   # value = a / b
                (100 * a / value if value else -1, half * 100 * a / value ** 2 if value else 0),  # value = a/b*100
                (100 * value / a if a else -1, half * 100 / a if a else 0),            # value = a*b/100
            ]
            for target, sens in candidates:
                if target >= 0 and self._near(target, sens + slack):
                    return True

        return False


def _decimals(value: float) -> int:
    text = f"{value:.6f}".rstrip("0")
    return len(text.split(".")[1]) if "." in text else 0


def check_chart_args(args: dict, tool_results: list) -> str | None:
    """Reject chart values that were not retrieved from SAP. Returns a message for the model, or None."""
    if not tool_results:
        return ("No SAP data has been retrieved in this conversation yet. Retrieve the data with the tools "
                "first, then create the chart from those figures.")
    ev = EvidenceNumbers()
    for data in tool_results:
        ev.add(data)
    ev.finalize()
    bad = []
    for series in (args or {}).get("series") or []:
        for v in series.get("values") or []:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                continue
            v = abs(float(v))
            if v < 3 and v == int(v):          # 0, 1, 2: coincidences are too common to check
                continue
            if not ev.supports(v, min(_decimals(v), 2), False):
                bad.append(v)
    if bad:
        shown = ", ".join(f"{b:g}" for b in bad[:6])
        return (f"These chart values do not appear in the retrieved SAP data: {shown}. "
                "Use the exact figures from the tool results (or retrieve them first).")
    return None


def check_answer(answer: str, tool_results: list, question: str = "", expect_data: bool = False) -> dict:
    if not tool_results and not expect_data:
        # No SAP data was used: a general / conversational answer. Say so instead of "verifying".
        return {"checked": 0, "grounded": 0, "ungrounded": [], "score": 1.0, "verdict": "general"}
    ev = EvidenceNumbers()
    for data in tool_results:
        ev.add(data)
    if question:
        ev.add_text(question)
    ev.finalize()

    found = numbers_in_text(answer)

    if not found:
        return {"checked": 0, "grounded": 0, "ungrounded": [], "score": 1.0, "verdict": "no_numbers"}

    ungrounded, ok = [], 0
    for value, decimals, abbr, context in found:
        if ev.supports(value, decimals, abbr):
            ok += 1
        else:
            ungrounded.append({"value": value, "context": context})

    return {
        "checked": len(found),
        "grounded": ok,
        "ungrounded": ungrounded[:10],
        "score": round(ok / len(found), 3),
        "verdict": "verified" if not ungrounded else "review",
    }
