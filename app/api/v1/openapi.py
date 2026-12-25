"""What FastAPI cannot say by itself about the JSON API in the OpenAPI document."""

from typing import Any

from fastapi import FastAPI
from pydantic.json_schema import models_json_schema

from app.api.v1.dependencies import session_cookie
from app.api.v1.problems import API_PREFIX, Problem
from app.csrf import HEADER_NAME, SAFE_METHODS

CSRF_SCHEME = "CSRF token"


def document_api(app: FastAPI) -> None:
    """Add to the document the schema of the problems, and the CSRF token as something every
    write needs together with the session cookie: FastAPI lists two security schemes as
    alternatives, and the check itself (`app.csrf`) declares no parameter."""
    build_schema = app.openapi

    def openapi() -> dict[str, Any]:
        schema = build_schema()
        _, definitions = models_json_schema(
            [(Problem, "serialization")], ref_template="#/components/schemas/{model}"
        )
        components = schema["components"]
        components["schemas"].update(definitions["$defs"])
        components["securitySchemes"][CSRF_SCHEME] = {
            "type": "apiKey",
            "in": "header",
            "name": HEADER_NAME,
            "description": (
                "The session's token, which every write sends: the `content` of"
                ' `<meta name="csrf-token">` in the source of any Waystack page.'
            ),
        }
        for path, operations in schema["paths"].items():
            if path.startswith(f"{API_PREFIX}/"):
                for method, operation in operations.items():
                    if method.upper() not in SAFE_METHODS:
                        operation["security"] = [{session_cookie.scheme_name: [], CSRF_SCHEME: []}]
        return schema

    app.openapi = openapi
