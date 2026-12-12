"""Clubs and membership. Only leaders and administrators can preview pending changes."""

import datetime as dtm
from io import BytesIO

import beanie.exceptions
import filetype
from beanie import PydanticObjectId
from fastapi import APIRouter, HTTPException, UploadFile
from fastapi_derive_responses import AutoDeriveResponsesAPIRoute
from PIL import Image
from pymongo.errors import DuplicateKeyError
from starlette import status
from starlette.responses import RedirectResponse

from src.accounts_runtime import AccountsDep
from src.auth import Auth, PublicDep, UserDep
from src.clubs.dependencies import ClubAccess, ClubsAdminDep, PublicOrAiDep, club_access, require_club_access
from src.clubs.modules.clubs.schemas import ClubView
from src.clubs.mongo import Club, PendingClubUpdate
from src.common_pydantic import BaseSchema
from src.inh_accounts_sdk import InNoHassleAccounts

from . import clubs_repo
from .description_images_repo import description_images_repo
from .logos_repo import logos_repo

router = APIRouter(
    prefix="/clubs",
    tags=["Clubs"],
    route_class=AutoDeriveResponsesAPIRoute,
)


def _club_view(club: Club | None, access: ClubAccess) -> ClubView:
    if club is None:
        raise HTTPException(404, "Club not found")
    view = ClubView.model_validate(club, from_attributes=True)
    if not access.can_manage(club):
        view.pending_update = None
    return view


@router.get("/", responses={status.HTTP_200_OK: {"description": "List of clubs"}})
async def get_clubs_list(auth: PublicOrAiDep) -> list[ClubView]:
    """Get list of clubs."""
    access = await club_access(auth)
    return [_club_view(club, access) for club in await clubs_repo.read_all()]


@router.post(
    "/",
    responses={
        status.HTTP_201_CREATED: {"description": "New club is created"},
        status.HTTP_403_FORBIDDEN: {"description": "Only admin can create the club"},
    },
)
async def create_club(club_info: clubs_repo.CreateClub, _: ClubsAdminDep) -> Club:
    """Create a new club."""
    return await clubs_repo.create(club_info)


@router.get(
    "/by-id/{id}",
    responses={
        status.HTTP_200_OK: {"description": "Club info"},
        status.HTTP_404_NOT_FOUND: {"description": "Club not found"},
    },
)
async def get_club_info(id: PydanticObjectId, auth: PublicDep) -> ClubView:
    """Public club info; normal authenticated leaders/admins can preview pending changes."""
    return _club_view(await clubs_repo.read(id), await club_access(auth))


@router.get(
    "/by-slug/{slug}",
    responses={
        status.HTTP_200_OK: {"description": "Club info"},
        status.HTTP_404_NOT_FOUND: {"description": "Club not found"},
    },
)
async def get_club_info_by_slug(slug: str, auth: PublicDep) -> ClubView:
    """Public club info; normal authenticated leaders/admins can preview pending changes."""
    return _club_view(await clubs_repo.read_by_slug(slug), await club_access(auth))


EDIT_RESPONSES: dict[int | str, dict[str, str]] = {
    status.HTTP_200_OK: {"description": "Changed club info successfully"},
    status.HTTP_400_BAD_REQUEST: {"description": "Slug already exists"},
    status.HTTP_403_FORBIDDEN: {"description": "Only admin or leader can change club info"},
    status.HTTP_404_NOT_FOUND: {"description": "Club not found"},
}


@router.post("/by-id/{id}", responses=EDIT_RESPONSES)
async def edit_club_info(
    id: PydanticObjectId, club_info: clubs_repo.UpdateClub, auth: UserDep, accounts: AccountsDep
) -> Club:
    return await _edit_club(await clubs_repo.read(id), club_info, auth, accounts)


@router.post("/by-slug/{slug}", responses=EDIT_RESPONSES)
async def edit_club_info_by_slug(
    slug: str, update_club: clubs_repo.UpdateClub, auth: UserDep, accounts: AccountsDep
) -> Club:
    return await _edit_club(await clubs_repo.read_by_slug(slug), update_club, auth, accounts)


async def _edit_club(
    target: Club | None, changes: clubs_repo.UpdateClub, auth: Auth, accounts: InNoHassleAccounts
) -> Club:
    club, is_admin = await require_club_access(target, auth, "Only admin or leader can change club info")
    if changes.new_leader_email:
        leader = await accounts.get_user(email=changes.new_leader_email)
        if leader is None:
            raise HTTPException(404, "New leader email not found")
        changes.leader_innohassle_id = leader.id
        changes.new_leader_email = None

    if not is_admin:
        club.pending_update = PendingClubUpdate(
            submitted_at=dtm.datetime.now(dtm.UTC),
            **changes.model_dump(exclude={"new_leader_email", "pending_update", "slug", "is_active"}),
        )
        await club.save()
        return club

    if club.id is None:
        raise HTTPException(500, "Stored club is missing its document ID")
    try:
        updated = await clubs_repo.update(club.id, changes.to_club_schema())
    except (beanie.exceptions.RevisionIdWasChanged, DuplicateKeyError) as error:
        raise HTTPException(400, "Slug already exists") from error
    if updated is None:
        raise HTTPException(404, "Club not found")
    return updated


@router.delete(
    "/by-id/{id}",
    responses={
        status.HTTP_200_OK: {"description": "Deleted club successfully"},
        status.HTTP_403_FORBIDDEN: {"description": "Only admin can delete the club"},
        status.HTTP_404_NOT_FOUND: {"description": "Club not found"},
    },
)
async def delete_club(id: PydanticObjectId, _: ClubsAdminDep) -> None:
    """Delete a club."""
    result = await clubs_repo.delete(id)
    if not result:
        raise HTTPException(status_code=404, detail="Club not found")


CLUB_LOGO_SIZE = 512
"Logo variant served by the logo endpoints."


def _club_logo_redirect(logo_file_id: str) -> RedirectResponse:
    return RedirectResponse(url=logos_repo.get_club_logo_url(logo_file_id, CLUB_LOGO_SIZE))


@router.get(
    "/by-id/{id}/logo",
    responses={
        status.HTTP_307_TEMPORARY_REDIRECT: {"description": "Redirect to the club logo"},
        status.HTTP_404_NOT_FOUND: {"description": "Club not found or no logo available"},
    },
    response_class=RedirectResponse,
)
async def get_club_logo(id: PydanticObjectId) -> RedirectResponse:
    """Get club info."""
    club = await clubs_repo.read(id)
    if not club:
        raise HTTPException(status_code=404, detail="Club not found")

    if not club.logo_file_id:
        raise HTTPException(status_code=404, detail="No logo available")

    return _club_logo_redirect(club.logo_file_id)


@router.get(
    "/by-id/{id}/pending-logo",
    summary="Get pending club logo",
    responses={
        status.HTTP_307_TEMPORARY_REDIRECT: {"description": "Redirect to the pending club logo"},
        status.HTTP_401_UNAUTHORIZED: {"description": "Credentials not provided or invalid"},
        status.HTTP_403_FORBIDDEN: {"description": "Only admin or leader can view the pending club logo"},
        status.HTTP_404_NOT_FOUND: {"description": "Club not found or no pending logo available"},
    },
    response_class=RedirectResponse,
)
async def get_pending_club_logo(id: PydanticObjectId, auth: UserDep) -> RedirectResponse:
    """Get the logo from a club pending update, waiting for admin approval.

    Behaves exactly like the approved logo endpoint, but serves
    `pending_update.logo_file_id`. Unapproved content is not public: only the
    club leader and admins can read it.
    """
    club, _ = await require_club_access(
        await clubs_repo.read(id), auth, "Only admin or leader can view the pending club logo"
    )

    pending_logo_file_id = club.pending_update.logo_file_id if club.pending_update else None
    if not pending_logo_file_id or pending_logo_file_id == club.logo_file_id:
        raise HTTPException(status_code=404, detail="No pending logo available")

    return _club_logo_redirect(pending_logo_file_id)


@router.post(
    "/by-id/{id}/logo",
    responses={
        status.HTTP_200_OK: {"description": "Changed club logo successfully"},
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid content type"},
        status.HTTP_403_FORBIDDEN: {"description": "Only admin or leader can change club logo"},
        status.HTTP_404_NOT_FOUND: {"description": "Club not found"},
    },
)
async def set_club_logo(id: PydanticObjectId, logo_file: UploadFile, auth: UserDep) -> Club:
    """Set a club logo picture."""
    club, is_admin = await require_club_access(
        await clubs_repo.read(id), auth, "Only admin or leader can change club logo"
    )

    bytes_ = await logo_file.read()
    content_type = logo_file.content_type
    if content_type is None:  # pragma: no cover
        kind = filetype.guess(bytes_)
        content_type = kind.mime if kind else None

    if content_type not in ("image/jpeg", "image/png", "image/webp"):
        raise HTTPException(status_code=400, detail=f"Invalid content type ({content_type})")

    # Convert to webp and resize to 512
    image = Image.open(BytesIO(bytes_))

    full_buf = BytesIO()
    image.save(full_buf, format="WEBP")
    image_bytes = full_buf.getvalue()

    thumb = image.copy()
    thumb.thumbnail((512, 512), Image.Resampling.LANCZOS)
    thumb_buf = BytesIO()
    thumb.save(thumb_buf, format="WEBP", quality=95, method=6)
    image_512_bytes = thumb_buf.getvalue()

    # Save file
    logo_file_id = str(PydanticObjectId())
    logos_repo.put_club_logo(logo_file_id, None, image_bytes, "image/webp")
    logos_repo.put_club_logo(logo_file_id, 512, image_512_bytes, "image/webp")

    if is_admin:
        club.logo_file_id = logo_file_id
    else:
        if not club.pending_update:
            club.pending_update = PendingClubUpdate(
                submitted_at=dtm.datetime.now(dtm.UTC),
                **club.model_dump(include=set(PendingClubUpdate.model_fields)),
            )
        club.pending_update.logo_file_id = logo_file_id
        club.pending_update.submitted_at = dtm.datetime.now(dtm.UTC)

    await club.save()
    return club


class DescriptionImageUploadResponse(BaseSchema):
    image_id: str
    "File ID to reference in club description"


@router.get(
    "/description-images/{image_id}",
    responses={
        status.HTTP_307_TEMPORARY_REDIRECT: {"description": "Redirect to the description image"},
        status.HTTP_404_NOT_FOUND: {"description": "Image not found"},
    },
    response_class=RedirectResponse,
)
async def get_description_image(image_id: str) -> RedirectResponse:
    """Get a club description image."""
    if not description_images_repo.exists(image_id):
        raise HTTPException(status_code=404, detail="Image not found")

    return RedirectResponse(url=description_images_repo.get_url(image_id))


@router.post(
    "/by-id/{id}/description-images",
    responses={
        status.HTTP_200_OK: {"description": "Description image uploaded successfully"},
        status.HTTP_400_BAD_REQUEST: {"description": "Invalid content type"},
        status.HTTP_403_FORBIDDEN: {"description": "Only club leader or admin can upload description images"},
        status.HTTP_404_NOT_FOUND: {"description": "Club not found"},
    },
)
async def upload_description_image(
    auth: UserDep,
    image_file: UploadFile,
    id: PydanticObjectId,
) -> DescriptionImageUploadResponse:
    """Upload an image for use in club description."""
    await require_club_access(
        await clubs_repo.read(id), auth, "Only club leader or admin can upload description images"
    )
    bytes_ = await image_file.read()
    content_type = image_file.content_type
    if content_type is None:  # pragma: no cover
        kind = filetype.guess(bytes_)
        content_type = kind.mime if kind else None

    if content_type not in ("image/jpeg", "image/png", "image/webp"):
        raise HTTPException(status_code=400, detail=f"Invalid content type ({content_type})")

    image = Image.open(BytesIO(bytes_))
    buf = BytesIO()
    image.save(buf, format="WEBP", quality=90)
    image_bytes = buf.getvalue()

    image_id = str(PydanticObjectId())
    description_images_repo.put(image_id, image_bytes, "image/webp")

    return DescriptionImageUploadResponse(image_id=image_id)


@router.get(
    "/pending-updates",
    responses={
        status.HTTP_200_OK: {"description": "List of clubs with pending updates"},
        status.HTTP_403_FORBIDDEN: {"description": "Only admin can view all pending updates"},
    },
)
async def get_pending_updates(_: ClubsAdminDep) -> list[Club]:
    """Get list of clubs with pending updates."""
    return await clubs_repo.get_pending_updates()


@router.post(
    "/by-id/{id}/approve-update",
    responses={
        status.HTTP_200_OK: {"description": "Approved pending update"},
        status.HTTP_403_FORBIDDEN: {"description": "Only admin can approve updates"},
        status.HTTP_404_NOT_FOUND: {"description": "Club not found"},
    },
)
async def approve_club_update(id: PydanticObjectId, _: ClubsAdminDep) -> Club:
    """Approve a pending club update."""
    club = await clubs_repo.approve_update(id)
    if not club:
        raise HTTPException(status_code=404, detail="Club not found")
    return club


@router.post(
    "/by-id/{id}/reject-update",
    responses={
        status.HTTP_200_OK: {"description": "Rejected pending update"},
        status.HTTP_403_FORBIDDEN: {"description": "Only admin can reject updates"},
        status.HTTP_404_NOT_FOUND: {"description": "Club not found"},
    },
)
async def reject_club_update(id: PydanticObjectId, _: ClubsAdminDep) -> Club:
    """Reject a pending club update."""
    club = await clubs_repo.reject_update(id)
    if not club:
        raise HTTPException(status_code=404, detail="Club not found")
    return club
