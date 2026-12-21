import asyncio
from datetime import timedelta
from typing import Any, Protocol

from app.domain.outcomes import (
    Accepted,
    Ambiguous,
    CrmOutcome,
    PermanentFailure,
    RetryableFailure,
)
from app.domain.values import CrmCapabilities, Payload
from app.infrastructure.crm.fake_api import CrmRejected, CrmUnavailable


class CrmApi(Protocol):
    async def create_task(self, payload: dict[str, Any], idempotency_key: str | None) -> str: ...


class CrmAdapter:
    """Turns a CRM call into a business outcome.

    The one rule that matters: an error is "retryable" only when we know the CRM
    did not act on the request. Anything after the request may have reached the
    CRM (a timeout, a dropped connection) is "ambiguous".
    """

    def __init__(self, api: CrmApi, capabilities: CrmCapabilities, timeout: timedelta) -> None:
        self._api = api
        self._capabilities = capabilities
        self._timeout = timeout

    @property
    def capabilities(self) -> CrmCapabilities:
        return self._capabilities

    async def create_callback(self, payload: Payload, idempotency_key: str) -> CrmOutcome:
        key = idempotency_key if self._capabilities.supports_idempotency else None
        try:
            async with asyncio.timeout(self._timeout.total_seconds()):
                external_id = await self._api.create_task(payload.data, key)
        except ConnectionRefusedError:
            return RetryableFailure("CRM refused the connection")
        except CrmUnavailable as error:
            return RetryableFailure(str(error), error.retry_after)
        except CrmRejected as error:
            return PermanentFailure(str(error))
        except TimeoutError:
            return Ambiguous("CRM did not answer in time")
        except OSError as error:
            return Ambiguous(f"connection to CRM lost: {error}")
        return Accepted(external_id)
