from datetime import UTC, datetime, timedelta

import jwt
import pytest

from app.domain.values import CompanyId, OperatorId
from app.infrastructure.operator_tokens import InvalidToken, OperatorTokens

SECRET = "unit-test-secret-at-least-32-bytes"
ACME = CompanyId("acme")


def test_token_carries_the_operator_and_their_companies() -> None:
    tokens = OperatorTokens(SECRET)

    operator = tokens.verify(tokens.issue(OperatorId("ops-1"), {ACME}, timedelta(hours=1)))

    assert operator.id == "ops-1"
    assert operator.can_access(ACME)
    assert not operator.can_access(CompanyId("globex"))


@pytest.mark.parametrize(
    "token",
    [
        OperatorTokens("another-secret-also-at-least-32-bytes").issue(
            OperatorId("ops-1"), {ACME}, timedelta(hours=1)
        ),
        OperatorTokens(SECRET).issue(OperatorId("ops-1"), {ACME}, timedelta(seconds=-1)),
        jwt.encode({"sub": "ops-1", "companies": ["acme"]}, SECRET, algorithm="HS256"),
        jwt.encode(
            {
                "sub": "ops-1",
                "role": "operator",
                "companies": "acme",
                "iss": "handoff-sync",
                "aud": "operator-api",
                "exp": datetime.now(UTC) + timedelta(hours=1),
            },
            SECRET,
            algorithm="HS256",
        ),
        "not-a-token",
    ],
    ids=["foreign-signature", "expired", "missing-claims", "companies-not-a-list", "garbage"],
)
def test_invalid_tokens_are_rejected(token: str) -> None:
    with pytest.raises(InvalidToken):
        OperatorTokens(SECRET).verify(token)
