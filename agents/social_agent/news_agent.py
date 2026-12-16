from shared.logger import get_logger
from shared.llm import generate_json_with_failover
from core.prompts import render
from agents.social_agent.schemas import NewsPost

logger = get_logger("NewsAgent")

class NewsAgent:
    def __init__(self):
        pass

    def generate_news_post(self, research_data: dict) -> dict:
        """
        Generates a concise breaking news summary suitable for a social media post,
        given the latest macro news from the ResearchAgent.
        """
        logger.info("Generating breaking news post based on research data...")
        
        macro_news = research_data.get("macro_news", "No recent news available.")
        
        prompt = render("social.news", macro_news=macro_news)

        fallback = {
            "news_content": "High Impact Market Update",
            "x_post_text": "High Impact Market Update. Keep risk tightly managed today. #Forex #Gold #Economy",
            "meta_caption": "High impact market updates today. Protect your capital and manage your risk. 📊📉 #news #finance #markets"
        }

        try:
            content = generate_json_with_failover(
                prompt_text=prompt,
                max_attempts=3,
                default_fallback=fallback,
                schema=NewsPost,
            )
            if "x_post_text" not in content and "news_content" in content:
                content["x_post_text"] = f"{content['news_content']} #news #markets"
            return content
        except Exception as e:
            logger.error(f"News generation failed: {e}")
            return fallback
