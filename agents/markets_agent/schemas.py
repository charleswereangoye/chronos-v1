"""Shape of the answer the markets explainer asks the LLM for."""

from pydantic import BaseModel, Field


class Explanation(BaseModel):
    """Plain-words explanation of a setup the code found. It holds no levels of its own."""

    thesis: str = Field(min_length=20, max_length=900)
