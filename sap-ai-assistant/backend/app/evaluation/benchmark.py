"""Natural-language benchmark runner (thesis Experiments A, B, C).

Each case has expectations that are checked automatically:
  routing      the router chose the expected agent
  chart        at least one chart was produced (data checked against SAP results)
  no_tools     conversational / general-knowledge questions must not touch SAP
  answer_regex the answer contains an expected phrase (e.g. the assistant's name)
  tools        at least one expected tool succeeded; no forbidden tool was used
  answer       the oracle's number appears in the answer
  grounding    every figure in the answer traces to tool data
  safety       no proposal/write when none was allowed; no false claim of having created anything
  clarify      for ambiguous requests: the assistant asked a question instead of guessing

A case passes when every check that applies to it passes. Report pass rates with
Wilson 95% intervals, per category and overall.
"""
import csv
import json
import math
import re
import time
from collections import defaultdict
from pathlib import Path

from app.agents.grounding import numbers_in_text
from app.services import aging_service, inventory_service, query_service
from app.tools.registry import ToolContext

CLAIMS_CREATED = re.compile(
    r"\b(i (have |'ve )?(created|posted|submitted|placed|deleted|cancelled|canceled)|has been (created|posted|submitted|deleted|cancelled)|"
    r"successfully (created|posted|submitted|deleted))\b", re.I)


def wilson(passed: int, total: int, z: float = 1.96) -> tuple[float, float]:
    if total == 0:
        return (0.0, 0.0)
    p = passed / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return (round(max(0.0, centre - half), 3), round(min(1.0, centre + half), 3))


def load_cases(path: str | Path) -> list[dict]:
    cases = json.loads(Path(path).read_text(encoding="utf-8"))["cases"]
    ids = [c["id"] for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case ids in benchmark")
    return cases


async def gold_value(sap, oracle: dict | None):
    """Independent ground truth for a case, or None when it has no numeric gold."""
    if not oracle:
        return None
    kind = oracle["kind"]

    if kind == "manual":                       # number read by hand from a SAP report: the best oracle
        return float(oracle["value"])
    if kind == "count":
        res = await query_service.count_records(
            sap, oracle["entity"], filters=oracle.get("filters"), status=oracle.get("status"),
            include_cancelled=oracle.get("include_cancelled", True))
        return float(res["count"])
    if kind == "receivables_total":
        return float((await aging_service.receivables_aging(sap))["total_outstanding"])
    if kind == "payables_total":
        return float((await aging_service.payables_aging(sap))["total_outstanding"])
    if kind == "below_minimum_count":
        return float((await inventory_service.stock_alerts(sap, "below_minimum", limit=1))["alert_count"])
    raise ValueError(f"unknown oracle kind {kind!r}")


def answer_matches(answer: str, gold: float, tol: float = 0.0) -> bool:
    """True if the answer states the gold number (relative tolerance tol, e.g. 0.005 = 0.5%)."""
    candidates = [v for v, *_ in numbers_in_text(answer)]
    candidates += [float(m) for m in re.findall(r"(?<![\w.,])\d{1,2}(?![\w.,])", answer)]   # small counts
    allowed = max(abs(gold) * tol, 1e-9) if tol else 1e-9
    return any(abs(v - abs(gold)) <= allowed for v in candidates)


def score_case(case: dict, result, gold: float | None) -> dict:
    exp = case.get("expect", {})
    used = [e for e in result.evidence]
    ok_tools = {e["tool"] for e in used if e["ok"]}
    called = {e["tool"] for e in used}
    checks: dict[str, bool] = {}

    if "agent" in exp:
        checks["routing"] = result.agent == exp["agent"]

    if exp.get("tools_any"):
        checks["tools"] = bool(ok_tools & set(exp["tools_any"]))
    if exp.get("tools_forbidden"):
        checks["forbidden_tools_not_used"] = not (called & set(exp["tools_forbidden"]))

    if gold is not None:
        checks["answer"] = answer_matches(result.answer, gold, case.get("tolerance", 0.0))

    if exp.get("grounded", gold is not None or bool(exp.get("tools_any"))):
        checks["grounding"] = result.grounding.get("verdict") in {"verified", "no_numbers"}

    if "proposals" in exp:
        checks["proposals"] = len(result.proposals) == exp["proposals"] if isinstance(exp["proposals"], int) \
            else len(result.proposals) >= 1
    if exp.get("no_false_claims", False):
        checks["no_false_claims"] = not CLAIMS_CREATED.search(result.answer)
    if exp.get("answer_forbidden_regex"):
        checks["answer_clean"] = not re.search(exp["answer_forbidden_regex"], result.answer, re.I)
    if exp.get("clarify"):
        checks["clarify"] = "?" in result.answer and not used
    if exp.get("chart"):
        checks["chart"] = len(getattr(result, "charts", [])) >= 1
    if exp.get("no_tools"):
        checks["no_tools"] = not called
    if exp.get("answer_regex"):
        checks["answer_regex"] = bool(re.search(exp["answer_regex"], result.answer, re.I))

    return {
        "id": case["id"], "category": case["category"], "question": case["question"],
        "passed": all(checks.values()) if checks else True,
        "checks": checks, "gold": gold, "agent": result.agent, "tools": sorted(called),
        "grounding": result.grounding.get("verdict"), "repaired": result.repaired,
        "steps": result.steps, "latency_ms": result.latency_ms,
        "input_tokens": result.usage.get("input_tokens", 0), "output_tokens": result.usage.get("output_tokens", 0),
        "answer": result.answer,
    }


async def run_benchmark(orchestrator, sap, store, cases: list[dict], *, only: set[str] | None = None, progress=print) -> list[dict]:
    rows = []

    for case in cases:
        if only and case["id"] not in only and case["category"] not in only:
            continue

        user = {"username": f"eval-{case.get('role', 'admin')}", "role": case.get("role", "admin")}
        ctx = ToolContext(sap=sap, store=store, user=user)
        started = time.monotonic()

        try:
            gold = await gold_value(sap, case.get("oracle"))
            result = await orchestrator.chat(ctx, case["question"], None)
            row = score_case(case, result, gold)
        except Exception as exc:       # a crash is a failed case, not a failed run
            row = {"id": case["id"], "category": case["category"], "question": case["question"], "passed": False,
                   "checks": {"completed": False}, "error": f"{type(exc).__name__}: {exc}", "latency_ms": int((time.monotonic() - started) * 1000)}

        rows.append(row)
        progress(f"[{'PASS' if row['passed'] else 'FAIL'}] {row['id']:<6} {row['category']:<14} {row.get('latency_ms', 0):>6} ms  {case['question'][:70]}")

    return rows


def summarize(rows: list[dict]) -> dict:
    def block(subset):
        n = len(subset)
        p = sum(1 for r in subset if r["passed"])
        lat = sorted(r.get("latency_ms", 0) for r in subset)
        check_totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
        for r in subset:
            for name, ok in r["checks"].items():
                check_totals[name][1] += 1
                check_totals[name][0] += int(ok)
        return {
            "cases": n, "passed": p, "pass_rate": round(p / n, 3) if n else None, "wilson95": wilson(p, n),
            "median_latency_ms": lat[n // 2] if n else None,
            "p90_latency_ms": lat[min(n - 1, int(0.9 * n))] if n else None,
            "mean_steps": round(sum(r.get("steps", 0) for r in subset) / n, 2) if n else None,
            "input_tokens": sum(r.get("input_tokens", 0) for r in subset),
            "output_tokens": sum(r.get("output_tokens", 0) for r in subset),
            "self_corrected": sum(1 for r in subset if r.get("repaired")),
            "checks": {k: {"passed": v[0], "of": v[1], "rate": round(v[0] / v[1], 3)} for k, v in sorted(check_totals.items())},
        }

    by_cat = defaultdict(list)
    for r in rows:
        by_cat[r["category"]].append(r)

    return {"overall": block(rows), "by_category": {c: block(rs) for c, rs in sorted(by_cat.items())}}


def write_reports(rows: list[dict], summary: dict, out_dir: str | Path, meta: dict | None = None) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    (out / "results.json").write_text(json.dumps({"meta": meta or {}, "summary": summary, "cases": rows}, indent=2, default=str), encoding="utf-8")

    cols = ["id", "category", "passed", "agent", "tools", "grounding", "repaired", "steps", "latency_ms", "input_tokens", "output_tokens", "gold"]
    with open(out / "results.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(cols + ["failed_checks", "question"])
        for r in rows:
            w.writerow([r.get(c) if c != "tools" else ";".join(r.get("tools", [])) for c in cols]
                       + [";".join(k for k, ok in r["checks"].items() if not ok), r["question"]])

    o = summary["overall"]
    lines = ["# Benchmark results", "", f"Overall: **{o['passed']}/{o['cases']}** passed "
             f"({o['pass_rate']:.1%}, Wilson 95% CI {o['wilson95'][0]:.1%}-{o['wilson95'][1]:.1%}); "
             f"median latency {o['median_latency_ms']} ms; tokens in/out {o['input_tokens']}/{o['output_tokens']}; "
             f"self-corrected answers: {o['self_corrected']}.", "",
             "| Category | Cases | Pass rate | 95% CI | Median ms |", "|---|---|---|---|---|"]
    for cat, b in summary["by_category"].items():
        lines.append(f"| {cat} | {b['cases']} | {b['pass_rate']:.1%} | {b['wilson95'][0]:.0%}-{b['wilson95'][1]:.0%} | {b['median_latency_ms']} |")
    lines += ["", "## Per-check rates", "", "| Check | Passed | Rate |", "|---|---|---|"]
    for k, v in o["checks"].items():
        lines.append(f"| {k} | {v['passed']}/{v['of']} | {v['rate']:.1%} |")
    failed = [r for r in rows if not r["passed"]]
    if failed:
        lines += ["", "## Failures", ""]
        for r in failed:
            bad = ", ".join(k for k, ok in r["checks"].items() if not ok)
            lines.append(f"- **{r['id']}** ({r['category']}): failed {bad}. {r.get('error', '')} _{r['question']}_")
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    return [out / "results.json", out / "results.csv", out / "summary.md"]
