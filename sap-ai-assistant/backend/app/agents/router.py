"""Deterministic request router (no LLM call, so it is fast, free and testable)."""
import re
from dataclasses import dataclass

from app.core.config import settings

_DOCS = (r"(?:purchase orders?|sales orders?|orders?|pos?|transfers?|quotes?|quotations?|deliver(?:y|ies)|"
         r"delivery notes?|invoices?|credit (?:memos?|notes?)|returns?|down ?payments?|purchase requests?|"
         r"requisitions?|goods (?:receipt|issue|return)s?|grpos?|payments?|journal(?: entr(?:y|ies))?|"
         r"customers?|suppliers?|vendors?|business partners?|items?|products?)")
# "make a chart of orders" is a question about data, not a request to create an order.
_NOT_CREATING = re.compile(r"\b(chart\w*|graph\w*|plot|visuali[sz]\w*|report\w*|list|summar\w*|dashboard)\b", re.I)

_RULES: dict[str, list[tuple[str, int]]] = {
    "execution": [
        (rf"\b(create|prepare|draft|raise|generate|place|put together|make|post|record|book|register|set up|new)\b"
         rf".{{0,40}}\b{_DOCS}\b", 6),
        (rf"\bissue\s+(?:an?\s+|the\s+)?{_DOCS}\b", 6),
        (r"\bpropose\b", 6),
        (r"\btransfer\b.{0,60}\bfrom\b.{0,30}\bto\b", 5),
        (rf"\b(close|cancel|reverse)\b.{{0,30}}\b({_DOCS}|\d{{3,}})", 6),
        (rf"\b(copy|convert|turn|change)\b.{{0,40}}\b(into|to)\b.{{0,20}}\b{_DOCS}\b", 6),
        (r"\b(pay|settle|apply)\b.{0,30}\b(invoice|bill)\w*", 5),
        (r"\b(receive|record|post)\b.{0,15}\bpayment", 5),
        (r"\bpost\b.{0,20}\bdrafts?\b", 6),
        (r"\b(order|buy)\b.{0,20}\b(for|from)\b.{0,30}\bsupplier\b", 3),
    ],
    "prediction": [
        (r"\b(forecast|predict|projection|projected)\w*", 3),
        (r"\b(run out|stock ?out|will we have enough)\b", 3),
        (r"\b(anomal\w+|unusual|outlier\w*|suspicious|duplicate\w*|irregular)\b", 3),
        (r"\btrend\w*\b", 2),
    ],
    "recommendation": [
        (r"\b(recommend\w*|suggest\w*|advice|advise)\b", 3),
        (r"\bshould (we|i)\b", 3),
        (r"\b(reorder|replenish\w*)\b", 3),
        (r"\bwhat (to|should)\b.{0,15}\b(buy|order|do)\b", 3),
        (r"\bwhy\b", 2),
    ],
}

# On a tie the more "powerful" agent wins; execution only wins when clearly asked.
_PRIORITY = ["execution", "recommendation", "prediction", "query"]

# Anything that points at business data or SAP keeps the request away from the tool-less agent.
_BUSINESS = re.compile(
    r"\b(sap|b1|erp|invoice\w*|order\w*|customer\w*|supplier\w*|vendor\w*|item\w*|product\w*|stock|inventory|"
    r"warehouse\w*|sales?|purchas\w*|payment\w*|balance\w*|receivable\w*|payable\w*|ledger|journal|account\w*|"
    r"quotation\w*|delivery|deliveries|return\w*|credit|debit|bank|price\w*|cost\w*|revenue|profit|margin|"
    r"budget|employee\w*|project\w*|report\w*|chart\w*|graph\w*|plot|show me|list|how many|how much|total|"
    r"top \d+|overdue|outstanding|open|closed|document\w*|transaction\w*|batch|serial|bin|lead time|"
    r"reorder|forecast\w*|anomal\w*|dashboard|kpi)\b",
    re.I,
)
_GREETING = re.compile(
    r"^\s*(hi|hello|hey|hiya|howdy|yo|good (morning|afternoon|evening|day)|greetings|thanks?|thank you|"
    r"cheers|ok(ay)?|cool|great|nice|bye|goodbye|see you|sup|what'?s up|how are you|how'?s it going|"
    r"who are you|what are you|what'?s your name|your name|what can you do|what do you do|help|"
    r"are you there|can you hear me|test(ing)?)\b",
    re.I,
)


def addressed_text(message: str) -> str:
    """Strip a leading 'Hey MIKE,' so routing sees the actual request."""
    name = re.escape(settings.ASSISTANT_NAME)
    return re.sub(rf"^\s*(hey|hi|hello|ok|okay|yo)?[\s,]*{name}\b[\s,:!.\-]*", "", message, flags=re.I).strip()


@dataclass
class RouteDecision:
    agent: str
    scores: dict
    reason: str


def route(message: str, previous_agent: str | None = None) -> RouteDecision:
    raw = message.strip()
    text = addressed_text(raw).lower()

    # "Mike" / "Hey Mike" / "Hi Mike, who are you?" with no request attached.
    if not text:
        return RouteDecision("general", {}, "addressed by name")

    scores = {
        agent: sum(w for pattern, w in rules if re.search(pattern, text))
        for agent, rules in _RULES.items()
    }
    if scores["execution"] and "propose" not in text and (_NOT_CREATING.search(text) or _KNOWLEDGE.search(text)):
        scores["execution"] = 0
    best = max(scores.values())

    if best == 0:
        if _GREETING.search(text) and not _BUSINESS.search(text):
            return RouteDecision("general", scores, "greeting / small talk")
        # Short follow-ups ("and for supplier X?") stay with the previous agent.
        if previous_agent and previous_agent != "general" and len(text.split()) <= 6:
            return RouteDecision(previous_agent, scores, "short follow-up: kept previous agent")
        return RouteDecision("query", scores, "no specialised intent detected")

    for agent in _PRIORITY:
        if scores.get(agent) == best:
            return RouteDecision(agent, scores, f"matched {agent} intent (score {best})")

    return RouteDecision("query", scores, "fallback")


_KNOWLEDGE = re.compile(
    r"^\s*(what is|what are|what does|what'?s the difference|explain|define|how (do|can|should|to|does|would)|"
    r"why (is|are|does|do)|tell me about|describe|difference between|can you explain|steps? (to|for))\b", re.I)


def expects_company_data(message: str) -> bool:
    """True when the question is about the company's own figures, so a data-free answer with numbers is suspect."""
    text = addressed_text(message)
    if not text or _KNOWLEDGE.search(text):
        return False
    return bool(_BUSINESS.search(text))
