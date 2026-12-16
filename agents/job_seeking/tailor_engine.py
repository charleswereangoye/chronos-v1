import os
import uuid
import logging
from playwright.async_api import async_playwright
from colorthief import ColorThief
from jinja2 import Environment, FileSystemLoader, select_autoescape

logger = logging.getLogger(__name__)

class TailorEngine:
    def __init__(self):
        self.template_dir = os.path.join(os.path.dirname(__file__), 'templates')
        self.output_dir = os.path.join(os.path.dirname(__file__), 'state', 'output')
        os.makedirs(self.output_dir, exist_ok=True)
        
        # Autoescape: CV text partly comes from the LLM and scraped job pages, so it must never become HTML/JS
        self.jinja_env = Environment(
            loader=FileSystemLoader(self.template_dir), autoescape=select_autoescape(["html"])
        )

    async def get_brand_color(self, url: str) -> str:
        """
        Visits the URL, takes a screenshot, extracts the dominant color, and returns the HEX code.
        """
        temp_img = os.path.join(self.output_dir, f"temp_screenshot_{uuid.uuid4().hex}.png")
        fallback_color = "#333333"
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.goto(url, wait_until="networkidle", timeout=30000)
                await page.screenshot(path=temp_img)
                await browser.close()
                
            color_thief = ColorThief(temp_img)
            dominant_color = color_thief.get_color(quality=1)
            r, g, b = dominant_color
            
            luminance = (0.299 * r + 0.587 * g + 0.114 * b)
            if luminance > 200:
                palette = color_thief.get_palette(color_count=6, quality=1)
                for pr, pg, pb in palette:
                    plum = (0.299 * pr + 0.587 * pg + 0.114 * pb)
                    if plum < 180:
                        r, g, b = pr, pg, pb
                        break
                else:
                    r = max(0, int(r * 0.6))
                    g = max(0, int(g * 0.6))
                    b = max(0, int(b * 0.6))

            hex_color = "#{:02x}{:02x}{:02x}".format(r, g, b)
            return hex_color
        except Exception as e:
            logger.error(f"Failed to get brand color from {url}: {e}")
            return fallback_color
        finally:
            if os.path.exists(temp_img):
                os.remove(temp_img)

    def render_html_cv(self, color_hex: str, candidate_data: dict) -> str:
        """
        Injects the HEX code and candidate data into resume_template.html.
        """
        try:
            template = self.jinja_env.get_template('resume_template.html')
            return template.render(dynamic_color=color_hex, candidate=candidate_data)
        except Exception as e:
            logger.error(f"Failed to render HTML CV: {e}")
            raise

    async def generate_pdf(self, html_content: str, output_path: str):
        """
        Renders the final HTML and saves it as a high-resolution, print-ready PDF.
        """
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(html_content, wait_until="networkidle")
                await page.pdf(
                    path=output_path, 
                    print_background=True, 
                    format="A4",
                    margin={"top": "0", "right": "0", "bottom": "0", "left": "0"}
                )
                await browser.close()
            logger.info(f"Successfully generated PDF at {output_path}")
        except Exception as e:
            logger.error(f"Failed to generate PDF: {e}")
            raise
