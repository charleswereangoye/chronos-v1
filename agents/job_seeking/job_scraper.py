import logging
import requests
import json
from typing import List, Dict, Any
from agents.job_seeking.profile_synthesizer import ProfileSynthesizer
from shared.llm import generate_content_with_failover
from core.prompts import render
from core.safety import screen

logger = logging.getLogger("JobScraper")

NON_TECH_TERMS = [
    "gardener", "driver", "nurse", "teacher", "chef", "cook", "scheduler",
    "estimator", "receptionist", "plumber", "technician", "sales rep",
    "account executive", "customer success", "warehouse", "cleaner", "barista",
    "consultant at self-employed", "electrician", "mechanic"
]

SOFTWARE_TERMS = [
    "software", "developer", "engineer", "frontend", "front-end", "backend",
    "back-end", "full stack", "fullstack", "full-stack", "web developer",
    "python", "react", "typescript", "javascript", "node", "next.js",
    "fastapi", "flask", "django", "programmer", "coding", "intern", "app developer",
    "data engineer", "ai engineer", "cloud infrastructure"
]

SENIOR_TERMS = [
    "senior", "sr.", "sr ", "principal", "staff", "lead", "director",
    "vp ", "head of", "architect", "manager", "7+ years", "8+ years", "10+ years"
]

class JobScraper:
    def __init__(self):
        self.synthesizer = ProfileSynthesizer()

    def is_early_career_friendly(self, job_title: str, description: str = "", tags: List[str] | None = None) -> bool:
        """Helper for backwards compatibility and unit testing."""
        return self.is_relevant_job(title=job_title, tags=tags or [], description=description, seniority_level="junior")

    def is_relevant_job(self, title: str, tags: List[str], description: str, seniority_level: str = "junior") -> bool:
        """Filters jobs based on domain relevance and the candidate's current seniority level."""
        title_lower = title.lower()
        tags_str = " ".join([str(t).lower() for t in tags])
        desc_lower = description.lower()

        # Hard exclude non-tech / irrelevant professions
        if any(term in title_lower for term in NON_TECH_TERMS):
            return False

        # Exclude German speaking requirements and paid application sites
        if any(term in title_lower or term in desc_lower for term in ["german", "deutsch", "pay to apply", "application fee"]):
            return False

        # Must have software/tech relevance in title, tags, or description
        is_software = (
            any(term in title_lower for term in SOFTWARE_TERMS)
            or any(term in tags_str for term in ["dev", "software", "programming", "python", "react", "typescript", "fullstack", "backend", "frontend"])
        )
        if not is_software:
            return False

        # Seniority check for early-career / junior candidates
        if seniority_level in ["intern", "junior", "entry-level", "student"]:
            if any(term in title_lower for term in SENIOR_TERMS):
                return False

        return True

    def fetch_remotive_jobs(self, seniority_level: str = "junior", filter_jobs: bool = True) -> List[Dict[str, Any]]:
        try:
            url = "https://remotive.com/api/remote-jobs?category=software-dev&limit=40"
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200:
                jobs = resp.json().get("jobs", [])
                filtered = []
                for j in jobs:
                    title = j.get("title", "")
                    tags = j.get("tags", [])
                    desc = (j.get("description") or "")[:400]
                    if not filter_jobs or self.is_relevant_job(title, tags, desc, seniority_level):
                        filtered.append({
                            "source": "Remotive",
                            "title": title,
                            "company": j.get("company_name", "Unknown"),
                            "url": j.get("url", ""),
                            "tags": tags,
                            "description": desc
                        })
                return filtered[:12 if filter_jobs else 30]
        except Exception as e:
            logger.warning(f"Failed to fetch Remotive jobs: {e}")
        return []

    def fetch_arbeitnow_jobs(self, seniority_level: str = "junior", filter_jobs: bool = True) -> List[Dict[str, Any]]:
        try:
            url = "https://www.arbeitnow.com/api/job-board-api"
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200:
                jobs = resp.json().get("data", [])
                filtered = []
                for j in jobs:
                    title = j.get("title", "")
                    tags = j.get("tags", [])
                    desc = (j.get("description") or "")[:400]
                    if not filter_jobs or self.is_relevant_job(title, tags, desc, seniority_level):
                        filtered.append({
                            "source": "Arbeitnow",
                            "title": title,
                            "company": j.get("company_name", "Unknown"),
                            "url": j.get("url", ""),
                            "tags": tags,
                            "description": desc
                        })
                return filtered[:12 if filter_jobs else 30]
        except Exception as e:
            logger.warning(f"Failed to fetch Arbeitnow jobs: {e}")
        return []

    def fetch_remoteok_jobs(self, seniority_level: str = "junior", filter_jobs: bool = True) -> List[Dict[str, Any]]:
        try:
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
            resp = requests.get("https://remoteok.com/api", headers=headers, timeout=10)
            if resp.status_code == 200:
                raw_jobs = resp.json()
                filtered = []
                for j in raw_jobs:
                    if isinstance(j, dict) and j.get("position"):
                        title = j.get("position", "")
                        tags = j.get("tags", [])
                        desc = (j.get("description") or "")[:400]
                        if not filter_jobs or self.is_relevant_job(title, tags, desc, seniority_level):
                            filtered.append({
                                "source": "RemoteOK",
                                "title": title,
                                "company": j.get("company", "Unknown"),
                                "url": j.get("url", ""),
                                "tags": tags,
                                "description": desc
                            })
                return filtered[:12 if filter_jobs else 30]
        except Exception as e:
            logger.warning(f"Failed to fetch RemoteOK jobs: {e}")
        return []

    def fetch_jobicy_jobs(self, seniority_level: str = "junior", filter_jobs: bool = True) -> List[Dict[str, Any]]:
        try:
            url = "https://jobicy.com/api/v2/remote-jobs?count=30&tag=software-engineering"
            resp = requests.get(url, timeout=10)
            if resp.status_code == 200:
                jobs = resp.json().get("jobs", [])
                filtered = []
                for j in jobs:
                    title = j.get("jobTitle", "")
                    tags = j.get("jobType", [])
                    desc = (j.get("jobExcerpt") or "")[:400]
                    if not filter_jobs or self.is_relevant_job(title, tags, desc, seniority_level):
                        filtered.append({
                            "source": "Jobicy",
                            "title": title,
                            "company": j.get("companyName", "Unknown"),
                            "url": j.get("url", ""),
                            "tags": tags,
                            "description": desc
                        })
                return filtered[:10 if filter_jobs else 30]
        except Exception as e:
            logger.warning(f"Failed to fetch Jobicy jobs: {e}")
        return []

    async def find_matches(self, force_refresh_profile: bool = False) -> str:
        logger.info("Retrieving live candidate profile for job radar matching...")
        candidate_data = await self.synthesizer.get_base_profile(force_refresh=force_refresh_profile)
        
        seniority = candidate_data.get("seniority_level", "junior")
        logger.info(f"Scanning remote job boards matching candidate level: '{seniority}'...")

        # With the relevance model, fetch listings unfiltered and let it rank them;
        # without it, each board's keyword filter applies as before
        from agents.job_seeking import relevance

        use_model = relevance.embedder() is not None
        from agents.job_seeking import sources as extra

        boards = {"Remotive": self.fetch_remotive_jobs, "Arbeitnow": self.fetch_arbeitnow_jobs,
                  "RemoteOK": self.fetch_remoteok_jobs, "Jobicy": self.fetch_jobicy_jobs}
        counts: dict[str, int] = {}
        all_jobs = []
        for name, fetch in boards.items():
            found = fetch(seniority_level=seniority, filter_jobs=not use_model)
            counts[name] = len(found)
            all_jobs += found
        for name, found in extra.extra_sources(candidate_data):
            if not use_model:  # without the model, the same keyword rules as the boards
                found = [j for j in found if self.is_relevant_job(j["title"], j.get("tags", []), j.get("description", ""), seniority)]
            counts[name] = len(found)
            all_jobs += found
        self.last_counts = counts
        seen, unique = set(), []
        for j in all_jobs:  # the same job is often listed twice
            k = (str(j.get("title", "")).strip().lower(), str(j.get("company", "")).strip().lower())
            if k not in seen:
                seen.add(k)
                unique.append(j)
        fetched = len(unique)
        all_jobs = unique
        if use_model:
            all_jobs = relevance.relevant(
                all_jobs, candidate_data,
                keyword_filter=lambda j: self.is_relevant_job(j["title"], j.get("tags", []), j.get("description", ""), seniority),
            )
            logger.info(f"Relevance model kept {len(all_jobs)} listings, best first.")
        
        if not all_jobs:
            return "ℹ️ No remote openings matching your criteria found on the monitored boards right now. Check back shortly!"

        for job in all_jobs:
            job["description"] = screen(job.get("description", ""), source=f"{job.get('source')} listing").text

        skills_list = candidate_data.get("skills", [])
        skills_str = ", ".join(skills_list) if isinstance(skills_list, list) else str(skills_list)
        projects_list = candidate_data.get("top_projects", [])
        projects_str = ", ".join(projects_list) if isinstance(projects_list, list) else str(projects_list)

        prompt = render(
            "jobs.job_match",
            name=candidate_data.get("name"),
            title=candidate_data.get("title"),
            current_status=candidate_data.get("current_status"),
            seniority=seniority,
            skills=skills_str,
            projects=projects_str,
            location=candidate_data.get("location"),
            jobs=json.dumps(all_jobs[:25], indent=2),
        )
        response = generate_content_with_failover(prompt_text=prompt)
        how = (f"Ranked by the local relevance model: kept {len(all_jobs)} of {fetched} listings."
               if use_model else "Filtered by keywords (the job relevance model isn't installed).")
        how += " Sources: " + ", ".join(f"{name} {n}" for name, n in counts.items()) + "."
        return f"{response.text.strip()}\n\n_{how}_"
