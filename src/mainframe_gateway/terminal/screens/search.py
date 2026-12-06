"""Searching and extracting against a fixed-width buffer.

Every mode works on the untrimmed buffer and returns one-based coordinates.
Regions are rectangular and validated against the negotiated geometry before
any arithmetic runs, so an out-of-range request is a typed error rather than a
slice that silently returns the wrong part of the screen.

The regex mode is deliberately constrained. A caller-supplied pattern is
caller-supplied compute: nested quantifiers over an 80-character row are
cheap, but the same pattern over a region of a 62x160 screen is not, and
catastrophic backtracking has no timeout in Python's ``re``. So patterns are
length-limited, screened for the nested-quantifier shapes that cause it, and
matched row by row rather than against the whole buffer.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from mainframe_gateway.models.actions import Occurrence, SearchMode, SearchRegion
from mainframe_gateway.models.errors import ErrorCode, ValidationError
from mainframe_gateway.models.screens import Geometry

MAX_PATTERN_LENGTH = 128

#: Shapes that cause catastrophic backtracking. Refused rather than bounded,
#: because there is no portable way to bound a Python regex at match time.
_DANGEROUS = (
    re.compile(r"\([^)]*[+*]\)[+*]"),  # (a+)+ , (a*)*
    re.compile(r"\([^)]*\{\d+,\}\)[+*{]"),  # (a{2,})+
    re.compile(r"\([^|)]*\|[^)]*\)[+*]\s*[+*]"),  # (a|b)*+
)


@dataclass(frozen=True, slots=True)
class Hit:
    row: int
    column: int
    text: str


def validate_region(region: SearchRegion, geometry: Geometry) -> None:
    if region.top_row > region.bottom_row or region.left_column > region.right_column:
        raise ValidationError(
            ErrorCode.INVALID_COORDINATES,
            "search region corners are inverted: top/left must not exceed bottom/right",
        )
    geometry.validate_position(region.top_row, region.left_column)
    geometry.validate_position(region.bottom_row, region.right_column)


def compile_pattern(text: str, mode: SearchMode, *, wildcard: str = "?") -> re.Pattern[str]:
    """Build the pattern for a search mode, refusing dangerous ones."""
    if len(text) > MAX_PATTERN_LENGTH:
        raise ValidationError(
            ErrorCode.INVALID_REQUEST,
            f"search text is {len(text)} characters, over the {MAX_PATTERN_LENGTH} limit",
        )

    match mode:
        case SearchMode.EXACT:
            return re.compile(re.escape(text))
        case SearchMode.CASE_INSENSITIVE:
            return re.compile(re.escape(text), re.IGNORECASE)
        case SearchMode.WILDCARD:
            escaped = re.escape(text).replace(re.escape(wildcard), ".")
            return re.compile(escaped)
        case SearchMode.REGEX:
            for dangerous in _DANGEROUS:
                if dangerous.search(text):
                    raise ValidationError(
                        ErrorCode.INVALID_REQUEST,
                        "regex contains a nested quantifier that can backtrack "
                        "catastrophically; rewrite it or use wildcard mode",
                    )
            try:
                return re.compile(text)
            except re.error as exc:
                raise ValidationError(
                    ErrorCode.INVALID_REQUEST, f"regex is not valid: {exc}"
                ) from exc
    raise ValidationError(ErrorCode.INVALID_REQUEST, f"unknown search mode {mode}")


def search(
    buffer: str,
    geometry: Geometry,
    text: str,
    *,
    mode: SearchMode = SearchMode.EXACT,
    occurrence: Occurrence = Occurrence.FIRST,
    region: SearchRegion | None = None,
    wildcard: str = "?",
) -> list[Hit]:
    """Find ``text``, row by row, within an optional region.

    Row-by-row is not an optimization: a match must not span a row boundary.
    On a 3270 screen the end of row 5 and the start of row 6 are adjacent
    addresses but not adjacent text, and a match across them would report a
    position no operator could point at.
    """
    if region is not None:
        validate_region(region, geometry)
        top, bottom = region.top_row, region.bottom_row
        left, right = region.left_column, region.right_column
    else:
        top, bottom = 1, geometry.rows
        left, right = 1, geometry.columns

    pattern = compile_pattern(text, mode, wildcard=wildcard)
    hits: list[Hit] = []
    for row in range(top, bottom + 1):
        start = geometry.address(row, left)
        segment = buffer[start : start + (right - left + 1)]
        for match in pattern.finditer(segment):
            hits.append(Hit(row=row, column=left + match.start(), text=match.group(0)))
            if occurrence is Occurrence.FIRST and hits:
                return hits[:1]
    if occurrence is Occurrence.LAST and hits:
        return hits[-1:]
    return hits


def extract_region(buffer: str, geometry: Geometry, row: int, column: int, length: int) -> str:
    """Absolute extraction. Coordinates validated first, always."""
    geometry.validate_region(row, column, length)
    start = geometry.address(row, column)
    return buffer[start : start + length]


def extract_to_end_of_line(buffer: str, geometry: Geometry, row: int, column: int) -> str:
    geometry.validate_position(row, column)
    length = geometry.columns - column + 1
    start = geometry.address(row, column)
    return buffer[start : start + length]


def extract_after_anchor(
    buffer: str,
    geometry: Geometry,
    anchor: str,
    *,
    offset_columns: int = 0,
    length: int | None = None,
    mode: SearchMode = SearchMode.EXACT,
    region: SearchRegion | None = None,
) -> tuple[str, int, int]:
    """Extract relative to the first occurrence of ``anchor``.

    Returns the text and the one-based position it was taken from, so a caller
    can see where the anchor actually landed rather than trusting it.
    """
    hits = search(buffer, geometry, anchor, mode=mode, region=region)
    if not hits:
        raise ValidationError(
            ErrorCode.TEXT_NOT_FOUND, f"anchor text {anchor!r} is not on this screen"
        )
    hit = hits[0]
    column = hit.column + len(hit.text) + offset_columns
    if column < 1 or column > geometry.columns:
        raise ValidationError(
            ErrorCode.INVALID_COORDINATES,
            f"anchor-relative column {column} is outside the screen; the anchor was found "
            f"at row {hit.row} column {hit.column}",
        )
    if length is None:
        return (
            extract_to_end_of_line(buffer, geometry, hit.row, column),
            hit.row,
            column,
        )
    return (
        extract_region(buffer, geometry, hit.row, column, length),
        hit.row,
        column,
    )
