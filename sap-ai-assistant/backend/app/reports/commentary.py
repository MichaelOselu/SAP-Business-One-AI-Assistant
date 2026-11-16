"""Plain-language highlights for a finished report. Rule-based on purpose: every sentence is computed from the
report's own figures, so nothing can be invented. (The 'Ask MIKE' button is for open-ended explanation.)"""

ATTENTION = ("overdue", "late", "below", "stock-out", "stockout", "anomal", "duplicate", "unusual", "expiring", "shortage", "issues", "negative")
SHARE_KEYS = ("share", "share_pct")


def _fmt(v, kind) -> str:
    if v is None:
        return "n/a"
    if kind == "pct":
        return f"{v:,.1f}%"
    if kind == "days":
        return f"{v:,.1f} days"
    if kind == "money":
        return f"{v:,.0f}"
    if isinstance(v, float):
        return f"{v:,.2f}"
    return f"{v:,}" if isinstance(v, int) else str(v)


def highlights(result: dict, limit: int = 5) -> list[str]:
    out: list[str] = []
    kpis = [k for k in result.get("kpis", []) if k.get("value") is not None]

    moved = sorted((k for k in kpis if k.get("change_pct") is not None and abs(k["change_pct"]) >= 5 and isinstance(k["value"], (int, float))),
                   key=lambda k: -abs(k["change_pct"]))
    for k in moved[:2]:
        way = "up" if k["change_pct"] > 0 else "down"
        basis = k.get("hint") or "compared with the previous period"
        out.append(f"{k['label']} is {way} {abs(k['change_pct']):,.1f}% ({basis}), at {_fmt(k['value'], k['format'])}.")

    for t in result.get("tables", [])[:3]:
        key = next((c["key"] for c in t["columns"] if c["key"] in SHARE_KEYS), None)
        label = next((c["key"] for c in t["columns"] if c["type"] == "text"), None)
        rows = t.get("rows") or []
        if key and label and len(rows) >= 3:
            vals = [r.get(key) for r in rows if isinstance(r.get(key), (int, float))]
            if vals and vals[0] is not None:
                top3 = sum(vals[:3])
                s = f"{t['title']}: {rows[0].get(label)} leads with {vals[0]:,.1f}%"
                if top3 >= 50:
                    s += f"; the top three together account for {top3:,.0f}%"
                out.append(s + ".")
                break

    for k in kpis:
        if any(w in k["label"].lower() for w in ATTENTION) and isinstance(k["value"], (int, float)) and k["value"] > 0 and len(out) < limit:
            out.append(f"Needs attention: {k['label']} is {_fmt(k['value'], k['format'])}.")

    for k in kpis:
        if k["label"] in ("Gross margin", "On-time rate", "Win rate") and isinstance(k["value"], (int, float)) and len(out) < limit:
            out.append(f"{k['label']} is {_fmt(k['value'], k['format'])}.")

    if not out and not any(t.get("rows") for t in result.get("tables", [])) and not kpis:
        out.append("There is no activity to report for these settings.")
    for w in result.get("warnings", [])[:1]:
        out.append(f"Data note: {w}")
    return out[:limit]
