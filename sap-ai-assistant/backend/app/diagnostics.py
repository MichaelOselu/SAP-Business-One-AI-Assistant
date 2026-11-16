"""Connection check for a live SAP Business One Service Layer (and optionally the LLM).

    python -m app.diagnostics          # SAP only
    python -m app.diagnostics --llm    # also send one test message to the LLM

Run it on the machine that will host the app. Every step prints PASS/FAIL with the likely fix.
"""
import asyncio
import socket
import sys
from urllib.parse import urlparse

from app.core.config import settings
from app.integrations.catalog import CATALOG
from app.integrations.sap_service_layer import SAPServiceLayerClient, SAPServiceLayerError

OK, BAD, WARN = "PASS", "FAIL", "WARN"


def line(state: str, text: str, hint: str = ""):
    print(f"[{state}] {text}")
    if hint:
        print(f"       -> {hint}")


def hint_for(error: str) -> str:
    e = error.lower()
    if "ssl" in e or "certificate" in e:
        return "Self-signed certificate: set SAP_VERIFY_SSL=false (or install the CA certificate)."
    if "cannot reach" in e or "connect" in e:
        return ("Check SAP_BASE_URL host and port (default 50000 for the Service Layer; 50001 is often HTTPS with "
                "the load balancer), that the Service Layer service is running, and the firewall.")
    if "timed out" in e:
        return "The server is slow or blocked. Check the firewall/VPN, or raise SAP_TIMEOUT."
    if "-304" in e or "invalid company" in e or "company" in e and "not" in e:
        return "SAP_COMPANY_DB must be the exact company database name (e.g. SBODEMOUS), not the display name."
    if "-1" in e and "login" in e or "invalid password" in e or "user" in e and "invalid" in e:
        return "Wrong SAP_USERNAME/SAP_PASSWORD. Use a SAP B1 user (e.g. manager), not the SQL Server login."
    if "license" in e:
        return "No Service Layer license/session available for this user. Ask the SAP administrator."
    if "404" in e:
        return "SAP_BASE_URL path is wrong. It should end with /b1s/v1 or /b1s/v2."
    return ""


async def check_sap() -> bool:
    ok = True
    print(f"\nSAP endpoint : {settings.SAP_BASE_URL}")
    print(f"Company DB   : {settings.SAP_COMPANY_DB or '(not set)'}")
    print(f"SAP user     : {settings.SAP_USERNAME or '(not set)'}")
    print(f"OData version: {'v4 (b1s/v2)' if settings.sap_is_v2 else 'v3 (b1s/v1)'}\n")

    if not (settings.SAP_COMPANY_DB and settings.SAP_USERNAME and settings.SAP_PASSWORD):
        line(BAD, "SAP_COMPANY_DB, SAP_USERNAME and SAP_PASSWORD must all be set in .env")
        return False

    parsed = urlparse(settings.SAP_BASE_URL)
    host, port = parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        socket.create_connection((host, port), timeout=5).close()
        line(OK, f"Network: {host}:{port} is reachable")
    except OSError as exc:
        line(BAD, f"Network: cannot connect to {host}:{port} ({exc})", hint_for("cannot reach"))
        return False

    client = SAPServiceLayerClient()
    try:
        try:
            await client.login()
            line(OK, "Login: Service Layer session established")
        except SAPServiceLayerError as exc:
            line(BAD, f"Login: {exc}", hint_for(str(exc)))
            return False

        try:
            info = await client.get_company_info()
            line(OK, f"Company: {info.get('CompanyName') or info.get('CompanyDbName') or 'connected'}")
        except SAPServiceLayerError as exc:
            line(WARN, f"Company info unavailable ({exc}); continuing")

        for slug, label in (("sales-orders", "open sales orders"), ("purchase-orders", "open purchase orders")):
            ent = CATALOG[slug]
            try:
                n = await client.count(ent.entity, filter="DocumentStatus eq 'bost_Open'")
                line(OK, f"Data: {n} {label} read from SAP")
            except SAPServiceLayerError as exc:
                ok = False
                line(BAD, f"Data: could not count {label}: {exc}", hint_for(str(exc)))

        try:
            page = await client.get("Items", params={"$select": "ItemCode", "$top": 1})
            line(OK, f"Items readable (e.g. {(page.get('value') or [{}])[0].get('ItemCode', 'none yet')})")
        except SAPServiceLayerError as exc:
            ok = False
            line(BAD, f"Items: {exc}")

        sem = asyncio.Semaphore(5)

        async def probe(e):
            async with sem:
                try:
                    await client.get(e.entity, params={"$top": 1})
                    return e, None
                except SAPServiceLayerError as exc:
                    return e, str(exc)[:120]

        results = await asyncio.gather(*(probe(e) for e in CATALOG.values()))
        missing = [(e, err) for e, err in results if err]
        line(OK if not missing else WARN, f"Entities: {len(results) - len(missing)}/{len(results)} catalog entities readable")
        for e, err in missing[:15]:
            print(f"         - {e.slug} ({e.entity}): {err}")
        if missing:
            print("       -> Missing ones are usually unlicensed modules or a different patch level; the assistant\n"
                  "          simply cannot answer about those entities.")
    finally:
        await client.close()
    return ok


async def check_llm() -> bool:
    from app.llm.base import LLMError
    from app.llm.providers import build_provider
    print(f"\nLLM provider : {settings.LLM_PROVIDER}   model: {settings.active_llm_model}"
          + ("   (Groq fallback configured)" if settings.llm_has_fallback else ""))
    try:
        llm = build_provider()
    except LLMError as exc:
        line(BAD, str(exc))
        return False
    try:
        resp = await llm.complete("Reply with the single word: ready", [{"role": "user", "content": "ping"}], [])
        line(OK, f"LLM answered: {(resp.text or '').strip()[:60]!r}")
        return True
    except LLMError as exc:
        line(BAD, f"LLM: {exc}")
        return False
    finally:
        await llm.aclose()


async def main(argv: list[str]) -> int:
    ok = await check_sap()
    if "--llm" in argv:
        ok = await check_llm() and ok
    print("\n" + ("All checks passed." if ok else "Some checks failed: fix the items marked FAIL and run again."))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
