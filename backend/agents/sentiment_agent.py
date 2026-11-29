import asyncio
import json
import requests
import random
from mistralai.client import Mistral
import os
from agents.client import client, parse_llm_json
from agents.agent_io_cache import get_cached_agent_output, save_agent_io_cache
from agents.metrics import agent_calls, agent_latency, mistral_errors
from agents.guardrails import guardrail_sentiment_agent
from agents.evaluator import evaluate_agent_output
from agents.api_monitor import log_external_api_call
from loguru import logger
import time

def _is_mock_mode() -> bool:
    return os.environ.get("MOCK_MODE", "false").lower() == "true"

async def sentiment_agent(ticker: str, news_data: dict, consensus: str = None) -> dict:
    logger.info(f"Sentiment Agent requested for {ticker}")
    agent_calls.labels(agent_name='Sentiment', ticker=ticker).inc()

    start = time.time()
    try:
        logger.info(f"Running sentiment agent for {ticker}")
        if _is_mock_mode():
            await asyncio.sleep(0.3)  # Simulate network latency
            
            # Seed based on ticker and current news sentiment to stay "consistent"
            seed_val = sum(ord(c) for c in ticker)
            random.seed(seed_val)
            
            # Logic to make the mock feel reactive to the news_data passed in
            news_sent = news_data.get('overall_sentiment', 'neutral')
            
            mock_res = {
                "overall_sentiment": news_sent,
                "retail_sentiment": "bullish" if news_sent == "bullish" else "neutral",
                "institutional_sentiment": "bullish",
                "sentiment_score": random.randint(6, 9) if news_sent == "bullish" else 5,
                "analyst_consensus": consensus or "buy",
                "key_sentiment_drivers": [
                    f"Positive news coverage regarding {ticker}'s latest earnings",
                    "Strong institutional accumulation over the last 30 days",
                    "High social media engagement on StockTwits and Reddit"
                ],
                "summary": f"Market sentiment for {ticker} is currently {news_sent}, driven by strong institutional backing. Retail interest remains high with a focus on long-term growth catalysts."
            }
            clean_res, stats = guardrail_sentiment_agent(mock_res)
            if consensus:
                clean_res["analyst_consensus"] = consensus
            clean_res["_evaluation"] = evaluate_agent_output("sentiment", ticker, clean_res, stats)
            return clean_res
        def fetch_finviz():
            t0 = time.time()
            try:
                resp = requests.get(
                    f"https://finviz.com/quote.ashx?t={ticker}",
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=10
                )
                log_external_api_call(
                    provider="Finviz",
                    endpoint="GET /quote.ashx",
                    method="GET",
                    status_code=resp.status_code,
                    latency_ms=(time.time() - t0) * 1000.0,
                    caller="sentiment_agent",
                    ticker=ticker,
                    query_summary=f"t={ticker}",
                    success=(resp.status_code == 200),
                )
                return resp.text
            except Exception as ex:
                log_external_api_call(
                    provider="Finviz",
                    endpoint="GET /quote.ashx",
                    method="GET",
                    status_code=500,
                    latency_ms=(time.time() - t0) * 1000.0,
                    caller="sentiment_agent",
                    ticker=ticker,
                    query_summary=f"t={ticker}",
                    success=False,
                    error_message=str(ex)[:200],
                )
                return ""

        finviz_html = await asyncio.to_thread(fetch_finviz)

        sentiment_input_payload = {
            "ticker": ticker.upper().strip(),
            "consensus": consensus,
            "news_sentiment": news_data.get("overall_sentiment"),
            "news_themes": news_data.get("key_themes"),
            "supply_chain_risks": news_data.get("supply_chain_risks"),
            "finviz_excerpt": finviz_html[:3000],
        }
        cached_sent, sent_in_hash = await asyncio.to_thread(
            get_cached_agent_output, ticker, "sentiment", sentiment_input_payload
        )
        if cached_sent is not None:
            return cached_sent

        response = await asyncio.to_thread(
            client.chat.complete,
            model="mistral-small-latest",
            agent_name="sentiment_agent",
            ticker=ticker,
            messages=[
                {
                    "role": "system",
                    "content": """You are a market sentiment analyst. Given Finviz HTML and news sentiment data,
                    extract analyst ratings and sentiment signals. Return JSON with exactly these keys:
                    {
                        "overall_sentiment": "bullish/bearish/neutral",
                        "retail_sentiment": "bullish/bearish/neutral",
                        "institutional_sentiment": "bullish/bearish/neutral",
                        "sentiment_score": 1-10,
                        "analyst_consensus": "buy/hold/sell",
                        "key_sentiment_drivers": ["driver1", "driver2"],
                        "summary": "2 sentence summary"
                    }
                    Return only raw JSON, no markdown."""
                },
                {
                    "role": "user",
                    "content": f"""Analyze sentiment for {ticker}:
                    News sentiment: {news_data.get('overall_sentiment')}
                    News themes: {news_data.get('key_themes')}
                    Supply chain risks: {news_data.get('supply_chain_risks')}
                    Finviz HTML (extract analyst ratings): {finviz_html[:3000]}"""
                }
            ]
        )
        parsed = parse_llm_json(response.choices[0].message.content)
        clean_res, stats = guardrail_sentiment_agent(parsed)
        if consensus:
            clean_res["analyst_consensus"] = consensus
        clean_res["_evaluation"] = evaluate_agent_output("sentiment", ticker, clean_res, stats)
        await asyncio.to_thread(save_agent_io_cache, ticker, "sentiment", sentiment_input_payload, clean_res, sent_in_hash)
        return clean_res
    except Exception as e:
        mistral_errors.labels(agent_name='Sentiment').inc()
        logger.error(f"Sentiment agent failed for {ticker}: {e}")
        raise
    finally:
        agent_latency.labels(agent_name='Sentiment').observe(time.time() - start)