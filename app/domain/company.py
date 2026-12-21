from dataclasses import dataclass
from enum import StrEnum

from app.domain.values import CompanyId


class CrmKind(StrEnum):
    CRM_A = "crm_a"
    CRM_B = "crm_b"


@dataclass(frozen=True, slots=True)
class DeliveryLimits:
    """How hard we may call this company's CRM (agreed per company)."""

    requests_per_second: float = 5.0
    burst: int = 20
    max_in_flight: int = 5


@dataclass(frozen=True, slots=True)
class Company:
    id: CompanyId
    crm_kind: CrmKind
    limits: DeliveryLimits
