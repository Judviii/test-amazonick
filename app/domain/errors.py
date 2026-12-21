from app.domain.values import HandoffStatus


class DomainError(Exception):
    """Base class for business rule violations."""


class InvalidTransition(DomainError):
    def __init__(self, action: str, status: HandoffStatus) -> None:
        super().__init__(f"cannot {action} a handoff in status '{status}'")
        self.action = action
        self.status = status


class NotDue(DomainError):
    """The handoff is pending, but its next attempt is scheduled for later."""


class LeaseLost(DomainError):
    """The worker no longer owns the handoff: a newer attempt or a recovery took over."""


class PayloadConflict(DomainError):
    """The same event id was submitted again with a different payload."""


class VersionConflict(DomainError):
    """The operator acted on a stale view of the handoff."""


class ConfirmationRequired(DomainError):
    """The action may create a duplicate in the CRM; the operator must confirm they checked."""
