from app.domain.values import HandoffStatus


class DomainError(Exception):
    pass


class InvalidTransition(DomainError):
    def __init__(self, action: str, status: HandoffStatus) -> None:
        super().__init__(f"cannot {action} a handoff in status '{status}'")
        self.action = action
        self.status = status


class NotDue(DomainError):
    pass


class LeaseLost(DomainError):
    pass


class PayloadConflict(DomainError):
    pass


class VersionConflict(DomainError):
    pass


class ConfirmationRequired(DomainError):
    pass
