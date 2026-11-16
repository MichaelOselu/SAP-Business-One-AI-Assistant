"""The agent loop.

route -> build prompt + restricted tools -> (LLM <-> tools)* -> grounding check
      -> optional one-shot repair if figures are unsupported -> persist + audit.
"""
import json
import re
import logging
import time
from dataclasses import dataclass, field

from app.agents import grounding, proposal_guard
from app.agents.profiles import PROFILES, build_system_prompt
from app.agents.router import expects_company_data, route
from app.core.config import settings
from app.llm.base import LLMError, ToolCall
from app.tools.registry import ToolContext, ToolRegistry, shrink, summarize

log = logging.getLogger(__name__)

STEP_LIMIT_NOTICE = (
    "Step limit reached. Answer now using ONLY the data already retrieved, and say clearly what is missing."
)
REPAIR_NOTICE = (
    "Your answer contains figures that do not appear in the tool results: {values}. "
    "Rewrite the answer using only retrieved data. If you need more data, call the tools. "
    "Do not repeat the unsupported figures."
)


FINAL_NOTICE = ("Write the answer now from the data you retrieved. Give the figures in a compact table if the user asked "
                "for one, state the period, and say plainly what is missing. Do not call tools.")


def report_hint(message: str) -> str:
    """Name the ready-made report(s) a request clearly asks for, so the model starts from them instead of
    improvising with raw queries (which is how a plain 'profit and loss per month' once got 'not available')."""
    from app.reports.engine import REPORTS
    text = " " + re.sub(r"[^a-z0-9&]+", " ", message.lower()) + " "
    scored = []
    for r in REPORTS.values():
        hits = [t for t in (*r.tags, re.sub(r"\(.*?\)", "", r.title).strip().lower()) if (" " in t or t in ("p&l", "pnl", "headcount")) and f" {t} " in text]
        if hits:
            scored.append((len(hits), r.id, r.title))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if not scored:
        return ""
    names = "; ".join(f"{rid} ({title})" for _, rid, title in scored[:2])
    return ("\n\nThe request matches a ready-made report: " + names + ". Call run_report with that report_id FIRST "
            "(pass period=this_year, last_year, this_month, ... as asked) and build the answer, table and any chart from its "
            "tables and chart_data. Do not say something is unavailable before that report has been run.")


def _plain_summary(tool_data: list) -> str:
    """Last resort: show the first report's own figures, so the person never gets an empty reply."""
    for d in reversed(tool_data):
        if isinstance(d, dict) and d.get("kpis") is not None and d.get("tables") is not None:
            lines = [f"Here is what SAP returned for {d.get('report')}" + (f" ({d['period']})" if d.get("period") else "") + ":"]
            lines += [f"- {k['label']}: {k['value']:,.2f}" if isinstance(k["value"], (int, float)) else f"- {k['label']}: {k['value']}" for k in d["kpis"][:8]]
            t = next((t for t in d["tables"] if t["rows"]), None)
            if t:
                cols = t["columns"]
                lines += ["", "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
                lines += ["| " + " | ".join("" if v is None else (f"{v:,.2f}" if isinstance(v, float) else str(v)) for v in row) + " |" for row in t["rows"]]
            return "\n".join(lines)
    return ""


@dataclass
class ChatResult:
    conversation_id: str
    agent: str
    route_reason: str
    answer: str
    evidence: list = field(default_factory=list)
    proposals: list = field(default_factory=list)
    proposal_cards: list = field(default_factory=list)
    charts: list = field(default_factory=list)
    grounding: dict = field(default_factory=dict)
    steps: int = 0
    usage: dict = field(default_factory=dict)
    model: str = ""
    latency_ms: int = 0
    repaired: bool = False

    def as_dict(self) -> dict:
        return self.__dict__.copy()


VOICE_STYLE = (
    "\n\nThis is a LIVE SPOKEN conversation: your reply will be read aloud by a voice. Talk like a helpful colleague on "
    "a call: lead with the answer in one to three short, natural sentences; use contractions; no markdown, tables, "
    "lists, emoji or code; keep figures as digits with their currency; mention the one or two things that matter and say "
    "the rest is on screen; end with a short offer or question only when it is useful. If something was prepared for "
    "approval say that it is waiting in the Proposals panel. Never read out IDs or long codes unless asked."
)


class Orchestrator:
    def __init__(self, registry: ToolRegistry, llm, store):
        self.registry = registry
        self.llm = llm
        self.store = store

    async def chat(self, ctx: ToolContext, message: str, conversation_id: str | None = None,
                   voice: bool = False) -> ChatResult:
        started = time.monotonic()
        user = ctx.user["username"]

        # ---- conversation ------------------------------------------------
        if conversation_id:
            conv = await self.store.get_conversation(conversation_id)
            if conv is None or conv["username"] != user:
                raise LookupError("Conversation not found.")
        else:
            conversation_id = await self.store.create_conversation(user, message[:60])

        ctx.conversation_id = conversation_id
        history = await self.store.get_messages(conversation_id, settings.CHAT_HISTORY_MESSAGES)
        previous_agent = next(
            ((m["meta"] or {}).get("agent") for m in reversed(history) if m["role"] == "assistant"), None
        )

        # ---- routing -----------------------------------------------------
        decision = route(message, previous_agent)
        profile = PROFILES[decision.agent]
        allowed = {t.name for t in self.registry.allowed(ctx.user["role"], set(profile.tools))}
        tool_specs = self.registry.specs_for(ctx.user["role"], set(profile.tools))
        system = build_system_prompt(profile, user, ctx.user["role"])
        if "run_report" in allowed:
            system += report_hint(message)
        if voice:
            system += VOICE_STYLE

        messages = [{"role": m["role"], "content": m["content"]} for m in history]
        messages.append({"role": "user", "content": message})
        await self.store.add_message(conversation_id, "user", message)

        expect_data = decision.agent != "general" and expects_company_data(message)

        # ---- loop --------------------------------------------------------
        evidence, tool_data, charts = [], [], []
        propose_errors: list[str] = []
        proposal_repaired = False
        propose_attempted = False
        usage = {"input_tokens": 0, "output_tokens": 0}
        repaired = False
        answer, steps = "", 0

        def add_usage(u):
            for k in usage:
                usage[k] += u.get(k, 0)

        while steps < settings.AGENT_MAX_STEPS:
            steps += 1
            try:
                resp = await self.llm.complete(system, messages, tool_specs)
            except LLMError:
                if not ctx.proposals_created:
                    raise
                # the proposals ARE saved; do not lose the person's work because the final wording failed
                answer = ""
                break
            add_usage(resp.usage)

            if resp.tool_calls:
                messages.append({"role": "assistant", "content": resp.text, "tool_calls": resp.tool_calls})
                for tc in resp.tool_calls:
                    out = await self._run_tool(tc, ctx, allowed, evidence, tool_data, charts)
                    if tc.name.startswith("propose_"):
                        propose_attempted = True
                    if tc.name.startswith("propose_") and out.get("is_error"):
                        try:
                            propose_errors.append(json.loads(out["content"]).get("error") or "")
                        except (ValueError, AttributeError):
                            propose_errors.append("The proposal tool failed.")
                    messages.append(out)
                continue

            answer = resp.text or ""

            # Claims a proposal exists that does not (or quotes an ID we never issued): one correction round.
            if (not proposal_repaired and steps < settings.AGENT_MAX_STEPS
                    and proposal_guard.needs_repair(answer, ctx.proposals_created, propose_attempted)):
                proposal_repaired = True
                messages.append({"role": "assistant", "content": answer})
                messages.append({"role": "user", "content": proposal_guard.REPAIR_NOTICE.format(
                    why=proposal_guard.why_text(propose_errors))})
                continue

            # Verify figures; allow ONE repair round-trip.
            report = grounding.check_answer(answer, tool_data, message, expect_data)
            if report["verdict"] == "review" and not repaired and steps < settings.AGENT_MAX_STEPS:
                repaired = True
                values = ", ".join(f"{u['value']:g}" for u in report["ungrounded"][:6])
                messages.append({"role": "assistant", "content": answer})
                messages.append({"role": "user", "content": REPAIR_NOTICE.format(values=values)})
                continue
            break
        else:
            # Ran out of steps while the model still wanted tools.
            messages.append({"role": "user", "content": STEP_LIMIT_NOTICE})
            resp = await self.llm.complete(system, messages, [])
            add_usage(resp.usage)
            answer = resp.text or ""

        cards = await self._proposal_cards(ctx.proposals_created)
        if proposal_guard.needs_repair(answer, ctx.proposals_created, propose_attempted) and answer:
            # still claiming something that is not true: say so plainly, from facts
            answer = (proposal_guard.correction(propose_errors) if not ctx.proposals_created else
                      answer + "\n\n" + proposal_guard.summary_line(cards))
        elif cards:
            if not answer or not all(c["id"] in answer for c in cards):
                answer = (answer + "\n\n" if answer else "") + proposal_guard.summary_line(cards)
        if not answer and evidence:
            # tools ran but the model said nothing: ask once more, then fall back to the report's own figures
            try:
                messages.append({"role": "user", "content": FINAL_NOTICE})
                resp = await self.llm.complete(system, messages, [])
                add_usage(resp.usage)
                answer = resp.text or ""
            except LLMError:
                answer = ""
            if not answer:
                answer = _plain_summary(tool_data)
        if not answer:
            answer = "I could not produce an answer. Please rephrase or narrow the question."

        report = grounding.check_answer(answer, tool_data, message, expect_data)
        report["repaired"] = repaired

        result = ChatResult(
            conversation_id=conversation_id,
            agent=decision.agent,
            route_reason=decision.reason,
            answer=answer,
            evidence=evidence,
            proposals=[c["id"] for c in cards],
            proposal_cards=cards,
            charts=charts,
            grounding=report,
            steps=steps,
            usage=usage,
            model=getattr(self.llm, "model", ""),
            latency_ms=int((time.monotonic() - started) * 1000),
            repaired=repaired,
        )

        await self.store.add_message(
            conversation_id, "assistant", answer,
            {"agent": decision.agent, "evidence": evidence, "proposals": result.proposals, "proposal_cards": cards,
             "proposal_errors": propose_errors,
             "grounding": report, "usage": usage, "charts": charts},
        )
        await self.store.audit(user, "chat", conversation_id, {
            "agent": decision.agent, "steps": steps, "tools": [e["tool"] for e in evidence], "charts": len(charts),
            "grounding": report["verdict"], "proposals": [c["id"] for c in cards],
            "usage": usage, "latency_ms": result.latency_ms, "question": message[:300],
        })
        return result

    async def _proposal_cards(self, ids: list[str]) -> list[dict]:
        """What the chat shows for each proposal it created, read back from the database (never from the model)."""
        from app.services import execution_service
        cards = []
        for pid in ids:
            p = await self.store.get_proposal(pid)
            if p is None:
                continue
            d = execution_service.decorate(p)
            cards.append({"id": pid, "label": d["label"], "mode": d["mode"], "status": p["status"],
                          "category": d["category"], "estimated_total": (p.get("validation") or {}).get("estimated_total")})
        return cards

    async def _run_tool(self, tc: ToolCall, ctx, allowed, evidence, tool_data, charts) -> dict:
        if tc.name == "create_chart":
            problem = grounding.check_chart_args(tc.arguments, tool_data)
            if problem:
                evidence.append({"call_id": tc.id, "tool": tc.name, "args": {"title": (tc.arguments or {}).get("title")},
                                 "ok": False, "summary": problem, "truncated": [], "ms": 0})
                return {"role": "tool", "tool_call_id": tc.id, "name": tc.name, "is_error": True,
                        "content": json.dumps({"ok": False, "error": problem})}

        res = await self.registry.execute(tc.id, tc.name, tc.arguments, ctx, allowed_names=allowed)
        if tc.name == "run_report" and res.ok and isinstance(res.data, dict):
            charts.extend(res.data.pop("charts", None) or [])          # drawn in the browser, not sent to the model
        text, notes = shrink(res.payload(), settings.TOOL_RESULT_MAX_CHARS)

        if tc.name == "create_chart" and res.ok:
            charts.append(res.data["chart"])
            evidence.append({"call_id": tc.id, "tool": tc.name, "args": {"title": res.data["chart"]["title"]},
                             "ok": True, "summary": f"chart: {res.data['chart']['type']}", "truncated": [], "ms": res.duration_ms})
            return {"role": "tool", "tool_call_id": tc.id, "name": tc.name, "content": text, "is_error": False}

        evidence.append({
            "call_id": tc.id, "tool": tc.name, "args": tc.arguments, "ok": res.ok,
            "summary": summarize(res.data) if res.ok else res.error,
            "truncated": notes, "ms": res.duration_ms,
        })
        if res.ok:
            tool_data.append(res.data)

        return {"role": "tool", "tool_call_id": tc.id, "name": tc.name, "content": text, "is_error": not res.ok}
