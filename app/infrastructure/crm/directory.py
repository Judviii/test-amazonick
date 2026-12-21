from datetime import timedelta

from app.application.ports import Clock
from app.domain.company import Company, CrmKind
from app.domain.values import CompanyId, CrmCapabilities
from app.infrastructure.crm.adapter import CrmAdapter
from app.infrastructure.crm.fake_api import FakeCrmApi

CAPABILITIES = {
    CrmKind.CRM_A: CrmCapabilities(supports_idempotency=True, idempotency_ttl=timedelta(hours=24)),
    CrmKind.CRM_B: CrmCapabilities(supports_idempotency=False),
}


class FakeCrmDirectory:
    """One fake CRM account per company, as each company has its own credentials.

    In production this would read the company's CRM endpoint and secrets.
    """

    def __init__(self, clock: Clock, call_timeout: timedelta) -> None:
        self._clock = clock
        self._call_timeout = call_timeout
        self._accounts: dict[CompanyId, FakeCrmApi] = {}

    def for_company(self, company: Company) -> CrmAdapter:
        capabilities = CAPABILITIES[company.crm_kind]
        return CrmAdapter(self.account(company), capabilities, self._call_timeout)

    def account(self, company: Company) -> FakeCrmApi:
        if company.id not in self._accounts:
            self._accounts[company.id] = FakeCrmApi(
                name=f"{company.crm_kind}-{company.id}",
                clock=self._clock,
                idempotency_ttl=CAPABILITIES[company.crm_kind].idempotency_ttl,
            )
        return self._accounts[company.id]
