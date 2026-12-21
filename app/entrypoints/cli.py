"""Operational commands.

python -m app.entrypoints.cli seed
python -m app.entrypoints.cli issue-operator-token --operator ops-1 --companies acme,globex
"""

import argparse
import asyncio
from datetime import timedelta

from sqlalchemy.dialects.postgresql import insert

from app.bootstrap import build_container
from app.config import Settings
from app.domain.company import CrmKind, DeliveryLimits
from app.domain.values import CompanyId, OperatorId
from app.infrastructure.db.api_keys import hash_api_key
from app.infrastructure.db.tables import companies
from app.infrastructure.operator_tokens import OperatorTokens

DEMO_COMPANIES = {
    "acme": (CrmKind.CRM_A, "acme-demo-key"),
    "globex": (CrmKind.CRM_B, "globex-demo-key"),
}


async def seed() -> None:
    """Create demo companies with known API keys (local runs only)."""
    container = build_container()
    limits = DeliveryLimits()
    rows = [
        {
            "id": company_id,
            "api_key_hash": hash_api_key(api_key),
            "crm_kind": crm_kind.value,
            "requests_per_second": limits.requests_per_second,
            "burst": limits.burst,
            "max_in_flight": limits.max_in_flight,
        }
        for company_id, (crm_kind, api_key) in DEMO_COMPANIES.items()
    ]
    async with container.engine.begin() as connection:
        await connection.execute(insert(companies).values(rows).on_conflict_do_nothing())
    await container.close()
    for company_id, (crm_kind, api_key) in DEMO_COMPANIES.items():
        print(f"{company_id:8} {crm_kind:6} X-Api-Key: {api_key}")


def issue_operator_token(operator: str, company_ids: str, ttl_hours: float) -> None:
    tokens = OperatorTokens(Settings().jwt_secret)
    scope = {CompanyId(company.strip()) for company in company_ids.split(",") if company.strip()}
    print(tokens.issue(OperatorId(operator), scope, timedelta(hours=ttl_hours)))


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.entrypoints.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("seed", help=seed.__doc__)
    token = commands.add_parser("issue-operator-token", help="print a signed operator token")
    token.add_argument("--operator", required=True)
    token.add_argument("--companies", required=True, help="comma-separated company ids")
    token.add_argument("--ttl-hours", type=float, default=8)

    args = parser.parse_args()
    if args.command == "seed":
        asyncio.run(seed())
    else:
        issue_operator_token(args.operator, args.companies, args.ttl_hours)


if __name__ == "__main__":
    main()
