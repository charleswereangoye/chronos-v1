from shared.logger import get_logger
from shared.llm import generate_json_with_failover
from agents.social_agent.schemas import CriticVerdict

logger = get_logger("CriticAgent")

class CriticAgent:
    def __init__(self):
        pass

    def evaluate_content(self, content: dict, persona_profile: dict) -> dict:
        """
        Evaluates the generated meme content against strict quality and humor criteria.
        Returns a dict: {"pass": True/False, "feedback": "string explaining why"}
        """
        logger.info("Evaluating meme content quality...")
        
        prompt = f"""
You are a viral Social Media Editor and Meme Critic for trader comedy accounts.
Your job is to review this generated trader meme post:

Quote: {content.get('image_quote')}
X Post: {content.get('x_post_text')}
Meta Caption: {content.get('meta_caption')}
Target Meme Archetype: {persona_profile.get('emotional_filter', 'MEME')}

CRITICAL EVALUATION CRITERIA:
1. IS IT ACTUALLY A MEME / HUMOROUS?
   - REJECT (FAIL) if it sounds like serious advice, guru preaching, or motivational quotes.
   - PASS if it's funny, sarcastic, a relatable POV, or mocks trading struggles.
2. ZERO AI CLICHÉS:
   - REJECT if it contains words like 'tapestry', 'navigate', 'profound', 'discipline requires', 'beacon'.
3. NATURAL HUMAN WRITING:
   - Does it sound like an authentic day trader texting in a chat or posting on X?

Output ONLY a JSON object:
{{
    "pass": true or false,
    "feedback": "Short specific feedback if failed (e.g., 'Too preachy, make it a funny POV meme instead')"
}}
"""
        
        # No "pass" fallback: if the critic can't run, the draft is marked unreviewed, never approved.
        try:
            result = generate_json_with_failover(prompt_text=prompt, max_attempts=2, schema=CriticVerdict)
        except Exception as e:
            logger.warning(f"Critic unavailable ({e}); the draft will be flagged as not reviewed.")
            return {"pass": False, "feedback": "", "unavailable": True}
        if not isinstance(result, dict) or not isinstance(result.get("pass"), bool):
            logger.warning(f"Critic returned an unusable verdict: {result!r}")
            return {"pass": False, "feedback": "", "unavailable": True}
        if result["pass"]:
            logger.info("Critic Agent: Content PASSED (Valid meme format).")
        else:
            logger.warning(f"Critic Agent: Content FAILED. Feedback: {result.get('feedback')}")
        return {"pass": result["pass"], "feedback": result.get("feedback", ""), "unavailable": False}
