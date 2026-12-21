from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.application.processes.recovery import Operator
from app.bootstrap import Container
from app.domain.values import CompanyId
from app.infrastructure.operator_tokens import InvalidToken


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


async def authenticated_company(
    container: ContainerDep,
    api_key: Annotated[str | None, Header(alias="X-Api-Key")] = None,
) -> CompanyId:
    company_id = await container.authenticator().company_for(api_key) if api_key else None
    if company_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid API key")
    return company_id


CompanyDep = Annotated[CompanyId, Depends(authenticated_company)]


def authenticated_operator(
    container: ContainerDep,
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
    ],
) -> Operator:
    if credentials is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "operator token required")
    try:
        return container.operator_tokens().verify(credentials.credentials)
    except InvalidToken as error:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid operator token") from error


OperatorDep = Annotated[Operator, Depends(authenticated_operator)]
