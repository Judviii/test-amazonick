import hashlib

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from app.domain.values import CompanyId
from app.infrastructure.db.tables import companies


def hash_api_key(api_key: str) -> str:
    """API keys are long random tokens, so a fast hash is enough: we only need to
    avoid keeping usable keys in the database."""
    return hashlib.sha256(api_key.encode()).hexdigest()


class ApiKeyAuthenticator:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def company_for(self, api_key: str) -> CompanyId | None:
        statement = select(companies.c.id).where(companies.c.api_key_hash == hash_api_key(api_key))
        async with self._engine.connect() as connection:
            company_id = (await connection.execute(statement)).scalar_one_or_none()
        return CompanyId(company_id) if company_id else None
