"""Run approval HTTP routes: people review the runs that agents request."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from .. import schemas
from ..types import Record
from .context import Context
from .security import no_api_token, run_approval_reviewer


def router(ctx: Context) -> APIRouter:
    api = APIRouter()
    run_approvals = ctx.run_approvals
    # A token cannot answer for a person, even a token of the reviewer's own account.
    person = Depends(no_api_token("API tokens cannot review agent runs; sign in interactively"))

    @api.get(
        "/api/run-approvals/{approval}",
        response_model=None,
        dependencies=[person, Depends(run_approval_reviewer)],
    )
    def review(approval: str) -> Record:
        return run_approvals.review(approval)

    @api.post(
        "/api/run-approvals/{approval}/decision",
        response_model=None,
        dependencies=[person, Depends(run_approval_reviewer)],
    )
    def decide(approval: str, data: schemas.RunDecision, request: Request) -> Record:
        return run_approvals.decide(request.state.user, approval, data.approve)

    return api
