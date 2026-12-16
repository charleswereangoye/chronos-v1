"""Shape of the email sorting the briefing asks the LLM for."""

from typing import Literal

from pydantic import BaseModel, Field

Category = Literal["reply", "important", "fyi", "noise"]


class TriageItem(BaseModel):
    id: str
    category: Category
    why: str = Field(default="", max_length=160)


class Triage(BaseModel):
    emails: list[TriageItem] = Field(default_factory=list)
