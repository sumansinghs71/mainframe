"""One-based public coordinates, and the boundaries around them."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from mainframe_gateway.models.errors import ErrorCode, ValidationError
from mainframe_gateway.models.screens import Geometry

GEOMETRIES = [(24, 80), (32, 80), (43, 80), (27, 132)]


@pytest.mark.parametrize(("rows", "columns"), GEOMETRIES)
def test_first_cell_is_one_one(rows: int, columns: int) -> None:
    geometry = Geometry(rows=rows, columns=columns)
    assert geometry.address(1, 1) == 0
    assert geometry.position(0) == (1, 1)


@pytest.mark.parametrize(("rows", "columns"), GEOMETRIES)
def test_last_cell_round_trips(rows: int, columns: int) -> None:
    geometry = Geometry(rows=rows, columns=columns)
    last = geometry.buffer_size - 1
    assert geometry.address(rows, columns) == last
    assert geometry.position(last) == (rows, columns)


@given(
    rows=st.integers(min_value=1, max_value=62),
    columns=st.integers(min_value=1, max_value=160),
)
def test_address_and_position_are_inverses(rows: int, columns: int) -> None:
    geometry = Geometry(rows=rows, columns=columns)
    for address in range(0, geometry.buffer_size, max(1, geometry.buffer_size // 50)):
        row, column = geometry.position(address)
        assert geometry.address(row, column) == address


def test_zero_is_not_a_valid_coordinate() -> None:
    """Zero-based input is a typed error, not row 1.

    This is the bug that silently shifts every extraction by one row, so it
    has to fail loudly rather than being accommodated.
    """
    geometry = Geometry(rows=24, columns=80)
    for row, column in ((0, 1), (1, 0), (0, 0)):
        with pytest.raises(ValidationError) as caught:
            geometry.validate_position(row, column)
        assert caught.value.code is ErrorCode.INVALID_COORDINATES


def test_one_past_the_end_is_refused() -> None:
    geometry = Geometry(rows=24, columns=80)
    with pytest.raises(ValidationError):
        geometry.validate_position(25, 1)
    with pytest.raises(ValidationError):
        geometry.validate_position(1, 81)


def test_a_region_does_not_wrap_to_the_next_row() -> None:
    """A region that would run past the right edge is refused.

    The buffer is a flat address space in which the end of row 5 is adjacent
    to the start of row 6, so a wrapping read would succeed and return text
    from somewhere the caller did not ask about.
    """
    geometry = Geometry(rows=24, columns=80)
    geometry.validate_region(5, 71, 10)  # exactly reaches column 80
    with pytest.raises(ValidationError) as caught:
        geometry.validate_region(5, 71, 11)
    assert "do not wrap" in caught.value.message


def test_zero_length_region_is_refused() -> None:
    geometry = Geometry(rows=24, columns=80)
    with pytest.raises(ValidationError):
        geometry.validate_region(1, 1, 0)


def test_address_outside_the_buffer_is_refused() -> None:
    geometry = Geometry(rows=24, columns=80)
    with pytest.raises(ValidationError):
        geometry.position(1920)
