"""Public map scenes and area search."""

__all__ = ["router"]

from typing import Annotated

from fastapi import APIRouter, Query
from fastapi.responses import FileResponse
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute

from src.auth import PublicDep
from src.logging_ import logger
from src.maps.dependencies import PublicOrAiDep

from . import maps_repo
from .config import settings
from .pdf_export import generate_all_maps_pdf
from .schemas import Scene, SearchResult

router = APIRouter(tags=["Scenes"], route_class=AutoDeriveResponsesAPIRoute)


@router.get("/scenes/")
def scenes(_: PublicOrAiDep) -> list[Scene]:
    return maps_repo.get_all_scenes()


@router.get("/scenes/areas/search")
def search_areas(query: Annotated[str, Query(min_length=1)], _: PublicOrAiDep) -> list[SearchResult]:
    result = maps_repo.search_areas(query=query)
    logger.info(f"Searching areas for `{query}`, Results: {result}")
    return result


@router.get("/pdf")
def export_pdf(_: PublicDep) -> FileResponse:
    pdf_path = generate_all_maps_pdf(settings.static_directory, maps_repo.get_all_scenes())
    return FileResponse(pdf_path, filename="maps.pdf", media_type="application/pdf")
