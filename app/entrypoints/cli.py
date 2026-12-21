"""Operational commands.

python -m app.entrypoints.cli seed    # demo companies with known API keys
"""

import asyncio
import sys

from sqlalchemy.dialects.postgresql import insert

from app.bootstrap import build_container
from app.domain.company import CrmKind, DeliveryLimits
from app.infrastructure.db.api_keys import hash_api_key
from app.infrastructure.db.tables import companies

DEMO_COMPANIES = {
    "acme": (CrmKind.CRM_A, "acme-demo-key"),
    "globex": (CrmKind.CRM_B, "globex-demo-key"),
}


async def seed() -> None:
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


COMMANDS = {"seed": seed}

if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in COMMANDS:
        sys.exit(f"usage: python -m app.entrypoints.cli {{{'|'.join(COMMANDS)}}}")
    asyncio.run(COMMANDS[command]())
