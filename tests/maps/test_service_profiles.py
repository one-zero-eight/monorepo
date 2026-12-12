"""Service access to public map data."""

import httpx
import pytest

ACTOR = "507f1f77bcf86cd799439011"
OTHER = "507f1f77bcf86cd799439012"


def credentials(make_service_token, scope="maps/ai-tools", actor=ACTOR):
    return {"Authorization": f"Bearer {make_service_token(scope, actor=actor)}"}


@pytest.mark.parametrize("path", ["/scenes/", "/scenes/areas/search?query=305"])
def test_ai_map_projection_equals_public_and_user_projection(maps_client, make_service_token, make_user_token, path):
    public = maps_client.get(path)
    ai = maps_client.get(path, headers=credentials(make_service_token))
    user = maps_client.get(
        path, headers={"Authorization": f"Bearer {make_user_token(ACTOR, 'guard-author@innopolis.university')}"}
    )
    assert public.status_code == ai.status_code == user.status_code == 200
    assert ai.json() == public.json() == user.json()


def test_generated_maps_client_import_and_signed_receiver_roundtrip(maps_client, make_service_token):
    from src.clients.maps import MapsClient

    async def roundtrip():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=maps_client.app)) as http:
            client = MapsClient(
                http,
                "http://receiver",
                headers={"Authorization": "Bearer " + make_service_token("maps/ai-tools", actor=ACTOR)},
            )
            scenes = await client.scenes_scenes()
            assert any(scene.scene_id == "university-floor-3" for scene in scenes)
            matches = await client.scenes_search_areas(query_arg="305")
            assert matches[0].scene_id == "university-floor-3"

    maps_client.portal.call(roundtrip)
