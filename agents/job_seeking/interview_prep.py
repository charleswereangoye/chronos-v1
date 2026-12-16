import os
import logging
from playwright.async_api import async_playwright
from agents.job_seeking.profile_synthesizer import ProfileSynthesizer
from agents.job_seeking.html_cleaner import clean_html_to_text
from core.safety import screen
from shared.llm import generate_content_with_failover
from core.prompts import render

logger = logging.getLogger("InterviewPrepBot")

class InterviewPrepBot:
    def __init__(self):
        self.synthesizer = ProfileSynthesizer()
        self.output_dir = os.path.join(os.path.dirname(__file__), 'state', 'output')
        os.makedirs(self.output_dir, exist_ok=True)

    async def scrape_job_description(self, url: str) -> str:
        raw_html = ""
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.goto(url, wait_until="domcontentloaded", timeout=25000)
                raw_html = await page.content()
                await browser.close()
        except Exception as e:
            logger.warning(f"Failed to scrape job description from {url}: {e}")
            raw_html = f"Job Posting URL: {url}"
            
        return screen(clean_html_to_text(raw_html, max_chars=4500), source=f"job page {url}").text

    async def generate_prep_guide(self, url_or_text: str) -> str:
        if url_or_text.startswith("http://") or url_or_text.startswith("https://"):
            logger.info(f"Scraping job posting for interview prep from: {url_or_text}...")
            job_description = await self.scrape_job_description(url_or_text)
        else:
            job_description = url_or_text[:4500]
            
        logger.info("Retrieving candidate data for interview prep...")
        candidate_data = await self.synthesizer.synthesize(job_description=job_description)
        
        prompt = render("jobs.interview_prep", candidate_data=candidate_data, job_description=job_description)
        response = generate_content_with_failover(prompt_text=prompt)
        return response.text.strip()
