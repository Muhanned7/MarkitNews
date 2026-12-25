# MarketPulse — Per-Agent Kaggle-Style Jupyter Notebooks

Interactive, self-contained notebooks containing each agent's **actual production implementation code**, cleanly separated step-by-step so you can swap in custom inputs, edit prompts, trace live LLM/MCP calls in Langfuse v4, and run deterministic guardrail traps.

## Standard Cell Layout (Every Notebook)

1. **Setup & Config** — `TICKER`, `CUSTOM_INPUT`, `USE_LIVE_RETRIEVAL`, `RUN_LIVE_LLM`, and Langfuse v4 client initialization.
2. **Input Retrieval** — Verbatim production retrieval code (`fetch_*`, Stage-0 MCP prefetch, or `yfinance` / RSS / Finviz logic) with a `CUSTOM_INPUT` hook so you can paste your own data directly without hitting external APIs.
3. **Prompt** — Verbatim production `SYSTEM_PROMPT`, `build_user_prompt()`, and `MESSAGES` list in its own dedicated cell for easy prompt iteration.
4. **Agentic Call + Langfuse v4 Tracing** — `trace_agent_run`, `check_agent_input_guardrails`, `compute_input_hash`, live `client.chat.complete` (plus bounded MCP `search_web_sources` tool loop in `01_footprint_agent.ipynb`), offline dry-run fallback when `RUN_LIVE_LLM = False`, and `flush_langfuse()`.
5. **Guardrails & Evaluation** — Verbatim production guardrail implementation from `backend/agents/guardrails.py` (or `ingestion/guardrails.py`), `evaluate_agent_output`, and `record_guardrail_and_eval`.
6. **Trap & Benchmark Check** — Deterministic adversarial trap test + saved golden benchmark metrics (where available).

## Index

| Notebook | Agent | Source File | Primary Guardrails / Benchmarks |
| :--- | :--- | :--- | :--- |
| [01_footprint_agent.ipynb](01_footprint_agent.ipynb) | Corporate Footprint Agent | `backend/ingestion/footprint_agent.py` | 3-link anti-hallucination (`apply_footprint_guardrails`) · `marketpulse-footprint-bench-v1` (20 cases) |
| [02_news_agent.ipynb](02_news_agent.ipynb) | News Agent (grounded on Footprint) | `backend/agents/news_agent.py` | URL whitelist, placeholder stripping, Temporal Regime Gate · `marketpulse-news-bench-v1` (18 cases) |
| [03_sentiment_agent.ipynb](03_sentiment_agent.ipynb) | Sentiment Agent | `backend/agents/sentiment_agent.py` | Score bounds `[1, 10]`, polarity-vs-score coherence · Financial PhraseBank / FiQA |
| [04_fundamentals_agent.ipynb](04_fundamentals_agent.ipynb) | Fundamentals Agent | `backend/agents/fundamentals_agent.py` | `guardrail_fundamentals_agent` · FinQA / TAT-QA |
| [05_technical_agent.ipynb](05_technical_agent.ipynb) | Technical Agent | `backend/agents/technical_agent.py` | `guardrail_technical_agent` · StockBench |
| [06_equity_research_agent.ipynb](06_equity_research_agent.ipynb) | Equity Research Agent | `backend/agents/equity_reasearch_agent.py` | `guardrail_equity_agent`, moat/upside consistency · FinanceBench |
| [07_risk_agent.ipynb](07_risk_agent.ipynb) | Risk Agent | `backend/agents/risk_agent.py` | `guardrail_risk_agent`, volatility & beta label checks · Basel III / RiskMetrics |
| [08_contradiction_agent.ipynb](08_contradiction_agent.ipynb) | Contradiction & Epistemic Arbiter Agent | `backend/agents/contradiction_agent.py` | Tri-Perspective feed grounding & temporal arbitration (BENCH-006) |
| [09_portfolio_synthesizer.ipynb](09_portfolio_synthesizer.ipynb) | Portfolio Manager Synthesizer | `backend/main.py` (`synthesizer`) | `guardrail_equity_research`, sub-agent grade propagation & conviction capping |

## Quick Start

```powershell
cd d:\Web_dev\MarketPulse\market-pulse
.\backend\venv\Scripts\python.exe -m jupyter lab backend\notebooks
```

*(Default flags are `USE_LIVE_RETRIEVAL = False` and `RUN_LIVE_LLM = False` for safe zero-cost runs. Paste data into `CUSTOM_INPUT` or toggle either flag to `True` for live execution with keys in `backend/.env`.)*
