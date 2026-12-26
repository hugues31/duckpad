"""Data Catalog HTTP routes."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from .. import schemas
from ..types import Record
from .context import Context
from .http import Encoded
from .security import signed_in


def router(ctx: Context) -> APIRouter:
    api = APIRouter()
    data_catalog = ctx.services.engine.data_catalog

    @api.get("/api/data-catalog", response_model=None, dependencies=[Depends(signed_in)])
    def overview(
        request: Request,
        q: Annotated[str, Query(max_length=200)] = "",
    ) -> Encoded:
        return Encoded(data_catalog.overview(request.state.user, q))

    @api.get("/api/data-catalog/resource", response_model=None, dependencies=[Depends(signed_in)])
    def resource_detail(
        request: Request,
        connection: Annotated[str, Query(min_length=1, max_length=128)],
        kind: Literal["table", "file"],
        name: Annotated[str, Query(min_length=1, max_length=1024)],
        schema: Annotated[str, Query(max_length=512)] = "",
    ) -> Encoded:
        return Encoded(data_catalog.detail(request.state.user, connection, kind, schema, name))

    @api.put("/api/data-catalog/descriptions", response_model=None, dependencies=[Depends(signed_in)])
    def save_descriptions(data: schemas.SharedDescriptionUpdate, request: Request) -> Record:
        return data_catalog.save_descriptions(
            request.state.user,
            connection=data.connection,
            kind=data.kind,
            schema=data.schema_name,
            name=data.name,
            entries=[
                (entry.target, entry.column, entry.description, entry.expected) for entry in data.entries
            ],
        )

    @api.get("/api/data-catalog/history", response_model=None, dependencies=[Depends(signed_in)])
    def resource_history(
        request: Request,
        connection: Annotated[str, Query(min_length=1, max_length=128)],
        kind: Literal["table", "file"],
        name: Annotated[str, Query(min_length=1, max_length=1024)],
        schema: Annotated[str, Query(max_length=512)] = "",
        limit: Annotated[int, Query(ge=1, le=500)] = 100,
    ) -> Record:
        return data_catalog.history(request.state.user, connection, kind, schema, name, limit=limit)

    @api.post(
        "/api/data-catalog/connections/{connection}/refresh",
        response_model=None,
        dependencies=[Depends(signed_in)],
    )
    def refresh_connection(connection: str, request: Request) -> Record:
        return data_catalog.refresh_connection(request.state.user, connection)

    @api.get(
        "/api/data-catalog/connections/{connection}/files",
        response_model=None,
        dependencies=[Depends(signed_in)],
    )
    def list_connection_files(
        connection: str,
        request: Request,
        path: str = "",
        prefix: str = "",
    ) -> Record:
        return data_catalog.list_files(request.state.user, connection, path, prefix)

    @api.post(
        "/api/data-catalog/connections/{connection}/files/inspect",
        response_model=None,
        dependencies=[Depends(signed_in)],
    )
    def inspect_connection_file(
        connection: str,
        data: schemas.CatalogFileInspect,
        request: Request,
    ) -> Record:
        return data_catalog.inspect_file(request.state.user, connection, data.path)

    @api.get("/api/data-catalog/export", response_model=None, dependencies=[Depends(signed_in)])
    def export_catalog(
        request: Request,
        connection: Annotated[str, Query(min_length=1, max_length=128)],
        kind: Literal["table", "file"] | None = None,
        schema: Annotated[str, Query(max_length=512)] = "",
        name: Annotated[str, Query(max_length=1024)] = "",
    ) -> Encoded:
        return Encoded(
            data_catalog.export_rows(
                request.state.user,
                connection,
                kind=kind,
                schema=schema,
                name=name,
            )
        )

    @api.post("/api/data-catalog/import", response_model=None, dependencies=[Depends(signed_in)])
    def import_catalog(data: schemas.CatalogImportRequest, request: Request) -> Record:
        return data_catalog.import_descriptions(
            request.state.user,
            connection=data.connection,
            resources=[
                (
                    resource.kind,
                    resource.schema_name,
                    resource.name,
                    [(entry.target, entry.column, entry.description) for entry in resource.entries],
                )
                for resource in data.resources
            ],
        )

    return api
