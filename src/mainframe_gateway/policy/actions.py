"""Action authorization.

Every action is authorized on every request. The session id is not consulted
as a credential: the principal comes from the verified token, the target
policy comes from the session's ownership record, and both are checked again
even though they were checked at creation. That is what makes a policy change
take effect for a session that already exists.

The checks are layered, because "may this principal press a key" is not one
question:

1. Scope -- does the token even carry the right to act?
2. Operation -- does the target's policy list this action?
3. Parameter -- are the coordinates inside the screen, the key in the
   allowlist, the field one policy names as editable?
4. Screen -- for a sensitive action, does the caller hold the current screen
   version, and does the screen identity match what the approval was for?

A key that submits a business transaction is authorized at step 2 and 4, not
at step 1, which is why ``pressKey`` carries its key into the decision.
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass

from mainframe_gateway.auth.identity import Principal
from mainframe_gateway.models.actions import (
    HOST_MUTATING_ACTIONS,
    READ_ONLY_ACTIONS,
    ActionRequest,
    ActionType,
    FillFieldParams,
    PressKeyParams,
)
from mainframe_gateway.models.errors import (
    AuthorizationError,
    ConflictError,
    ErrorCode,
    ValidationError,
)
from mainframe_gateway.models.keys import is_submitting
from mainframe_gateway.models.sessions import SessionState
from mainframe_gateway.policy.targets import TargetPolicy

SCOPE_SESSION = "mainframe:session"
SCOPE_ACTION = "mainframe:action"
SCOPE_SCREEN_READ = "screen:read"
SCOPE_SCREEN_WRITE = "screen:write"
SCOPE_SUBMIT = "mainframe:submit"
SCOPE_ADMIN = "mainframe:admin"
SCOPE_RAW_TARGET = "mainframe:raw-target"

#: The scope each action needs beyond ``mainframe:action``. Reading a screen
#: and committing a transaction are not the same privilege.
ACTION_SCOPES: dict[ActionType, str] = {
    ActionType.READ_SCREEN: SCOPE_SCREEN_READ,
    ActionType.GET_PROPERTIES: SCOPE_SCREEN_READ,
    ActionType.GET_FIELDS: SCOPE_SCREEN_READ,
    ActionType.SEARCH: SCOPE_SCREEN_READ,
    ActionType.EXTRACT: SCOPE_SCREEN_READ,
    ActionType.WAIT_FOR_UNLOCK: SCOPE_SCREEN_READ,
    ActionType.WAIT_FOR_TEXT: SCOPE_SCREEN_READ,
    ActionType.WAIT_FOR_SCREEN_CHANGE: SCOPE_SCREEN_READ,
    ActionType.WAIT_FOR_CONDITION: SCOPE_SCREEN_READ,
    ActionType.SEND_TEXT: SCOPE_SCREEN_WRITE,
    ActionType.SET_CURSOR: SCOPE_SCREEN_WRITE,
    ActionType.FILL_FIELD: SCOPE_SCREEN_WRITE,
    ActionType.CLEAR_FIELD: SCOPE_SCREEN_WRITE,
    ActionType.PRESS_KEY: SCOPE_SUBMIT,
    ActionType.DISCONNECT: SCOPE_ADMIN,
    ActionType.RESET_TERMINAL: SCOPE_ADMIN,
}


@dataclass(frozen=True, slots=True)
class ApprovalGrant:
    """A human approval, bound to exactly one action.

    Bound to the parameters, the session, the policy version, the screen
    version and an expiry. A grant for "press PF11 on screen version 7 of
    session S under policy v3" authorizes nothing else -- which is the point:
    a stale approval must not authorize a different transaction that happens
    to use the same key.
    """

    approval_id: str
    session_id: str
    action: ActionType
    params_fingerprint: str
    policy_version: str
    screen_version: int
    approver: str
    expires_at: _dt.datetime

    def covers(
        self,
        *,
        session_id: str,
        action: ActionType,
        params_fingerprint: str,
        policy_version: str,
        screen_version: int,
        now: _dt.datetime,
    ) -> bool:
        return (
            self.session_id == session_id
            and self.action is action
            and self.params_fingerprint == params_fingerprint
            and self.policy_version == policy_version
            and self.screen_version == screen_version
            and now < self.expires_at
        )


@dataclass(frozen=True, slots=True)
class ActionDecision:
    """The result of authorizing one action."""

    action: ActionType
    read_only: bool
    may_transmit: bool
    requires_screen_version: bool


class ActionAuthorizer:
    """Authorizes one action against a principal, a target and a session."""

    def __init__(self, *, policy_version: str) -> None:
        self._policy_version = policy_version

    def authorize(
        self,
        *,
        request: ActionRequest,
        principal: Principal,
        target: TargetPolicy,
        session_id: str,
        session_state: SessionState,
        current_screen_version: int,
        approval: ApprovalGrant | None = None,
        params_fingerprint: str = "",
    ) -> ActionDecision:
        action = request.action

        # 1. scope
        principal.require_scope(SCOPE_ACTION)
        needed = ACTION_SCOPES.get(action)
        if needed is None:  # pragma: no cover - the table is exhaustive
            raise ValidationError(ErrorCode.UNSUPPORTED_ACTION, f"unknown action {action}")
        principal.require_scope(needed)

        # 2. operation, against this destination's policy
        if not target.permits_action(action.value):
            raise AuthorizationError(
                ErrorCode.ACTION_NOT_AUTHORIZED,
                f"action {action.value} is not permitted on target {target.target_id}",
            )

        read_only = action in READ_ONLY_ACTIONS
        may_transmit = action in HOST_MUTATING_ACTIONS

        # 3. parameters
        self._authorize_parameters(request, target)

        # 4. lifecycle and screen
        if session_state is SessionState.RECONCILIATION_REQUIRED and not read_only:
            raise ConflictError(
                ErrorCode.RECONCILIATION_REQUIRED,
                "this session has an unresolved ambiguous submission; read the screen "
                "to "
                "establish what the host did before sending anything further",
            )

        requires_version = self._requires_screen_version(request, target)
        if requires_version:
            if request.expected_screen_version is None:
                raise ConflictError(
                    ErrorCode.SCREEN_VERSION_CONFLICT,
                    f"action {action.value} on target {target.target_id} requires "
                    "expectedScreenVersion; read the screen and pass the version you "
                    "saw",
                )
            if request.expected_screen_version != current_screen_version:
                raise ConflictError(
                    ErrorCode.SCREEN_VERSION_CONFLICT,
                    f"screen has moved from version {request.expected_screen_version} to "
                    f"{current_screen_version}; re-read before acting",
                )

        if self._requires_approval(request, target) and (
            approval is None
            or not approval.covers(
                session_id=session_id,
                action=action,
                params_fingerprint=params_fingerprint,
                policy_version=self._policy_version,
                screen_version=current_screen_version,
                now=_dt.datetime.now(_dt.UTC),
            )
        ):
            raise AuthorizationError(
                ErrorCode.APPROVAL_REQUIRED,
                f"action {action.value} on target {target.target_id} requires an approval "
                "bound to these exact parameters and this screen version",
            )

        return ActionDecision(
            action=action,
            read_only=read_only,
            may_transmit=may_transmit,
            requires_screen_version=requires_version,
        )

    @staticmethod
    def _authorize_parameters(request: ActionRequest, target: TargetPolicy) -> None:
        """Parameter-level checks that policy, not schema, decides."""
        params = request.params

        if isinstance(params, PressKeyParams):
            # A key is authorized by name, so a policy can permit Enter and
            # refuse PF11 on the same destination.
            key_action = f"{ActionType.PRESS_KEY.value}:{params.key.value}"
            if not target.permits_action(key_action) and not target.permits_action(
                ActionType.PRESS_KEY.value
            ):
                raise AuthorizationError(
                    ErrorCode.ACTION_NOT_AUTHORIZED,
                    f"key {params.key.value} is not permitted on target {target.target_id}",
                )

        if isinstance(params, FillFieldParams) and target.editable_fields:
            # When a policy names editable fields, that list is exhaustive.
            # A generic gateway cannot tell from the 3270 attribute byte
            # whether writing to an unprotected field is safe: "editable" is a
            # terminal fact and "permitted" is a business one.
            permitted = any(
                int(entry.get("row", -1)) == params.row
                and int(entry.get("column", -1)) == params.column
                for entry in target.editable_fields
            )
            if not permitted:
                raise AuthorizationError(
                    ErrorCode.ACTION_NOT_AUTHORIZED,
                    f"field at row {params.row} column {params.column} is not in the "
                    f"editable-field policy for target {target.target_id}",
                )

    @staticmethod
    def _requires_screen_version(request: ActionRequest, target: TargetPolicy) -> bool:
        action = request.action
        if action.value in target.require_expected_screen_version_for:
            return True
        if isinstance(request.params, PressKeyParams):
            if f"{action.value}:{request.params.key.value}" in (
                target.require_expected_screen_version_for
            ):
                return True
            # A submitting key commits whatever is on the screen. Requiring the
            # caller to name the screen it measured is the only way to know it
            # is committing the screen it believes it is.
            return is_submitting(request.params.key)
        return False

    @staticmethod
    def _requires_approval(request: ActionRequest, target: TargetPolicy) -> bool:
        action = request.action
        if action.value in target.require_approval_for:
            return True
        if isinstance(request.params, PressKeyParams):
            return f"{action.value}:{request.params.key.value}" in target.require_approval_for
        return False
