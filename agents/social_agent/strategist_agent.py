import random
from shared.logger import get_logger
from shared.memory import MemoryManager
from shared.llm import generate_json_with_failover
from agents.social_agent.schemas import Strategy

logger = get_logger("StrategistAgent")

# The comedic styles the Strategist picks from. Analytics scores these same names,
# and higher-scoring styles are picked more often (A/B testing).
MEME_ARCHETYPES = [
    "SARCASTIC_REALIST",    # Sharp, witty, roasting retail mistakes with comedy
    "EXHAUSTED_DAYTRADER",  # Sleep-deprived, coffee-fueled, staring at sideways candles
    "CHART_ADDICT",         # Drawing 40 Fibonacci lines and checking TradingView on dates
    "WICK_VICTIM",          # The tragic comedy of moving SL to breakeven and getting wicked
    "GOLD_DEGEN",           # The adrenaline and panic of trading XAUUSD 50-pip candles
]
DEFAULT_SCORE = 50


def choose_archetype(scores: dict | None, last_used: str | None) -> str:
    """Weighted random pick: better-scoring styles come up more, the last one is skipped."""
    scores = scores or {}
    options = [a for a in MEME_ARCHETYPES if a != last_used] or MEME_ARCHETYPES
    weights = [max(1, int(scores.get(a, DEFAULT_SCORE))) for a in options]
    return random.choices(options, weights=weights, k=1)[0]

class StrategistAgent:
    def __init__(self):
        self.memory = MemoryManager()
        
    def generate_persona(self, research_data: dict = None, analytics_data: dict = None) -> dict:
        logger.info("Selecting dynamic comedic meme strategy for trader persona...")
        
        history = self.memory.load_history()
        last_filter = history.get("last_emotional_filter", "None")
        
        scores = (analytics_data or {}).get("format_scores", {})
        chosen_archetype = choose_archetype(scores, last_filter)

        meme_formats = [
            "POV_MEME",             # "POV: You finally closed your losing trade..."
            "INTERNAL_MONOLOGUE",   # "Me analyzing 4H timeframe vs Me entering on 15s chart"
            "RELATABLE_TRUTH",      # Short, hilarious observation every trader knows
            "DAILY_ROUTINE_ROAST"   # 3-step schedule of pain & coffee
        ]
        chosen_format = random.choice(meme_formats)

        prompt = f"""
You are the creative strategist for a viral, meme-first social media brand run by an authentic day trader.
Your goal is to pick today's comedic angle for a purely MEME-BASED trading post.

Selected Comedic Archetype: {chosen_archetype}
Selected Meme Format: {chosen_format}

Previous filter used: {last_filter}

Market Context (flavor only, do not make this a serious report):
{research_data.get('macro_news', 'Normal market volatility') if research_data else 'Normal market volatility'}

Generate a short JSON strategy blueprint with:
1. "emotional_filter": "{chosen_archetype}"
2. "post_format": "{chosen_format}"
3. "core_theme": "A specific hilarious trader scenario (e.g., getting wicked out by 0.5 pips, moving SL to breakeven too early, revenge trading at 3 PM, staring at flat Asian session)."
4. "narrative_angle": "The punchline or comic angle that makes traders immediately laugh and say 'that's so me'."

Output ONLY valid JSON.
"""
        fallback = {
            "emotional_filter": chosen_archetype,
            "post_format": chosen_format,
            "core_theme": "Moving stop loss to breakeven 30 seconds before a massive expansion",
            "narrative_angle": "The universal pain of watching your breakeven get tapped to the exact pip before price flies to TP."
        }

        try:
            strategy = generate_json_with_failover(
                prompt_text=prompt,
                max_attempts=2,
                default_fallback=fallback,
                schema=Strategy,
            )
        except Exception as e:
            logger.error(f"Failed to generate meme strategy: {e}")
            return fallback
        if not isinstance(strategy, dict):
            return fallback
        # The style and format are chosen in code (for A/B scoring), not by the LLM
        return {**fallback, **strategy, "emotional_filter": chosen_archetype, "post_format": chosen_format}
