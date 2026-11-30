"""Strict HTTP contracts for the Core pilot library and its review workflow."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from domain.library import validate_source_url


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    @field_validator("*")
    @classmethod
    def plain_text_values(cls, value):
        if isinstance(value, str):
            try:
                value.encode("utf8")
            except UnicodeError:
                raise ValueError("El texto debe ser Unicode válido.") from None
            if any(ord(char) < 32 and char not in "\n\r\t" for char in value):
                raise ValueError(
                    "El texto contiene caracteres de control no admitidos."
                )
        return value


class VersionInput(InputModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=200)
    author: str | None = Field(default=None, min_length=1, max_length=200)
    resource_type: Literal["article", "report", "protocol", "data_reference"]
    license: str = Field(min_length=1, max_length=200)
    source_url: str = Field(min_length=8, max_length=2000)
    lake_id: UUID
    visibility: Literal["private", "organization", "public"] = "private"
    description: str = Field(default="", max_length=8000)

    @field_validator("source_url")
    @classmethod
    def valid_source(cls, value):
        return validate_source_url(value)


class ResourceInput(VersionInput):
    organization_id: UUID


class VersionEdit(VersionInput):
    expected_revision: int = Field(ge=1)


class RevisionInput(InputModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    expected_revision: int = Field(ge=1)


class ReviewDecision(RevisionInput):
    decision: Literal["approved", "rejected"]
    reason: str = Field(min_length=1, max_length=2000)


class PublishInput(RevisionInput):
    expected_selected_version_id: UUID


class ResourceReportInput(InputModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reason: str = Field(min_length=1, max_length=2000)


class ResolveReportInput(ResourceReportInput):
    pass
