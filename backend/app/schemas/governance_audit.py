"""Strict request schema for optional read-only disclosure scanning."""

from pydantic import BaseModel, ConfigDict, Field


class DisclosureScanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = False
    k: int = Field(default=5, ge=2, le=100)
    cells: list | dict = Field(default_factory=list)
