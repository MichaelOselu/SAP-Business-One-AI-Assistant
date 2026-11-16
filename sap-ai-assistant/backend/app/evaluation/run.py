"""Command-line experiments.

  python -m app.evaluation.run qa        --benchmark app/evaluation/benchmark_questions.json --out results/qa
  python -m app.evaluation.run forecast  --out results/forecast
  python -m app.evaluation.run anomaly   --out results/anomaly

Run from the backend/ folder with your .env configured (SAP + LLM).
"""
import argparse
import asyncio
import json
import sys
from pathlib import Path

from app.agents.orchestrator import Orchestrator
from app.core.config import settings
from app.core.store import Store
from app.evaluation import benchmark, experiments
from app.integrations import odata
from app.integrations.sap_service_layer import SAPServiceLayerClient
from app.llm.providers import build_provider
from app.services import anomaly_service, demand_service
from app.tools.definitions import registry

DEFAULT_BENCHMARK = Path(__file__).with_name("benchmark_questions.json")


async def cmd_qa(args):
    sap, store, llm = SAPServiceLayerClient(), Store(":memory:"), build_provider()
    try:
        cases = benchmark.load_cases(args.benchmark)
        rows = await benchmark.run_benchmark(Orchestrator(registry, llm, store), sap, store, cases,
                                             only=set(args.only) if args.only else None)
        summary = benchmark.summarize(rows)
        meta = {"model": settings.active_llm_model, "provider": settings.LLM_PROVIDER, "company_db": settings.SAP_COMPANY_DB,
                "benchmark": str(args.benchmark), "execution_mode": settings.EXECUTION_MODE}
        files = benchmark.write_reports(rows, summary, args.out, meta)
        o = summary["overall"]
        print(f"\nOverall {o['passed']}/{o['cases']} ({o['pass_rate']:.1%}). Reports: " + ", ".join(map(str, files)))
    finally:
        await llm.aclose()
        await sap.close()


async def cmd_forecast(args):
    sap = SAPServiceLayerClient()
    try:
        demand = await demand_service.weekly_demand(sap, days=args.days)
        result = experiments.evaluate_forecasting(demand)
        _dump(result, args.out, "forecast_experiment.json")
    finally:
        await sap.close()


async def cmd_anomaly(args):
    sap = SAPServiceLayerClient()
    try:
        from datetime import date, timedelta
        end = date.today()
        docs = await sap.get_all("PurchaseInvoices", params={
            "$select": "DocEntry,DocNum,DocDate,CardCode,DocCurrency,Cancelled,DocumentLines",
            "$filter": " and ".join([*odata.date_range("DocDate", end - timedelta(days=args.days), end), "Cancelled eq 'tNO'"]),
        })
        lines = anomaly_service.price_lines_from_docs(docs)
        result = {"lines": len(lines)}
        for z in (2.5, 3.0, 3.5, 4.0):
            result[f"z={z}"] = experiments.inject_and_evaluate(lines, z_threshold=z, seed=args.seed)
        _dump(result, args.out, "anomaly_experiment.json")
    finally:
        await sap.close()


def _dump(obj, out, name):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    (out / name).write_text(json.dumps(obj, indent=2), encoding="utf-8")
    print(json.dumps(obj, indent=2)[:4000])
    print(f"\nSaved to {out / name}")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    qa = sub.add_parser("qa"); qa.add_argument("--benchmark", default=str(DEFAULT_BENCHMARK))
    qa.add_argument("--out", default="results/qa"); qa.add_argument("--only", nargs="*", help="case ids or categories")
    fo = sub.add_parser("forecast"); fo.add_argument("--days", type=int, default=730); fo.add_argument("--out", default="results/forecast")
    an = sub.add_parser("anomaly"); an.add_argument("--days", type=int, default=730)
    an.add_argument("--seed", type=int, default=42); an.add_argument("--out", default="results/anomaly")

    args = ap.parse_args(argv)
    asyncio.run({"qa": cmd_qa, "forecast": cmd_forecast, "anomaly": cmd_anomaly}[args.cmd](args))


if __name__ == "__main__":
    sys.exit(main())
