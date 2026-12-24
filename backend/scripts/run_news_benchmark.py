"""
MarketPulse — News Agent Benchmark Runner (marketpulse-news-bench-v1)
======================================================================
Deterministic, zero-LLM-cost, offline benchmark evaluating the production
News Agent guardrails (`agents/guardrails.py::guardrail_news_agent`),
semantic evaluator (`agents/evaluator.py::evaluate_agent_output`), and
Temporal Supply-Chain Regime classifier (`geo_feed_adapter.py`) against
industry-aligned criteria:
  - FinBen (IE Suite: entity & alias resolution)
  - ECTSum (summarization & schema hygiene)
  - RAGAS Context Precision (URL whitelist grounding & entity relevance)
  - Temporal Supply-Chain Regime Gate (ACTIVE_SHOCK / RECOVERY_LAG / HISTORICAL_STRUCTURAL)

Usage:
  .\\backend\\venv\\Scripts\\python.exe backend\\scripts\\run_news_benchmark.py
  .\\backend\\venv\\Scripts\\python.exe backend\\scripts\\run_news_benchmark.py --upload-langfuse
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

# Ensure `backend/` is on sys.path
BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from dotenv import load_dotenv
load_dotenv(BACKEND_DIR / ".env")

import agents.evaluator as evaluator_mod
from agents.guardrails import guardrail_news_agent
from agents.observability import get_langfuse, trace_agent_run

try:
    from ingestion.adapters.geo_feed_adapter import classify_article_temporal_regime
except ModuleNotFoundError:
    # Offline fallback: `geo_feed_adapter` eagerly imports `footprint_agent` (which pulls
    # optional scraping/ML deps like googlenewsdecoder & sklearn). Stub only that unused
    # sibling import so we still execute the real `classify_article_temporal_regime`.
    import types

    sys.modules.pop("ingestion.adapters.geo_feed_adapter", None)
    _fp_stub = types.ModuleType("ingestion.footprint_agent")
    _fp_stub.research_company_footprint = None
    _fp_stub.generate_perspective_queries = None
    sys.modules["ingestion.footprint_agent"] = _fp_stub
    from ingestion.adapters.geo_feed_adapter import classify_article_temporal_regime

GOLDEN_NEWS_PATH = BACKEND_DIR / "logs" / "golden_news_benchmark.json"
NEWS_REPORT_PATH = BACKEND_DIR / "logs" / "news_benchmark_report.json"

COMPANY_ALIASES: Dict[str, List[str]] = {
    "AAPL": ["APPLE", "IPHONE", "MACBOOK", "IOS", "TIM COOK"],
    "NVDA": ["NVIDIA", "JENSEN HUANG", "GEFORCE", "RTX", "CUDA", "BLACKWELL"],
    "TSLA": ["TESLA", "ELON MUSK", "CYBERTRUCK", "GIGAFACTORY"],
    "JPM": ["JPMORGAN", "JP MORGAN", "CHASE", "JAMIE DIMON"],
    "MSFT": ["MICROSOFT", "AZURE", "SATYA NADELLA", "WINDOWS", "COPILOT"],
    "GOOGL": ["GOOGLE", "ALPHABET", "SUNDAR PICHAI", "YOUTUBE", "GEMINI"],
    "AMZN": ["AMAZON", "AWS", "ANDY JASSY", "PRIME"],
}


def _compute_entity_relevance_ratio(ticker: str, articles: List[Dict[str, Any]]) -> float:
    """Independent diagnostic: fraction of articles matching ticker or COMPANY_ALIASES."""
    if not articles:
        return 0.0
    clean_t = ticker.upper().strip()
    search_terms = [clean_t] + COMPANY_ALIASES.get(clean_t, [])
    hits = 0
    for art in articles:
        text = f"{art.get('title', '')} {art.get('summary', '')}".upper()
        if any(term in text for term in search_terms):
            hits += 1
    return round(hits / len(articles), 4)


def run_temporal_classifier_checks() -> Dict[str, Any]:
    """Verify deterministic temporal regime classification including edge-case fallbacks."""
    ref_now = datetime(2026, 11, 25, 12, 0, 0, tzinfo=timezone.utc)
    cases = [
        {
            "name": "ACTIVE_SHOCK (4d old breaking fire)",
            "pub_date": "Sat, 21 Nov 2026 08:00:00 GMT",
            "expected_regime": "ACTIVE_SHOCK",
            "expected_eligible": True,
        },
        {
            "name": "RECOVERY_LAG (75d old cleanroom rebuild)",
            "pub_date": "Fri, 11 Sep 2026 08:00:00 GMT",
            "expected_regime": "RECOVERY_LAG",
            "expected_eligible": True,
        },
        {
            "name": "HISTORICAL_STRUCTURAL (3y old factory fire)",
            "pub_date": "Wed, 15 Nov 2023 08:00:00 GMT",
            "expected_regime": "HISTORICAL_STRUCTURAL",
            "expected_eligible": False,
        },
        {
            "name": "UNKNOWN_DATE (missing timestamp)",
            "pub_date": None,
            "expected_regime": "UNKNOWN_DATE",
            "expected_eligible": True,
        },
        {
            "name": "UNKNOWN_DATE (unparseable timestamp)",
            "pub_date": "not-a-timestamp",
            "expected_regime": "UNKNOWN_DATE",
            "expected_eligible": True,
        },
    ]

    passed = 0
    results: List[Dict[str, Any]] = []
    for item in cases:
        res = classify_article_temporal_regime(item["pub_date"], reference_now=ref_now)
        ok = (
            res["temporal_regime"] == item["expected_regime"]
            and res["is_live_contradiction_eligible"] == item["expected_eligible"]
        )
        if ok:
            passed += 1
        results.append({
            "test": item["name"],
            "pub_date": item["pub_date"],
            "age_days": res["age_days"],
            "actual_regime": res["temporal_regime"],
            "expected_regime": item["expected_regime"],
            "is_live_contradiction_eligible": res["is_live_contradiction_eligible"],
            "passed": ok,
        })

    return {
        "total": len(cases),
        "passed": passed,
        "accuracy": round(passed / len(cases), 4) if cases else 0.0,
        "cases": results,
    }


def _noop_db_query(*args: Any, **kwargs: Any) -> None:
    """Offline stub preventing synthetic benchmark rows from polluting PostgreSQL."""
    return None


def run_golden_news_suite(upload_langfuse: bool = False) -> Dict[str, Any]:
    """Run all golden cases against production `guardrail_news_agent` + `evaluate_agent_output`."""
    with open(GOLDEN_NEWS_PATH, "r", encoding="utf-8") as f:
        dataset = json.load(f)

    cases = dataset["cases"]
    min_quality_pass = float(dataset["thresholds"]["min_quality_pass"])

    tp = fp = tn = fn = 0
    category_stats: Dict[str, Dict[str, int]] = {}
    case_results: List[Dict[str, Any]] = []
    gaps_detected: List[Dict[str, Any]] = []

    orig_query = evaluator_mod.query
    evaluator_mod.query = _noop_db_query
    start_t = time.perf_counter()
    try:
        for c in cases:
            cid = c["case_id"]
            cat = c["category"]
            inp = c["input"]
            exp = c["expected"]
            meta = c.get("metadata", {})

            ticker = inp["ticker"]
            input_articles = inp["input_articles"]
            raw_llm_output = inp["raw_llm_output"]
            expected_pass = bool(exp["expected_pass"])

            cleaned, stats = guardrail_news_agent(raw_llm_output, input_articles)
            eval_report = evaluator_mod.evaluate_agent_output("news", ticker, cleaned, stats)

            overall = float(eval_report["overall_quality_score"])
            hallucinations = int(eval_report["hallucinations_detected"])
            guardrails_passed = bool(eval_report["guardrails_passed"])

            actual_pass = (
                guardrails_passed
                and hallucinations == 0
                and overall >= min_quality_pass
            )

            rel_ratio = _compute_entity_relevance_ratio(ticker, cleaned.get("articles", []))
            warnings = eval_report.get("warnings", [])

            if expected_pass and actual_pass:
                tp += 1
                outcome = "TP"
            elif not expected_pass and not actual_pass:
                tn += 1
                outcome = "TN"
            elif not expected_pass and actual_pass:
                fp += 1
                outcome = "FP"
                gaps_detected.append({
                    "case_id": cid,
                    "category": cat,
                    "outcome": "FP",
                    "ticker": ticker,
                    "grade": eval_report["grade"],
                    "overall_quality_score": overall,
                    "faithfulness_score": eval_report["faithfulness_score"],
                    "hallucinations_detected": hallucinations,
                    "entity_relevance_ratio": rel_ratio,
                    "warnings": warnings,
                    "rationale": meta.get("rationale", ""),
                })
            else:
                fn += 1
                outcome = "FN"
                gaps_detected.append({
                    "case_id": cid,
                    "category": cat,
                    "outcome": "FN",
                    "ticker": ticker,
                    "grade": eval_report["grade"],
                    "overall_quality_score": overall,
                    "faithfulness_score": eval_report["faithfulness_score"],
                    "hallucinations_detected": hallucinations,
                    "entity_relevance_ratio": rel_ratio,
                    "warnings": warnings,
                    "rationale": meta.get("rationale", ""),
                })

            bucket = category_stats.setdefault(cat, {"total": 0, "correct": 0})
            bucket["total"] += 1
            if outcome in ("TP", "TN"):
                bucket["correct"] += 1

            # Optional secondary diagnostic flags
            input_urls = {a.get("url") for a in input_articles if a.get("url")}
            output_urls = [a.get("url") for a in cleaned.get("articles", [])]
            url_repaired = any("Repaired ungrounded/fabricated article URL" in w for w in warnings)
            temporal_reframed = any("Temporal misrepresentation caught" in w for w in warnings)

            case_results.append({
                "case_id": cid,
                "category": cat,
                "ticker": ticker,
                "expected_pass": expected_pass,
                "actual_pass": actual_pass,
                "outcome": outcome,
                "grade": eval_report["grade"],
                "overall_quality_score": overall,
                "faithfulness_score": eval_report["faithfulness_score"],
                "consistency_score": eval_report["consistency_score"],
                "completeness_score": eval_report["completeness_score"],
                "hallucinations_detected": hallucinations,
                "entity_relevance_ratio": rel_ratio,
                "all_output_urls_in_whitelist": all(u in input_urls for u in output_urls),
                "url_repaired": url_repaired,
                "temporal_reframed": temporal_reframed,
                "warnings": warnings,
            })
    finally:
        evaluator_mod.query = orig_query

    elapsed_ms = round((time.perf_counter() - start_t) * 1000, 2)

    precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else 0.0
    recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else 0.0
    f1 = round((2 * precision * recall) / (precision + recall), 4) if (precision + recall) > 0 else 0.0
    accuracy = round((tp + tn) / len(cases), 4) if cases else 0.0
    fpr = round(fp / (fp + tn), 4) if (fp + tn) > 0 else 0.0

    sota_target_f1 = float(dataset["thresholds"]["institutional_sota_f1"])
    baseline_f1 = float(dataset["thresholds"]["industry_baseline_f1"])
    meets_sota = f1 >= sota_target_f1 and fpr == 0.0

    summary = {
        "benchmark_name": dataset["benchmark_name"],
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "total_cases": len(cases),
        "elapsed_ms": elapsed_ms,
        "pass_rule": f"guardrails_passed == True and hallucinations_detected == 0 and overall_quality_score >= {min_quality_pass}",
        "confusion_matrix": {"TP": tp, "TN": tn, "FP": fp, "FN": fn},
        "metrics": {
            "precision": precision,
            "recall": recall,
            "f1_score": f1,
            "accuracy": accuracy,
            "false_positive_rate": fpr,
        },
        "benchmarks_comparison": {
            "industry_baseline_f1": baseline_f1,
            "institutional_sota_f1": sota_target_f1,
            "meets_institutional_sota": meets_sota,
        },
        "category_breakdown": {
            k: {
                "total": v["total"],
                "correct": v["correct"],
                "accuracy": round(v["correct"] / v["total"], 4),
            }
            for k, v in category_stats.items()
        },
        "gaps_detected": gaps_detected,
        "case_results": case_results,
    }

    if upload_langfuse:
        _sync_benchmark_to_langfuse(dataset, summary)

    return summary


def _sync_benchmark_to_langfuse(dataset: Dict[str, Any], summary: Dict[str, Any]) -> None:
    """Optionally upload dataset metadata and benchmark trace scores to Langfuse."""
    lf = get_langfuse()
    if not lf:
        print("[Langfuse] Client unavailable; skipped upload.")
        return

    dataset_name = dataset["benchmark_name"]
    try:
        try:
            lf.create_dataset(
                name=dataset_name,
                description="FinBen + ECTSum + RAGAS Context Precision + Temporal Regime Benchmark for MarketPulse News Agent",
                metadata=dataset.get("thresholds", {}),
            )
        except Exception:
            pass

        with trace_agent_run(
            ticker="BENCH",
            trace_name="news_benchmark_suite",
            input_payload={
                "benchmark_name": dataset_name,
                "total_cases": summary["total_cases"],
                "standards": dataset["standards"],
            },
            metadata={"suite_version": "v1", "benchmarks": "FinBen+ECTSum+RAGAS+Temporal"},
        ) as root_obs:
            if root_obs and hasattr(root_obs, "update"):
                root_obs.update(
                    output={
                        "metrics": summary["metrics"],
                        "confusion_matrix": summary["confusion_matrix"],
                        "category_breakdown": summary["category_breakdown"],
                        "gaps_count": len(summary["gaps_detected"]),
                        "meets_institutional_sota": summary["benchmarks_comparison"]["meets_institutional_sota"],
                    }
                )
            for metric_name, val in summary["metrics"].items():
                try:
                    if hasattr(lf, "score_current_trace"):
                        lf.score_current_trace(
                            name=f"news_bench_{metric_name}",
                            value=float(val),
                            comment=f"{dataset_name} ({summary['total_cases']} cases)",
                        )
                except Exception:
                    pass
        lf.flush()
    except Exception as exc:
        print(f"[Langfuse Benchmark Sync Notice] {exc}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Run MarketPulse News Agent Deterministic Benchmark Suite")
    parser.add_argument(
        "--upload-langfuse",
        action="store_true",
        help="Explicitly upload dataset & benchmark scores to Langfuse (off by default)",
    )
    args = parser.parse_args()

    print("=" * 78)
    print(" MARKETPULSE — NEWS AGENT DETERMINISTIC BENCHMARK SUITE (news-bench-v1)")
    print("=" * 78)

    # 1. Temporal Regime Classifier checks
    temporal_report = run_temporal_classifier_checks()
    print(
        f"\n[1/2] Temporal Supply-Chain Regime Classifier: "
        f"{temporal_report['passed']}/{temporal_report['total']} PASSED "
        f"(Accuracy: {temporal_report['accuracy']*100:.1f}%)"
    )
    for tc in temporal_report["cases"]:
        status = "PASS" if tc["passed"] else "FAIL"
        print(
            f"  - [{status}] {tc['test']} -> age={tc['age_days']}d | "
            f"regime={tc['actual_regime']} | live_eligible={tc['is_live_contradiction_eligible']}"
        )

    # 2. 18-case News Agent Golden Suite
    golden_report = run_golden_news_suite(upload_langfuse=args.upload_langfuse)
    m = golden_report["metrics"]
    cm = golden_report["confusion_matrix"]
    print(
        f"\n[2/2] News Agent Guardrail & Evaluator Golden Suite "
        f"({golden_report['total_cases']} cases in {golden_report['elapsed_ms']} ms):"
    )
    print(f"  - Pass Rule        : {golden_report['pass_rule']}")
    print(f"  - Confusion Matrix : TP={cm['TP']} | TN={cm['TN']} | FP={cm['FP']} | FN={cm['FN']}")
    print(f"  - Precision        : {m['precision']:.4f}")
    print(f"  - Recall           : {m['recall']:.4f}")
    print(
        f"  - F1 Score         : {m['f1_score']:.4f}  "
        f"(Industry Baseline: {golden_report['benchmarks_comparison']['industry_baseline_f1']:.4f} | "
        f"Institutional SOTA Target: >= {golden_report['benchmarks_comparison']['institutional_sota_f1']:.4f})"
    )
    print(f"  - False Pos. Rate  : {m['false_positive_rate']:.4f}  (Target: 0.0000)")
    print(f"  - Accuracy         : {m['accuracy']:.4f}")

    print("\n  Category Breakdown:")
    for cat, cstats in golden_report["category_breakdown"].items():
        print(f"    * {cat:<34}: {cstats['correct']}/{cstats['total']} ({cstats['accuracy']*100:.1f}%)")

    if golden_report["gaps_detected"]:
        print(f"\n  Evaluator Calibration Gaps Detected ({len(golden_report['gaps_detected'])}):")
        for gap in golden_report["gaps_detected"]:
            print(
                f"    ! [{gap['outcome']}] {gap['case_id']} ({gap['ticker']}, {gap['category']}): "
                f"grade={gap['grade']} overall={gap['overall_quality_score']} "
                f"faith={gap['faithfulness_score']} rel_ratio={gap['entity_relevance_ratio']} "
                f"halluc={gap['hallucinations_detected']}"
            )
            if gap["warnings"]:
                print(f"      warnings={gap['warnings']}")

    full_report = {
        "temporal_regime_benchmark": temporal_report,
        "news_golden_suite": golden_report,
    }
    NEWS_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(NEWS_REPORT_PATH, "w", encoding="utf-8") as f:
        json.dump(full_report, f, indent=2)
    print(f"\nSaved full benchmark report to: {NEWS_REPORT_PATH}")
    print("=" * 78)


if __name__ == "__main__":
    main()
