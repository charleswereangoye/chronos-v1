import os
import json
import logging
from datetime import datetime, timedelta
from typing import Optional, Dict, Any

from agents.job_seeking.github_fetcher import GithubFetcher
from agents.job_seeking.linkedin_scraper import LinkedinScraper
from agents.job_seeking.resume_parser import ResumeParser
from core.profile import load_profile
from shared.llm import generate_json_with_failover
from agents.job_seeking.schemas import CandidateProfile

logger = logging.getLogger("ProfileSynthesizer")

CACHE_TTL_HOURS = 6


class ProfileSynthesizer:
    def __init__(self):
        self.github = GithubFetcher()
        self.linkedin = LinkedinScraper()
        self.resume = ResumeParser()
        self.state_dir = os.path.join(os.path.dirname(__file__), "state")
        self.cache_file = os.path.join(self.state_dir, "base_profile_cache.json")
        os.makedirs(self.state_dir, exist_ok=True)

    def _load_cached_profile(self) -> Optional[Dict[str, Any]]:
        if os.path.exists(self.cache_file):
            try:
                with open(self.cache_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict) and data.get("name") and data.get("skills"):
                        synthesized_at_str = data.get("synthesized_at")
                        if synthesized_at_str:
                            try:
                                synth_time = datetime.fromisoformat(synthesized_at_str)
                                if datetime.now() - synth_time < timedelta(hours=CACHE_TTL_HOURS):
                                    logger.info("Loaded fresh base candidate profile from cache.")
                                    return self._ensure_contact_fields(data)
                                else:
                                    logger.info("Profile cache has expired (> 6 hours). Refreshing...")
                                    return None
                            except Exception:
                                pass
                        return self._ensure_contact_fields(data)
            except Exception as e:
                logger.warning(f"Failed to read cache file: {e}")
        return None

    def _ensure_contact_fields(self, profile: Dict[str, Any]) -> Dict[str, Any]:
        for k, v in load_profile().contact().items():
            if not profile.get(k):
                profile[k] = v
        return profile

    def _save_cached_profile(self, profile_data: Dict[str, Any]):
        try:
            profile_data["synthesized_at"] = datetime.now().isoformat()
            profile_data = self._ensure_contact_fields(profile_data)
            temp_file = os.path.join(self.state_dir, f".tmp_cache_{os.getpid()}.json")
            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(profile_data, f, indent=4)
            os.replace(temp_file, self.cache_file)
            logger.info("Saved base candidate profile to cache.")
        except Exception as e:
            logger.error(f"Failed to save profile cache: {e}")

    async def get_base_profile(self, force_refresh: bool = False) -> Dict[str, Any]:
        """Gets or builds the master base profile dynamically from Resume, GitHub, and LinkedIn."""
        if not force_refresh:
            cached = self._load_cached_profile()
            if cached:
                return cached

        logger.info("Gathering live candidate data from LinkedIn, GitHub, and Resume...")
        resume_text = self.resume.extract_text()
        github_data = self.github.fetch_user_data()
        linkedin_data = await self.linkedin.scrape_profile()

        base = load_profile().candidate()
        prompt = f"""
You are an expert technical talent agent and recruiter.
Analyze the candidate's real-time data from LinkedIn, GitHub, and Resume to dynamically construct an accurate, up-to-date master candidate profile.

CRITICAL INSTRUCTIONS:
1. LIVE DATA IS THE AUTHORITATIVE SOURCE OF TRUTH:
   - Always prioritize live LinkedIn data and GitHub repository activities for current title, current employer/role, graduation status, and newest technical skills.
   - If LinkedIn shows a new position (e.g. starting at a new company or moving from an intern to a full-time engineer), immediately reflect that new role at the top of the `experience` list and update `title` and `seniority_level`.
   - If GitHub shows newly created repositories, languages, or architectural stacks, dynamically incorporate those verified skills into the profile.
   - Use the base resume as a foundational reference for historical project context and education credentials.
2. DYNAMICALLY DERIVE SENIORITY & STATUS:
   - Determine the candidate's professional level (intern, entry-level, junior, mid-level, or senior) strictly from their live LinkedIn headline/experience and GitHub activity.
3. EXTRACT VERIFIED SKILLS, EXPERIENCES & TECHNICAL PROJECTS:
   - Extract verified languages, frameworks, databases, and DevOps tools directly from GitHub repositories and LinkedIn skills.
   - Start from the owner-maintained BASE PROFILE below and keep its experience, projects and education unless live data shows a newer version.
   - Never invent roles, employers, degrees or skills that no source shows.
4. CONTACT DETAILS: copy name, email, phone, location, portfolio, github and linkedin exactly from the BASE PROFILE.
5. ABSOLUTELY NO em-dashes (—). Use standard hyphens (-) or colons (:).
6. Return ONLY valid JSON with the same keys and structure as the BASE PROFILE:
   name, email, phone, location, portfolio, github, linkedin, title, seniority_level
   (intern | entry-level | junior | mid-level | senior), current_status, target_company (empty string),
   summary (2-3 sentences), skills (list of strings), experience (list of {{role, company, duration, highlights}}),
   projects (list of {{name, role, stack, highlights}}), education (list of {{degree, institution, location, year}}).

--- BASE PROFILE (owner-maintained) ---
{json.dumps(base, indent=2, ensure_ascii=False)}

LIVE CANDIDATE DATA:
--- LINKEDIN ---
{json.dumps(linkedin_data, indent=2)}

--- GITHUB ---
{json.dumps(github_data, indent=2)}

--- RESUME ---
{resume_text if resume_text else "No local base resume PDF supplied. Derive strictly from LinkedIn & GitHub."}
"""
        fallback_profile = base

        try:
            profile = generate_json_with_failover(
                prompt_text=prompt,
                max_attempts=3,
                default_fallback=fallback_profile,
                schema=CandidateProfile,
            )
            profile = self._ensure_contact_fields(profile)
            self._save_cached_profile(profile)
            return profile
        except Exception as e:
            logger.error(f"Failed to synthesize profile: {e}")
            return self._ensure_contact_fields(fallback_profile)

    async def synthesize(self, job_description: Optional[str] = None, force_refresh: bool = False) -> Dict[str, Any]:
        """Synthesizes candidate profile, tailoring it specifically to a target job description."""
        base_profile = await self.get_base_profile(force_refresh=force_refresh)
        
        if not job_description or not job_description.strip():
            return base_profile

        logger.info("Tailoring candidate profile to target job description...")
        tailor_prompt = f"""
You are an expert technical resume strategist.
Tailor the candidate's JSON profile to align directly with the target job requirements below.

CRITICAL INSTRUCTIONS:
1. KEEP THE PROFILE AUTHENTIC: Emphasize real skills ({', '.join(base_profile.get('skills', []))}) matching the job description without fabricating unearned experience.
2. ABSOLUTELY NO em-dashes (—).
3. Align `summary`, `skills`, `experience.highlights`, and `projects` to the tech stack in the job description.
4. Extract `target_company` accurately.
5. Return ONLY valid JSON matching the schema.

--- TARGET JOB DESCRIPTION ---
{job_description[:4000]}

--- BASE CANDIDATE PROFILE ---
{json.dumps(base_profile, indent=2)}
"""
        try:
            tailored_profile = generate_json_with_failover(
                prompt_text=tailor_prompt,
                max_attempts=2,
                default_fallback=base_profile,
                schema=CandidateProfile,
            )
            # Guarantee identity & contact info is always fully preserved
            return self._ensure_contact_fields(tailored_profile)
        except Exception as e:
            logger.error(f"Tailoring failed, returning base profile: {e}")
            return base_profile
