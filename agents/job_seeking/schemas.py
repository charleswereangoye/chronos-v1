"""Shape of the candidate profile the job agents ask the LLM to build and tailor."""

from pydantic import BaseModel, Field

from core.profile import Education, Experience, Project


class CandidateProfile(BaseModel):
    name: str
    email: str = ""
    phone: str = ""
    location: str = ""
    portfolio: str = ""
    github: str = ""
    linkedin: str = ""
    title: str = ""
    seniority_level: str = "junior"
    current_status: str = ""
    target_company: str = ""
    summary: str = ""
    skills: list[str] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
