from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

from app.bootstrap import Container
from app.domain.values import CompanyId


def get_container(request: Request) -> Container:
    container: Container = request.app.state.container
    return container


ContainerDep = Annotated[Container, Depends(get_container)]


async def authenticated_company(
    container: ContainerDep,
    api_key: Annotated[str, Header(alias="X-Api-Key")],
) -> CompanyId:
    company_id = await container.authenticator().company_for(api_key)
    if company_id is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid API key")
    return company_id


CompanyDep = Annotated[CompanyId, Depends(authenticated_company)]
