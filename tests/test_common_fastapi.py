import logging
from importlib import import_module
from typing import Annotated

from fastapi import FastAPI, Query
from fastapi.testclient import TestClient
from pydantic import EmailStr

from scripts.export_openapi import CLIENTS
from src.clients import ClientError
from src.common_config import Environment
from src.common_fastapi import register_exception_handlers, tune_fastapi
from src.config_root_schema import Settings


def test_tune_fastapi_skips_metrics_without_settings():
    app = FastAPI()

    tune_fastapi(
        app,
        Settings(environment=Environment.TESTING),
        logger=logging.getLogger(__name__),
        metrics_namespace="test",
        use_auto_derive_route=False,
        use_fastapi_swagger_patch=False,
        use_custom_exception_handlers=False,
    )

    assert all(getattr(route, "path", None) != "/metrics" for route in app.routes)


def test_every_generated_client_has_an_upstream_error_handler():
    app = FastAPI()
    tune_fastapi(app, Settings(environment=Environment.TESTING), logging.getLogger(__name__), "test")
    assert ClientError in app.exception_handlers
    for name in [*CLIENTS, "sport_v3"]:
        client = import_module(f"src.clients.{name}")
        assert issubclass(client.ClientError, ClientError), name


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
