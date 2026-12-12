import pytest
from fastapi import HTTPException

from src.auth import Auth, ServiceClaims, UserClaims, UserJWT
from src.schedule.dependencies import Parser, require_parser_or_admin


def test_parser_or_admin():
    parser = Auth(ServiceClaims(sub="parser", scope="schedule/import-schedule", act_sub="all"), Parser)
    assert require_parser_or_admin(parser) == parser
    user = UserClaims(uid="507f1f77bcf86cd799439011", email="user@example.com")
    with pytest.raises(HTTPException) as exc:
        require_parser_or_admin(Auth(user, UserJWT()))
    assert exc.value.status_code == 403
    user.roles.append("innohassle_admin")
    assert require_parser_or_admin(Auth(user, UserJWT())).user == user
