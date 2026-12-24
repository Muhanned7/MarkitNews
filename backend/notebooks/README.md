# MarketPulse — Per-Agent Jupyter Notebooks

Runnable exploration, debugging, and guardrail-verification notebooks for all 9 agents in MarketPulse.

Every notebook defaults to `MOCK_MODE=true` so you can step through inputs, outputs, guardrails, and evaluation metrics with **zero LLM or API cost**. Set `os.environ["MOCK_MODE"] = "false"` in Cell 2 (with valid keys in `backend/.env`) to run live inference.

## Index

| Notebook | Agent | Source File | Primary Guardrails / Benchmarks |
| :--- | :--- | :--- | :--- |
| [01_footprint_agent.ipynb](01_footprint_agent.ipynb) | Corporate Footprint Agent | `backend/ingestion/footprint_agent.py` | 3-link anti-hallucination (`apply_footprint_guardrails`) · `marketpulse-footprint-bench-v1` (20 cases) |
| [02_news_agent.ipynb](02_news_agent.ipynb) | News Agent (grounded on Footprint) | `backend/agents/news_agent.py` | URL whitelist, placeholder stripping, Temporal Regime Gate · `marketpulse-news-bench-v1` (18 cases) |
| [03_sentiment_agent.ipynb](03_sentiment_agent.ipynb) | Sentiment Agent | `backend/agents/sentiment_agent.py` | Score bounds `[1, 10]`, polarity-vs-score coherence · Financial PhraseBank / FiQA target |
| [04_fundamentals_agent.ipynb](04_fundamentals_agent.ipynb) | Fundamentals Agent | `backend/agents/fundamentals_agent.py` | `guardrail_fundamentals_agent` · FinQA / TAT-QA target |
| [05_technical_agent.ipynb](05_technical_agent.ipynb) | Technical Agent | `backend/agents/technical_agent.py` | `guardrail_technical_agent` · StockBench target |
| [06_equity_research_agent.ipynb](06_equity_research_agent.ipynb) | Equity Research Agent | `backend/agents/equity_reasearch_agent.py` | `guardrail_equity_agent`, moat/upside consistency · FinanceBench target |
| [07_risk_agent.ipynb](07_risk_agent.ipynb) | Risk Agent | `backend/agents/risk_agent.py` | `guardrail_risk_agent`, volatility & beta label checks · Basel III / RiskMetrics target |
| [08_contradiction_agent.ipynb](08_contradiction_agent.ipynb) | Contradiction & Epistemic Arbiter Agent | `backend/agents/contradiction_agent.py` | Tri-Perspective feed grounding & temporal arbitration (BENCH-006) |
| [09_portfolio_synthesizer.ipynb](09_portfolio_synthesizer.ipynb) | Portfolio Manager Synthesizer | `backend/main.py` (`synthesizer`) | `guardrail_equity_research`, sub-agent grade propagation & conviction capping |

## Quick Start

```powershell
cd d:\Web_dev\MarketPulse\market-pulse
.\backend\venv\Scripts\python.exe -m jupyter lab backend\notebooks
```

*(Or open any `.ipynb` directly in VS Code and select `backend\venv\Scripts\python.exe` as the kernel.)*
