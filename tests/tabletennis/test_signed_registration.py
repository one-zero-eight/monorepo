"""Registration uses the authenticated signed profile, not a second self lookup."""

import respx


def test_registration_uses_signed_name_without_accounts_request(tabletennis_client, make_internal_token):
    uid = "507f1f77bcf86cd799439011"
    token = make_internal_token("tabletennis", uid=uid, name="Signed Player", email="signed@innopolis.university")
    with respx.mock(assert_all_mocked=True, assert_all_called=False):
        response = tabletennis_client.post("/reg", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200 and response.json()["nickname"] == "Signed Player"
