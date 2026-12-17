import random
from shared.logger import get_logger
from shared.llm import generate_json_with_failover
from core.prompts import render
from agents.social_agent.schemas import SocialPost

logger = get_logger("SeriousAgent")

class SeriousAgent:
    def __init__(self):
        pass

    def generate_serious_quote(self, research_data: dict | None = None) -> dict:
        logger.info("Generating professional, institutional-grade serious trading quote...")
        
        macro_news = ""
        if research_data and isinstance(research_data, dict):
            macro_news = research_data.get("macro_news", "")

        tactical_topics = [
            "Liquidity sweeps and why retail breakout entries get trapped before real expansion",
            "Asymmetric risk-to-reward (1:3+ R:R) versus high win-rate strategies with negative expectancy",
            "Spread widening and slippage during central bank rate releases and high-impact news",
            "The mathematical danger of moving stop losses or averaging down on losing trades",
            "Session timing: waiting for NY Open liquidity versus over-trading Asian session ranges",
            "Trade execution: why taking a planned small loss is a tactical victory, not a failure",
            "Protecting capital during choppy, low-volume consolidation cycles"
        ]
        chosen_topic = random.choice(tactical_topics)

        prompt = render(
            "social.serious",
            topic=chosen_topic,
            market_context=macro_news or "Markets are in normal volatility with traders positioning ahead of major macro catalysts.",
        )

        fallback = {
            "image_quote": "If your stop loss isn't placed where your trade idea is mathematically invalidated, you're not managing risk, you're just gambling with hope.",
            "x_post_text": "If your stop loss isn't placed where your trade idea is mathematically invalidated, you're not managing risk, you're just gambling with hope. #Trading #RiskManagement #Forex #XAUUSD",
            "meta_caption": "Amateur traders place stops based on how much money they can afford to lose on the trade. Professional traders place stops where the market structure proves their thesis wrong, then size the position accordingly. Protect your downside first; the upside will take care of itself. 📊📉 #ForexTrading #RiskManagement #XAUUSD #TradeManagement"
        }

        try:
            return generate_json_with_failover(
                prompt_text=prompt,
                max_attempts=3,
                default_fallback=fallback,
                schema=SocialPost,
            )
        except Exception as e:
            logger.error(f"Serious quote generation failed: {e}")
            return fallback
