"""Shared Pydantic configuration for every public model.

The public API is camelCase; the Python code is snake_case. One alias
generator keeps those from drifting, and ``extra="forbid"`` means an unknown
field in a request is an error rather than something silently dropped --
a caller that misspells ``expectedScreenVersion`` must be told, not ignored.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class ApiModel(BaseModel):
    """Base for request and response bodies."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=False,
        str_strip_whitespace=False,
    )


class StrictApiModel(ApiModel):
    """Immutable variant, for values that must not be mutated after capture."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
    )
