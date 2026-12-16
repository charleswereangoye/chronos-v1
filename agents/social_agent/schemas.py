"""Shapes of the JSON answers the social sub-agents ask the LLM for.

The gateway gives each schema to the model and checks the answer against it;
an answer that doesn't match is asked again.
"""

from pydantic import BaseModel, ConfigDict, Field


class Strategy(BaseModel):
    emotional_filter: str
    post_format: str
    core_theme: str
    narrative_angle: str


class SocialPost(BaseModel):
    """Image text, X post and Meta caption: used by the Creator and the Serious agent."""

    image_quote: str = Field(min_length=1)
    x_post_text: str
    meta_caption: str


class CriticVerdict(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    passed: bool = Field(alias="pass")
    feedback: str = ""


class NewsPost(BaseModel):
    news_content: str = Field(min_length=1)
    meta_caption: str
    x_post_text: str = ""


class BreakingNews(BaseModel):
    is_breaking: bool
    event_summary: str = ""


class MemeVideo(BaseModel):
    overlay_text: str = Field(min_length=1)
    caption: str
    hashtags: str


class MemeCaption(BaseModel):
    caption: str
    hashtags: str
