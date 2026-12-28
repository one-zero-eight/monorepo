"""Compare each API's published access policy with the checked-in route table."""

from importlib import import_module
from pathlib import Path

from fastapi.routing import APIRoute, iter_route_contexts

from scripts.export_openapi import SERVICES
from src.auth.openapi import route_auth

APPLICATIONS = {
    **SERVICES,
    **{
        name: f"src.{name}.app" for name in ("board_games", "forms", "guard", "student_affairs", "tabletennis", "timer")
    },
}


def test_route_access():
    actual = []
    for service, module in APPLICATIONS.items():
        app = import_module(module).app
        paths = app.openapi()["paths"]
        for route in iter_route_contexts(app.routes):
            if not isinstance(route.original_route, APIRoute) or not route.path:
                continue
            policy = route_auth(route)
            if not policy and (route.path in ("/", "/docs", "/metrics") or route.path.startswith("/swagger/")):
                continue
            options = list(map(str, policy.options)) if policy else []
            for method in route.methods or ():
                if route.include_in_schema:
                    operation = paths[route.path_format][method.lower()]
                    assert operation.get("x-accepts", []) == options, (service, method, route.path)
                actual.append(f"{service} {method} {route.path} {', '.join(options) or '-'}")
    expected = Path(__file__).with_name("auth_routes.txt").read_text().splitlines()
    assert sorted(actual) == expected
