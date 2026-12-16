from shared.logger import get_logger
from shared.llm import generate_json_with_failover
from core.prompts import render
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
        
        prompt = render(
            "social.critic",
            image_quote=content.get("image_quote"),
            x_post_text=content.get("x_post_text"),
            meta_caption=content.get("meta_caption"),
            archetype=persona_profile.get("emotional_filter", "MEME"),
        )
        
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
