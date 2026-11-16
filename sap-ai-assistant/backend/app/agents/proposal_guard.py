"""Keeps the chat honest about proposals.

The model sometimes says "I've created the proposal" after the propose_* tool refused (validation, permission)
or crashed. The person then looks in the Proposals panel and finds nothing. These helpers compare what the
answer CLAIMS with what was actually stored, and write the authoritative sentence from facts, not from the model.
"""
import re

# A STRONG claim says, in the past tense, that a proposal now exists ("I've created the proposal", "proposal X was saved").
# Describing what MIKE CAN do ("I can prepare proposals that wait in the Proposals panel") is never a claim.
_STRONG = re.compile(
    r"(?:\b(?:i|we)(?:'ve|\s+have|\s+just|\s+now)?\s+(?:just\s+|now\s+)?(?:created|prepared|raised|submitted|drafted|saved|queued|"
    r"logged|recorded|generated|placed|set up)\b[^.\n]{0,60}\bproposals?\b"
    r"|\bproposals?\b[^.\n]{0,60}\b(?:has|have|was|were)\s+(?:been\s+)?(?:just\s+)?(?:created|prepared|raised|submitted|saved|queued|logged)\b"
    r"|\bproposal\s+(?:id|number|no\.?|ref)\s*[:#]?\s*`?[0-9a-f]{8,12}\b)", re.I)
# A LOOSE claim is anything that sounds like a proposal exists; only meaningful after a propose_* tool was tried.
_LOOSE = re.compile(
    r"(?:\b(?:created|prepared|raised|submitted|drafted|saved|queued|logged|recorded|generated|placed)\b[^.\n]{0,60}\bproposal\b"
    r"|\bproposal\b[^.\n]{0,80}\b(?:created|prepared|raised|submitted|saved|ready|waiting|queued|logged|recorded|generated)\b"
    r"|\bproposal (?:id|number|no\.?|ref)\b)", re.I)
_HEX_ID = re.compile(r"\b[0-9a-f]{12}\b")

REPAIR_NOTICE = (
    "No proposal was actually created in this conversation{why}. Do not say one exists. Either fix the "
    "problem and call the propose_* tool again (look up any missing code first), or tell the user plainly "
    "that nothing was created and what is needed. Do not mention any proposal ID."
)


def claims_proposal(answer: str, attempted: bool = False) -> bool:
    return bool(answer and (_LOOSE if attempted else _STRONG).search(answer))


def invented_ids(answer: str, real_ids: list[str]) -> list[str]:
    return [i for i in _HEX_ID.findall(answer or "") if i not in real_ids]


def needs_repair(answer: str, created: list[str], attempted: bool = False) -> bool:
    """True when the answer says something about proposals that the database does not back up."""
    if not created:
        return claims_proposal(answer, attempted)
    return bool(invented_ids(answer, created))


def why_text(errors: list[str]) -> str:
    return f" (the tool said: {errors[-1][:240]})" if errors else ""


def correction(errors: list[str]) -> str:
    reason = f" Reason: {errors[-1][:300]}" if errors else ""
    return ("**No proposal was created, so there is nothing waiting in the Proposals panel and nothing was sent "
            f"to SAP.**{reason}")


def summary_line(cards: list[dict]) -> str:
    if not cards:
        return ""
    bits = []
    for c in cards:
        mode = "will be posted to SAP when approved" if c.get("mode") == "post" else "will become a draft in SAP when approved"
        total = f", about {c['estimated_total']:,.2f}" if isinstance(c.get("estimated_total"), (int, float)) else ""
        bits.append(f"- **{c['label']}** `{c['id']}`{total}: {mode}")
    head = "Saved in the **Proposals** panel, waiting for approval. Nothing has been sent to SAP yet:"
    return head + "\n" + "\n".join(bits)


def fallback_answer(cards: list[dict]) -> str:
    return summary_line(cards) or ""
