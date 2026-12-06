"""The fixture's own protocol constants agree with the library's.

The 6-bit address translation table in the fixture is written out
independently rather than imported from the library under test, so that a
fixture bug cannot be hidden by the same bug in the thing it is testing. This
is the check that it was written out correctly.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.protocol


def test_bit6_table_matches_the_library(fixtures) -> None:
    from tnz.tnz import bit6

    assert len(fixtures.BIT6) == 64
    for value in range(64):
        assert fixtures.BIT6[value] == bit6(value), f"6-bit code {value} disagrees"


def test_address_encoding_round_trips_across_a_whole_screen(fixtures) -> None:
    for address in range(24 * 80):
        encoded = fixtures.encode_address(address)
        assert len(encoded) == 2
        assert fixtures._decode_address(encoded) == address


def test_field_attribute_constants_mean_what_the_library_says(fixtures) -> None:
    """The attribute bits are read back through the library's own predicates."""
    from tnz.tnz import Tnz

    assert Tnz.is_protected_attr(fixtures.ATTR_PROTECTED)
    assert not Tnz.is_protected_attr(fixtures.ATTR_INPUT)
    assert Tnz.is_numeric_attr(fixtures.ATTR_INPUT_NUMERIC)
    assert Tnz.is_intensified_attr(fixtures.ATTR_PROTECTED_INTENSE)
    assert not Tnz.is_displayable_attr(fixtures.ATTR_INPUT_HIDDEN)
    assert Tnz.is_displayable_attr(fixtures.ATTR_INPUT)


def test_ebcdic_translation_is_a_real_code_page(fixtures) -> None:
    """The fixture writes EBCDIC, so the adapter really decodes EBCDIC."""
    assert fixtures.ebcdic("A") == b"\xc1"
    assert fixtures.ebcdic("0") == b"\xf0"
    assert fixtures.ebcdic(" ") == b"\x40"
    assert fixtures.ebcdic("READY") == b"\xd9\xc5\xc1\xc4\xe8"


def test_the_fixture_refuses_a_scenario_it_does_not_have(fixtures) -> None:
    """A fixture that ignored its scenario would be worse than no fixture.

    Every behaviour in the server is selected with ``is`` against the
    enumeration, so a string that looks right but is not the enum member would
    produce a server that negotiated normally. That is how a resilience test
    passes while exercising nothing.
    """
    import pytest

    with pytest.raises(ValueError):
        fixtures.Tn3270Server(scenario="not-a-scenario")

    # The value form of a real scenario is accepted and coerced.
    server = fixtures.Tn3270Server(scenario="disconnect-after-enter")
    assert server.scenario is fixtures.Scenario.DISCONNECT_AFTER_ENTER
