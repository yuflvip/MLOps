from pathlib import Path

from fastapi import APIRouter, Depends, Request

from app.api.routers import get_container, get_request_context
from app.api.routers.weight_packages import invoke
from app.api.schemas.corenoc import ReleaseInput, ReleaseConfirmation
from app.application.services.corenoc_release_service import CorenocReleaseService

router = APIRouter(prefix="/weight-packages", tags=["corenoc-releases"])


async def get_service(container=Depends(get_container)):
    root = Path(container.settings.model_packaging.storage_root)
    if not root.is_absolute():
        root = container.config_dir.parent / root
    with container.session_factory() as session:
        yield CorenocReleaseService(session, container.settings.corenoc, container.settings.model_packaging, root)


@router.get("/{id}/corenoc/options")
def options(id: int, service=Depends(get_service), context=Depends(get_request_context)):
    return invoke(lambda: service.options(id), context)


@router.post("/{id}/corenoc/preview")
def preview(id: int, payload: ReleaseInput, service=Depends(get_service), context=Depends(get_request_context)):
    return invoke(lambda: service.preview(id, payload), context)


@router.post("/{id}/corenoc/releases")
def confirm(id: int, payload: ReleaseConfirmation, request: Request,
            service=Depends(get_service), context=Depends(get_request_context)):
    return invoke(lambda: service.confirm(id, payload.preview_token, payload.confirmed,
        request.client.host if request.client else "", context.request_id), context)


@router.get("/{id}/corenoc/releases")
def history(id: int, service=Depends(get_service), context=Depends(get_request_context)):
    return invoke(lambda: service.history(id), context)


@router.post("/{id}/corenoc/releases/{release_id}/retry")
def retry(id: int, release_id: int, service=Depends(get_service), context=Depends(get_request_context)):
    return invoke(lambda: service.retry(id, release_id), context)
