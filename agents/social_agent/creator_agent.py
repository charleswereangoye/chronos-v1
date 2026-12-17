import datetime
from shared.logger import get_logger
from shared.memory import MemoryManager
from shared.llm import generate_json_with_failover
from core.prompts import render
from agents.social_agent.schemas import SocialPost

logger = get_logger("CreatorAgent")

class CreatorAgent:
    def __init__(self):
        self.memory = MemoryManager()
        
    def generate_unique_quote(self, persona_profile: dict, critic_feedback: str | None = None) -> dict:
        emotional_filter = persona_profile.get('emotional_filter', 'SARCASTIC_REALIST')
        post_format = persona_profile.get('post_format', 'POV_MEME')
        core_theme = persona_profile.get('core_theme', 'Trading struggles')
        narrative_angle = persona_profile.get('narrative_angle', 'Relatable pain')
        
        logger.info(f"Generating viral MEME quote for archetype: {emotional_filter} ({post_format})")
        history = self.memory.load_history()
        past_quotes = set(history.get("quotes", []))
        last_caption_start = history.get("last_caption_start", "None")
        
        current_time_str = datetime.datetime.now().strftime("%A, %I:%M %p")

        feedback_section = ""
        if critic_feedback:
            feedback_section = f"\nCRITICAL FEEDBACK: {critic_feedback}\nYou MUST adjust your humor accordingly.\n"

        prompt = render(
            "social.creator",
            emotional_filter=emotional_filter,
            post_format=post_format,
            core_theme=core_theme,
            narrative_angle=narrative_angle,
            feedback_section=feedback_section,
            current_time=current_time_str,
            last_caption_start=last_caption_start,
        )
        
        for attempt in range(1, 6):
            try:
                content = generate_json_with_failover(prompt_text=prompt, max_attempts=1, schema=SocialPost)
                image_quote = content.get("image_quote", "").strip()
                
                if not image_quote:
                    continue
                    
                if image_quote not in past_quotes:
                    return content
                else:
                    logger.warning(f"Duplicate quote detected on attempt {attempt}. Regenerating...")
            except Exception as e:
                logger.error(f"Failed to generate quote on attempt {attempt}: {e}")
                
        fallback_quote = "POV: You moved your stop loss to breakeven, got wicked out by 0.2 pips, and watched price fly 200 pips to your target."
        return {
            "image_quote": fallback_quote,
            "x_post_text": f"{fallback_quote} #trading #forexmemes #daytrader #xauusd",
            "meta_caption": "Every single time. The market saw my breakeven and took it personally. 💀☕ #daytrading #forex #tradinghumor #retailtrader"
        }
