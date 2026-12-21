from datetime import timedelta


class CrmUnavailable(Exception):
    def __init__(self, retry_after: timedelta | None = None) -> None:
        super().__init__("503 Service Unavailable")
        self.retry_after = retry_after


class CrmRejected(Exception):
    pass
