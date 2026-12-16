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
from core.prompts import render
from agents.job_seeking.schemas import CandidateProfile

logger = logging.getLogger("ProfileSynthesizer")

CACHE_TTL_HOURS = 6


def keep_known_skills(tailored: Dict[str, Any], base: Dict[str, Any]) -> Dict[str, Any]:
    """Drop any skill the base profile doesn't have: tailoring may reorder skills, never add them.

    "Python 3" for "Python" is kept: a skill counts as known if either name contains the other.
    """
    known = [str(s).lower() for s in base.get("skills", [])]
    skills = tailored.get("skills") or []
    kept = [s for s in skills if any(k in str(s).lower() or str(s).lower() in k for k in known)]
    dropped = [s for s in skills if s not in kept]
    if dropped:
        logger.warning(f"Tailoring added skills the candidate doesn't have; removed: {dropped}")
    return {**tailored, "skills": kept}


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
        prompt = render(
            "jobs.profile_build",
            base_profile=json.dumps(base, indent=2, ensure_ascii=False),
            linkedin=json.dumps(linkedin_data, indent=2),
            github=json.dumps(github_data, indent=2),
            resume=resume_text if resume_text else "No local base resume PDF supplied. Derive strictly from LinkedIn & GitHub.",
        )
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
        tailor_prompt = render(
            "jobs.profile_tailor",
            skills=", ".join(base_profile.get("skills", [])),
            job_description=job_description[:4000],
            base_profile=json.dumps(base_profile, indent=2),
        )
        try:
            tailored_profile = generate_json_with_failover(
                prompt_text=tailor_prompt,
                max_attempts=2,
                default_fallback=base_profile,
                schema=CandidateProfile,
            )
            # Guarantee identity & contact info is always fully preserved
            return self._ensure_contact_fields(keep_known_skills(tailored_profile, base_profile))
        except Exception as e:
            logger.error(f"Tailoring failed, returning base profile: {e}")
            return base_profile
