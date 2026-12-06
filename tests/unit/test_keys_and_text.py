"""Text and keys are different typed inputs.

The property under test is structural: there is no value of ``sendText.text``
that can become a keypress, because the two actions carry different types and
the key type is a closed enumeration.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError as PydanticValidationError

from mainframe_gateway.models.actions import (
    HOST_MUTATING_ACTIONS,
    LOCAL_MUTATING_ACTIONS,
    READ_ONLY_ACTIONS,
    ActionRequest,
    ActionType,
    PressKeyParams,
    SendTextParams,
)
from mainframe_gateway.models.keys import (
    LOCAL_KEYS,
    SUBMITTING_KEYS,
    TerminalKey,
    is_submitting,
)

MNEMONIC_LOOKALIKES = [
    "[Enter]",
    "[enter]",
    "[PF3]",
    "[pf03]",
    "[clear]",
    "[[Enter]]",
    "VALUE[Enter]",
    "\x1bOM",
    "[Enter][Enter]",
    "[PA1]",
    "[eraseeof]",
]


@pytest.mark.parametrize("text", MNEMONIC_LOOKALIKES)
def test_mnemonic_lookalikes_stay_text(text: str) -> None:
    """A key name inside text is accepted as text and is still text.

    The underlying library's higher-level API parses these: ``Ati.send()``
    turns ``[enter]`` into a transmitted Enter. The adapter does not use it,
    and this asserts the model layer keeps the two apart too.
    """
    request = ActionRequest.model_validate({"params": {"action": "sendText", "text": text}})
    assert isinstance(request.params, SendTextParams)
    assert request.params.text == text
    assert request.action is ActionType.SEND_TEXT
    assert request.action not in HOST_MUTATING_ACTIONS


@pytest.mark.parametrize(
    "value", ["Enter ", "enter", "PF03", "pf3", "F3", "Back", "PF25", "PA4", ""]
)
def test_unknown_key_names_are_refused(value: str) -> None:
    """Keys come from a closed enumeration, matched exactly.

    Not case-insensitively and not by prefix: ``PF3`` and ``pf3`` differing is
    a smaller problem than a loose match turning ``PF25`` into ``PF2``.
    """
    with pytest.raises(PydanticValidationError):
        ActionRequest.model_validate({"params": {"action": "pressKey", "key": value}})


def test_every_defined_key_is_accepted() -> None:
    for key in TerminalKey:
        request = ActionRequest.model_validate({"params": {"action": "pressKey", "key": key.value}})
        assert isinstance(request.params, PressKeyParams)
        assert request.params.key is key


def test_every_key_is_classified_exactly_once() -> None:
    assert set(TerminalKey) == SUBMITTING_KEYS | LOCAL_KEYS
    assert not (SUBMITTING_KEYS & LOCAL_KEYS)


def test_pf_and_pa_keys_submit_and_cursor_keys_do_not() -> None:
    for number in range(1, 25):
        assert is_submitting(TerminalKey(f"PF{number}"))
    for key in (
        TerminalKey.PA1,
        TerminalKey.PA2,
        TerminalKey.PA3,
        TerminalKey.ENTER,
        TerminalKey.CLEAR,
    ):
        assert is_submitting(key)
    for key in (
        TerminalKey.TAB,
        TerminalKey.HOME,
        TerminalKey.CURSOR_UP,
        TerminalKey.ERASE_EOF,
    ):
        assert not is_submitting(key)


def test_the_keys_module_exposes_no_meaning_for_a_key() -> None:
    """Nothing maps a key to what it does in an application.

    PF3 is conventionally "back" in ISPF and nothing of the kind elsewhere, so
    the gateway attaches no meaning to any key: the module exports the
    enumeration, the two transport classifications and the predicate over
    them, and nothing else. A new public name here -- a dict of key
    descriptions, a "navigation" set -- would mean the gateway had started
    interpreting keys on the host application's behalf, which is not its
    decision to make.
    """
    import mainframe_gateway.models.keys as keys_module

    public = {
        name
        for name in vars(keys_module)
        if not name.startswith("_") and name not in {"annotations", "StrEnum"}
    }
    assert public == {"TerminalKey", "SUBMITTING_KEYS", "LOCAL_KEYS", "is_submitting"}

    # And the enum values are the key names themselves: no descriptions.
    for key in TerminalKey:
        assert key.value == key.value.strip()
        assert " " not in key.value


def test_action_classification_partitions_every_action() -> None:
    classified = READ_ONLY_ACTIONS | LOCAL_MUTATING_ACTIONS | HOST_MUTATING_ACTIONS
    assert classified == set(ActionType)
    assert not (READ_ONLY_ACTIONS & HOST_MUTATING_ACTIONS)
    assert not (LOCAL_MUTATING_ACTIONS & HOST_MUTATING_ACTIONS)


def test_send_text_is_never_host_mutating() -> None:
    """Typing changes the local buffer. Only a key hands control to the host."""
    assert ActionType.SEND_TEXT in LOCAL_MUTATING_ACTIONS
    assert ActionType.SEND_TEXT not in HOST_MUTATING_ACTIONS
    assert ActionType.PRESS_KEY in HOST_MUTATING_ACTIONS


def test_unknown_fields_are_rejected_not_ignored() -> None:
    """A misspelled field is an error.

    ``expectedScreenVersion`` silently dropped because it was misspelled would
    turn an optimistic-concurrency check into no check at all.
    """
    with pytest.raises(PydanticValidationError):
        ActionRequest.model_validate(
            {
                "params": {"action": "pressKey", "key": "Enter"},
                "expectedScreenVersionn": 4,
            }
        )
