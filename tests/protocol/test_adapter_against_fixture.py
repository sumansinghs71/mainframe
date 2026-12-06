"""The TNZ adapter against a real TN3270E server, over real sockets.

What this suite is evidence of, and what it is not: it exercises real telnet
negotiation, a real 3270 datastream, real EBCDIC translation and a real socket.
It is **not** integration evidence. No host operating system is involved, and
nothing here says anything about how MVS or z/OS behave. `make
test-integration` will not accept it in place of the Hercules lab.

What it is good for is the failures a cooperative host will not produce on
request: a device-type rejection, a connection reset immediately after an
Enter, a keyboard that never unlocks, a half-written record.
"""

from __future__ import annotations

import pytest

from mainframe_gateway.models.keys import TerminalKey
from mainframe_gateway.models.screens import ConnectionState, KeyboardState
from mainframe_gateway.terminal.adapters.base import (
    ConnectionFailed,
    ConnectionLost,
    ConnectionSpec,
    DeviceTypeRejected,
    KeyboardLocked,
    TlsRequirement,
    WaitOutcome,
)
from mainframe_gateway.terminal.adapters.tnz_adapter import TnzTerminalAdapter
from mainframe_gateway.terminal.screens.search import extract_region, search
from mainframe_gateway.terminal.screens.snapshot import build_snapshot, fingerprint

pytestmark = pytest.mark.protocol


def spec_for(port: int, device_type: str = "IBM-3278-2-E") -> ConnectionSpec:
    return ConnectionSpec(
        host="localhost",
        address="127.0.0.1",
        port=port,
        tls=TlsRequirement.PLAINTEXT,
        device_type=device_type,
        code_page="cp037",
        geometry=TnzTerminalAdapter.geometry_for(device_type),
        use_tn3270e=device_type.endswith("-E"),
    )


@pytest.fixture
def adapter() -> TnzTerminalAdapter:
    instance = TnzTerminalAdapter(poll_interval_ms=20)
    yield instance
    instance.disconnect()


def test_connect_negotiate_and_read(adapter: TnzTerminalAdapter, protocol_server) -> None:
    status = adapter.connect(spec_for(protocol_server.port), timeout_ms=10_000)
    assert status.state is ConnectionState.CONNECTED
    assert status.secure is False

    properties = adapter.get_terminal_properties()
    assert properties.requested_device_type == "IBM-3278-2-E"
    assert properties.tn3270e is True
    assert (properties.geometry.rows, properties.geometry.columns) == (24, 80)
    assert properties.code_page == "cp037"

    # The server records what it was asked for, so this is the wire, not a
    # value the adapter reported about itself.
    assert protocol_server.server.negotiated_device_types == ["IBM-3278-2-E"]

    assert adapter.wait_for_unlock(timeout_ms=5_000).satisfied
    screen = adapter.read_screen(include_fields=True)
    assert len(screen.buffer) == 24 * 80
    assert screen.keyboard is KeyboardState.UNLOCKED
    assert screen.geometry.position(screen.cursor_address) == (5, 20)
    assert "FIXTURE TERMINAL SERVICE" in screen.rows()[0]


def test_plain_tn3270_negotiation(adapter: TnzTerminalAdapter, fixture_factory, fixtures) -> None:
    """Without TN3270E, over TERMINAL-TYPE and EOR/BINARY negotiation."""
    server = fixture_factory(fixtures.Scenario.PLAIN_TN3270)
    adapter.connect(spec_for(server.port, "IBM-3278-2"), timeout_ms=10_000)
    assert adapter.wait_for_unlock(timeout_ms=5_000).satisfied
    properties = adapter.get_terminal_properties()
    assert properties.tn3270e is False
    assert server.server.negotiated_device_types == ["IBM-3278-2"]
    assert "FIXTURE TERMINAL SERVICE" in adapter.read_screen().rows()[0]


def test_fields_are_parsed_with_their_real_extents(
    adapter: TnzTerminalAdapter, protocol_server
) -> None:
    adapter.connect(spec_for(protocol_server.port), timeout_ms=10_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    fields = adapter.read_fields()
    assert len(fields) >= 10

    by_position = {(f.row, f.column): f for f in fields}
    value_field = by_position[(5, 20)]
    assert not value_field.protected
    assert not value_field.hidden

    secret_field = by_position[(7, 20)]
    assert secret_field.hidden, "a non-display field must be reported as hidden"

    count_field = by_position[(9, 20)]
    assert count_field.numeric

    label = by_position[(5, 2)]
    assert label.protected

    editable = adapter.read_fields(editable_only=True)
    assert all(not f.protected for f in editable)
    assert len(editable) == 3


def test_hidden_field_contents_never_leave_the_worker(
    adapter: TnzTerminalAdapter, protocol_server
) -> None:
    """Type into the password field and read the snapshot back."""
    adapter.connect(spec_for(protocol_server.port), timeout_ms=10_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    adapter.set_cursor(7, 20)
    adapter.send_text("TOPSECRET")

    raw = adapter.read_screen(include_fields=True)
    assert "TOPSECRET" in raw.buffer, "the raw buffer does hold it"

    snapshot = build_snapshot(raw, screen_version=1, include_fields=True)
    joined = "\n".join(snapshot.rows)
    assert "TOPSECRET" not in joined
    assert snapshot.redacted_regions >= 1
    assert "*" in joined


def test_text_is_typed_and_enter_transmits(adapter: TnzTerminalAdapter, protocol_server) -> None:
    adapter.connect(spec_for(protocol_server.port), timeout_ms=10_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    adapter.set_cursor(5, 20)
    adapter.send_text("ROUNDTRIP")

    # Typing transmits nothing: the server has seen no inbound record.
    assert protocol_server.server.inbound == []

    assert adapter.press_key(TerminalKey.ENTER) is True
    assert adapter.wait_for_unlock(timeout_ms=5_000).satisfied

    inbound = protocol_server.server.inbound
    assert len(inbound) == 1
    assert inbound[0].key_name == "Enter"
    assert inbound[0].text() == "ROUNDTRIP"

    rows = adapter.read_screen().rows()
    assert any("ECHO ROUNDTRIP" in row for row in rows)


def test_keyboard_locks_on_transmit_and_unlocks_on_the_host_reply(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    server = fixture_factory(fixtures.Scenario.DELAYED_RESPONSE, delay_seconds=0.6)
    adapter.connect(spec_for(server.port), timeout_ms=10_000)
    adapter.wait_for_unlock(timeout_ms=5_000)

    adapter.press_key(TerminalKey.ENTER)
    assert adapter.read_screen().keyboard is KeyboardState.LOCKED

    result = adapter.wait_for_unlock(timeout_ms=5_000)
    assert result.satisfied
    assert result.elapsed_ms >= 500, "the wait really waited for the host"
    assert adapter.read_screen().keyboard is KeyboardState.UNLOCKED


def test_typing_into_a_locked_keyboard_is_refused(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    """The library would edit the local buffer and transmit nothing.

    ``Tnz.key_data()`` does not check the inhibit flags, so a gateway that
    relied on the library would silently drop a caller's input. The adapter
    checks, and raises.
    """
    server = fixture_factory(fixtures.Scenario.NO_SCREEN_UPDATE)
    adapter.connect(spec_for(server.port), timeout_ms=10_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    adapter.press_key(TerminalKey.ENTER)

    with pytest.raises(KeyboardLocked):
        adapter.send_text("THIS SHOULD NOT BE TYPED")
    with pytest.raises(KeyboardLocked):
        adapter.press_key(TerminalKey.PF3)


def test_pf_navigation(adapter: TnzTerminalAdapter, protocol_server) -> None:
    adapter.connect(spec_for(protocol_server.port), timeout_ms=10_000)
    adapter.wait_for_unlock(timeout_ms=5_000)

    adapter.press_key(TerminalKey.PF8)
    adapter.wait_for_unlock(timeout_ms=5_000)
    assert any("SCREEN THREE" in row for row in adapter.read_screen().rows())

    adapter.press_key(TerminalKey.PF3)
    adapter.wait_for_unlock(timeout_ms=5_000)
    assert any("SCREEN ONE" in row for row in adapter.read_screen().rows())

    assert [r.key_name for r in protocol_server.server.inbound] == ["PF8", "PF3"]


def test_local_keys_transmit_nothing(adapter: TnzTerminalAdapter, protocol_server) -> None:
    adapter.connect(spec_for(protocol_server.port), timeout_ms=10_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    for key in (
        TerminalKey.TAB,
        TerminalKey.HOME,
        TerminalKey.CURSOR_DOWN,
        TerminalKey.BACKTAB,
    ):
        assert adapter.press_key(key) is False
    assert protocol_server.server.inbound == []
    assert adapter.read_screen().keyboard is KeyboardState.UNLOCKED


def test_search_and_extract_against_the_untrimmed_buffer(
    adapter: TnzTerminalAdapter, protocol_server
) -> None:
    adapter.connect(spec_for(protocol_server.port), timeout_ms=10_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    screen = adapter.read_screen()

    hits = search(screen.buffer, screen.geometry, "SCREEN ONE")
    assert len(hits) == 1
    assert (hits[0].row, hits[0].column) == (1, 60)

    assert extract_region(screen.buffer, screen.geometry, 1, 60, 10) == "SCREEN ONE"
    assert screen.at(1, 2, 7) == "FIXTURE"

    # The empty input field is spaces in the untrimmed buffer, not missing.
    assert screen.at(5, 20, 16) == " " * 16


def test_screen_fingerprint_changes_only_when_the_screen_does(
    adapter: TnzTerminalAdapter, protocol_server
) -> None:
    adapter.connect(spec_for(protocol_server.port), timeout_ms=10_000)
    adapter.wait_for_unlock(timeout_ms=5_000)

    first = fingerprint(adapter.read_screen())
    assert fingerprint(adapter.read_screen()) == first, "reading twice changes nothing"

    adapter.press_key(TerminalKey.ENTER)
    adapter.wait_for_unlock(timeout_ms=5_000)
    assert fingerprint(adapter.read_screen()) != first


def test_device_type_rejection_is_typed(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    server = fixture_factory(fixtures.Scenario.DEVICE_REJECT)
    with pytest.raises(DeviceTypeRejected) as caught:
        adapter.connect(spec_for(server.port), timeout_ms=5_000)
    assert "IBM-3278-2-E" in str(caught.value)


def test_connection_refused_is_a_bounded_failure(
    adapter: TnzTerminalAdapter, closed_port: int
) -> None:
    """Nothing is listening. ``Tnz.connect()`` returns before it knows that.

    So the failure has to come from watching an observable to a deadline,
    which is what makes the bound real rather than hoping the library raises.
    """
    with pytest.raises(ConnectionFailed):
        adapter.connect(spec_for(closed_port), timeout_ms=2_000)


def test_reset_on_connect_fails_rather_than_reading_a_blank_screen(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    server = fixture_factory(fixtures.Scenario.RESET_ON_CONNECT)
    with pytest.raises(ConnectionFailed):
        adapter.connect(spec_for(server.port), timeout_ms=3_000)


def test_partial_data_never_becomes_a_screen(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    """Half a record arrives and no more.

    The keyboard must stay locked and the wait must time out. A gateway that
    read the fragment as a screen would report a half-written panel as ready.
    """
    server = fixture_factory(fixtures.Scenario.PARTIAL_DATA, delay_seconds=0.5)
    adapter.connect(spec_for(server.port), timeout_ms=5_000)
    result = adapter.wait_for_unlock(timeout_ms=1_200)
    assert result.outcome is WaitOutcome.TIMED_OUT
    assert adapter.read_screen().keyboard is KeyboardState.LOCKED


def test_a_keyboard_that_never_unlocks_times_out(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    server = fixture_factory(fixtures.Scenario.NEVER_UNLOCK_AT_START)
    adapter.connect(spec_for(server.port), timeout_ms=5_000)
    result = adapter.wait_for_unlock(timeout_ms=800)
    assert result.outcome is WaitOutcome.TIMED_OUT
    assert "still locked" in (result.detail or "")
    # The screen did arrive; it is the keyboard that did not unlock.
    assert any("FIXTURE" in row for row in adapter.read_screen().rows())


def test_late_unlock_is_waited_for(adapter: TnzTerminalAdapter, fixture_factory, fixtures) -> None:
    server = fixture_factory(fixtures.Scenario.LATE_UNLOCK, delay_seconds=0.7)
    adapter.connect(spec_for(server.port), timeout_ms=5_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    adapter.press_key(TerminalKey.ENTER)

    assert adapter.wait_for_unlock(timeout_ms=300).outcome is WaitOutcome.TIMED_OUT
    later = adapter.wait_for_unlock(timeout_ms=4_000)
    assert later.satisfied


def test_an_unlocked_keyboard_is_not_proof_the_application_finished(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    """Three partial writes, the keyboard restored, then another screen.

    This is the measured reason the gateway has text and fingerprint
    predicates and not just "wait for unlock". The host restores the keyboard
    on its third write and then writes a fourth time, so a caller that waited
    only for the keyboard would read ``STEP 3 OF 3`` and conclude the
    transaction was done.

    A quiet-period check would be worse still: it would settle on step 1.
    """
    server = fixture_factory(fixtures.Scenario.SUCCESSIVE_UPDATES)
    adapter.connect(spec_for(server.port), timeout_ms=5_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    adapter.set_cursor(5, 20)
    adapter.send_text("MULTI")
    adapter.press_key(TerminalKey.ENTER)

    assert adapter.wait_for_unlock(timeout_ms=5_000).satisfied
    settled_too_early = adapter.read_screen().rows()
    assert any("STEP 3 OF 3" in row for row in settled_too_early)
    assert not any("ECHO MULTI" in row for row in settled_too_early)

    # Waiting for the text the application actually produces does work.
    deadline = 50
    while deadline:
        rows = adapter.read_screen().rows()
        if any("ECHO MULTI" in row for row in rows):
            break
        adapter.wait_for_data(timeout_ms=100)
        deadline -= 1
    assert any("ECHO MULTI" in row for row in adapter.read_screen().rows())


def test_host_disconnect_after_enter_is_reported_as_lost(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    server = fixture_factory(fixtures.Scenario.DISCONNECT_AFTER_ENTER)
    adapter.connect(spec_for(server.port), timeout_ms=5_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    assert adapter.press_key(TerminalKey.ENTER) is True

    result = adapter.wait_for_unlock(timeout_ms=3_000)
    assert result.outcome is WaitOutcome.CONNECTION_LOST
    assert adapter.get_connection_state().state is ConnectionState.LOST
    with pytest.raises(ConnectionLost):
        adapter.read_screen()


def test_reset_after_enter_is_reported_as_lost(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    server = fixture_factory(fixtures.Scenario.RESET_AFTER_ENTER)
    adapter.connect(spec_for(server.port), timeout_ms=5_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    adapter.press_key(TerminalKey.ENTER)
    result = adapter.wait_for_unlock(timeout_ms=3_000)
    assert result.outcome is WaitOutcome.CONNECTION_LOST


def test_a_screen_size_change_is_reflected_in_the_geometry(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    """Erase/Write Alternate switches the terminal to the alternate size.

    And this is where a device type's geometry turns out to be two numbers,
    not one. ``IBM-3278-3-E`` means "24x80 by default, 32x80 alternate": the
    terminal starts at the 3270 default size and moves to the alternate only
    when the host issues Erase/Write Alternate. So a gateway that cached
    "3278-3 means 32 rows" would compute every coordinate on the first screen
    against a geometry the terminal was not using.

    The adapter therefore reads geometry from the terminal on every screen
    read, and reports both sizes separately in its properties.
    """
    server = fixture_factory(fixtures.Scenario.SIZE_CHANGE)
    adapter.connect(spec_for(server.port, "IBM-3278-3-E"), timeout_ms=5_000)
    adapter.wait_for_unlock(timeout_ms=5_000)
    before = adapter.read_screen().geometry

    adapter.press_key(TerminalKey.ENTER)
    adapter.wait_for_unlock(timeout_ms=5_000)
    after = adapter.read_screen()
    assert (after.geometry.rows, after.geometry.columns) == (32, 80)
    assert len(after.buffer) == after.geometry.buffer_size

    assert before.rows == 24, "a 3278-3 starts at the default size, not its alternate"
    properties = adapter.get_terminal_properties()
    assert (
        properties.alternate_geometry.rows,
        properties.alternate_geometry.columns,
    ) == (32, 80)


def test_an_unknown_device_type_is_refused_before_connecting() -> None:
    from mainframe_gateway.terminal.adapters.base import TerminalAdapterError

    with pytest.raises(TerminalAdapterError) as caught:
        TnzTerminalAdapter.geometry_for("IBM-9999-1")
    assert "not one this adapter supports" in str(caught.value)


def test_slow_connect_within_the_deadline_succeeds(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    server = fixture_factory(fixtures.Scenario.SLOW_CONNECT, delay_seconds=1.0)
    status = adapter.connect(spec_for(server.port), timeout_ms=8_000)
    assert status.state is ConnectionState.CONNECTED
    assert adapter.wait_for_unlock(timeout_ms=5_000).satisfied


def test_malformed_negotiation_does_not_hang_forever(
    adapter: TnzTerminalAdapter, fixture_factory, fixtures
) -> None:
    server = fixture_factory(fixtures.Scenario.MALFORMED_NEGOTIATION, delay_seconds=0.3)
    adapter.connect(spec_for(server.port), timeout_ms=4_000)
    # The socket exists; negotiation never completed, so nothing unlocks.
    result = adapter.wait_for_unlock(timeout_ms=800)
    assert result.outcome in (WaitOutcome.TIMED_OUT, WaitOutcome.CONNECTION_LOST)


def test_disconnect_is_idempotent_and_releases(
    adapter: TnzTerminalAdapter, protocol_server
) -> None:
    adapter.connect(spec_for(protocol_server.port), timeout_ms=5_000)
    adapter.disconnect()
    adapter.disconnect()
    assert adapter.get_connection_state().state is ConnectionState.DISCONNECTED


def test_repeated_sessions_against_one_server(protocol_server, fixtures) -> None:
    """Create, use and close several sessions in turn."""
    for round_number in range(3):
        instance = TnzTerminalAdapter(poll_interval_ms=20)
        try:
            instance.connect(spec_for(protocol_server.port), timeout_ms=8_000)
            instance.wait_for_unlock(timeout_ms=5_000)
            instance.set_cursor(5, 20)
            instance.send_text(f"ROUND{round_number}")
            instance.press_key(TerminalKey.ENTER)
            instance.wait_for_unlock(timeout_ms=5_000)
            rows = instance.read_screen().rows()
            assert any(f"ECHO ROUND{round_number}" in row for row in rows)
        finally:
            instance.disconnect()
    assert protocol_server.server.connection_count == 3
