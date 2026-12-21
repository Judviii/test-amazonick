from datetime import UTC, datetime, timedelta

import jwt

from app.application.processes.recovery import Operator
from app.domain.values import CompanyId, OperatorId

ISSUER = "handoff-sync"
AUDIENCE = "operator-api"
ROLE = "operator"


class InvalidToken(Exception):
    pass


class OperatorTokens:
    def __init__(self, secret: str) -> None:
        self._secret = secret

    def issue(self, operator_id: OperatorId, companies: set[CompanyId], ttl: timedelta) -> str:
        now = datetime.now(UTC)  # wall clock on purpose: JWT expiry is checked against it
        claims = {
            "sub": operator_id,
            "role": ROLE,
            "companies": sorted(companies),
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": now,
            "exp": now + ttl,
        }
        return jwt.encode(claims, self._secret, algorithm="HS256")

    def verify(self, token: str) -> Operator:
        try:
            claims = jwt.decode(
                token,
                self._secret,
                algorithms=["HS256"],
                audience=AUDIENCE,
                issuer=ISSUER,
                options={"require": ["sub", "exp", "role", "companies"]},
            )
        except jwt.PyJWTError as error:
            raise InvalidToken(str(error)) from error
        if claims["role"] != ROLE:
            raise InvalidToken("not an operator token")
        companies = claims["companies"]
        if not isinstance(companies, list) or not all(isinstance(c, str) for c in companies):
            raise InvalidToken("companies must be a list of company ids")
        return Operator(
            id=OperatorId(claims["sub"]),
            companies=frozenset(CompanyId(company) for company in companies),
        )
