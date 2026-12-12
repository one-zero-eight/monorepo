import logging
from types import SimpleNamespace
from typing import Annotated

from fastapi import FastAPI, Query
from fastapi.testclient import TestClient
from pydantic import EmailStr

from src.common_fastapi import register_exception_handlers, tune_fastapi


def test_tune_fastapi_skips_metrics_without_settings(monkeypatch):
    import src.config_root_schema

    monkeypatch.setattr(
        src.config_root_schema,
        "load_root_settings",
        lambda: SimpleNamespace(metrics=None, environment="testing"),
    )
    app = FastAPI()

    tune_fastapi(
        app,
        logger=logging.getLogger(__name__),
        metrics_namespace="test",
        use_auto_derive_route=False,
        use_fastapi_swagger_patch=False,
        use_custom_exception_handlers=False,
    )

    assert all(getattr(route, "path", None) != "/metrics" for route in app.routes)


def test_invalid_email_returns_original_validation_contract_not_internal_error():
    app = FastAPI()
    app.state.logger = logging.getLogger(__name__)
    register_exception_handlers(app)

    @app.get("/email")
    def email(value: Annotated[EmailStr, Query()]) -> str:
        return str(value)

    with TestClient(app) as client:
        response = client.get("/email", params={"value": "not-an-email"})
        assert response.status_code == 422
        error = response.json()["detail"][0]
        assert error["type"] == "value_error"
        assert error["loc"] == ["query", "value"]
        assert error["input"] == "not-an-email"
