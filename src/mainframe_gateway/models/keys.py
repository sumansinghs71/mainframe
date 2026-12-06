"""The allowlisted terminal key enumeration.

Keys are an enumeration, never a string parsed out of caller text. This file
is the whole list: an action naming anything not here is rejected before it
reaches a worker.

What a key *means* is the host application's business, not the gateway's.
PF3 is conventionally "back" in ISPF and is nothing of the kind elsewhere, so
nothing in this codebase attaches a meaning to a key. Authorization decides
whether a principal may *press* it on a given screen.
"""

from __future__ import annotations

from enum import StrEnum


class TerminalKey(StrEnum):
    """AID and local-function keys the gateway will transmit."""

    ENTER = "Enter"
    CLEAR = "Clear"
    TAB = "Tab"
    BACKTAB = "BackTab"
    HOME = "Home"
    NEWLINE = "NewLine"
    ERASE_EOF = "EraseEOF"
    ERASE_INPUT = "EraseInput"
    CURSOR_UP = "CursorUp"
    CURSOR_DOWN = "CursorDown"
    CURSOR_LEFT = "CursorLeft"
    CURSOR_RIGHT = "CursorRight"
    ATTN = "Attn"
    PA1 = "PA1"
    PA2 = "PA2"
    PA3 = "PA3"
    PF1 = "PF1"
    PF2 = "PF2"
    PF3 = "PF3"
    PF4 = "PF4"
    PF5 = "PF5"
    PF6 = "PF6"
    PF7 = "PF7"
    PF8 = "PF8"
    PF9 = "PF9"
    PF10 = "PF10"
    PF11 = "PF11"
    PF12 = "PF12"
    PF13 = "PF13"
    PF14 = "PF14"
    PF15 = "PF15"
    PF16 = "PF16"
    PF17 = "PF17"
    PF18 = "PF18"
    PF19 = "PF19"
    PF20 = "PF20"
    PF21 = "PF21"
    PF22 = "PF22"
    PF23 = "PF23"
    PF24 = "PF24"


#: Keys that transmit an AID inbound: pressing one hands control to the host,
#: locks the keyboard, and may commit whatever is on the screen. These are the
#: keys for which an unobserved outcome is genuinely ambiguous.
SUBMITTING_KEYS: frozenset[TerminalKey] = frozenset(
    {
        TerminalKey.ENTER,
        TerminalKey.CLEAR,
        TerminalKey.ATTN,
        TerminalKey.PA1,
        TerminalKey.PA2,
        TerminalKey.PA3,
        *(TerminalKey(f"PF{n}") for n in range(1, 25)),
    }
)

#: Keys handled entirely in the local terminal buffer. They transmit nothing,
#: so they can never be ambiguous and never commit a transaction.
LOCAL_KEYS: frozenset[TerminalKey] = frozenset(
    {
        TerminalKey.TAB,
        TerminalKey.BACKTAB,
        TerminalKey.HOME,
        TerminalKey.NEWLINE,
        TerminalKey.ERASE_EOF,
        TerminalKey.ERASE_INPUT,
        TerminalKey.CURSOR_UP,
        TerminalKey.CURSOR_DOWN,
        TerminalKey.CURSOR_LEFT,
        TerminalKey.CURSOR_RIGHT,
    }
)


def is_submitting(key: TerminalKey) -> bool:
    """Whether pressing ``key`` transmits to the host."""
    return key in SUBMITTING_KEYS


assert SUBMITTING_KEYS | LOCAL_KEYS == set(TerminalKey), (  # noqa: S101
    "every key must be classified as submitting or local"
)
