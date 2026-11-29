"""Benchmark API routes.

Connections (Settings) say which benchmark and how it reaches this Space;
targets are per endpoint. The rest proxies the benchmark's console and reports.
"""

from collections.abc import Awaitable
from typing import Any, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import JSONResponse, StreamingResponse

from syft_space.components.benchmarks.handlers import BenchmarkHandler, PassedRefusal
from syft_space.components.benchmarks.locality import Locality, locality
from syft_space.components.benchmarks.schemas import (
    CombineMembersRequest,
    CombineRequest,
    ConnectionRequest,
    ConnectionResponse,
    JobResponse,
    ProviderCredential,
    ProviderKeyState,
    ProviderResponse,
    ProviderUrls,
    ReaskRequest,
    RunRequest,
    TargetRequest,
    TargetResponse,
    WindowResponse,
)
from syft_space.components.tenants.dependency import get_tenant_dependency
from syft_space.components.tenants.entities import Tenant

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

T = TypeVar("T")


async def _or_refusal(call: Awaitable[T]) -> T | JSONResponse:
    """The call's result, or the benchmark's refusal body under its status."""
    try:
        return await call
    except PassedRefusal as refused:
        return JSONResponse(status_code=refused.status, content=refused.body)


def _file_meta(headers: dict[str, str], default_type: str) -> dict[str, Any]:
    """Media type and disposition of a file the benchmark sent, to pass it on."""
    passed = {}
    if headers.get("content-disposition"):
        passed["Content-Disposition"] = headers["content-disposition"]
    return {
        "media_type": headers.get("content-type") or default_type,
        "headers": passed,
    }


def build_benchmark_routes(handler: BenchmarkHandler) -> APIRouter:
    """Build the benchmark routes."""
    router = APIRouter(prefix="/benchmarks", tags=["benchmarks"])

    def get_handler() -> BenchmarkHandler:
        return handler

    # --- connections -------------------------------------------------------

    @router.get("/locality", response_model=Locality)
    async def get_locality(
        url: str,
        tenant: Tenant = Depends(get_tenant_dependency),
    ) -> Locality:
        """Whether an address the Space calls or hands out stays on this machine
        or its Docker network; for the connection form's labels."""
        return locality(url)

    @router.get("/connections", response_model=list[ConnectionResponse])
    async def list_connections(
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> list[ConnectionResponse]:
        """Connected benchmarks."""
        return await handler.list_connections(tenant)

    @router.post(
        "/connections",
        response_model=ConnectionResponse,
        status_code=status.HTTP_201_CREATED,
    )
    async def connect(
        request: ConnectionRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> ConnectionResponse:
        """Connect a benchmark; the reply includes its self-description."""
        return await handler.connect(tenant, request)

    @router.put("/connections/{connection_id}", response_model=ConnectionResponse)
    async def update_connection(
        connection_id: UUID,
        request: ConnectionRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> ConnectionResponse:
        """Update a connection."""
        return await handler.update_connection(tenant, connection_id, request)

    @router.post(
        "/connections/{connection_id}/check", response_model=ConnectionResponse
    )
    async def check_connection(
        connection_id: UUID,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> ConnectionResponse:
        """Re-check the benchmark's reachability and self-description."""
        return await handler.check_connection(tenant, connection_id)

    @router.delete(
        "/connections/{connection_id}", status_code=status.HTTP_204_NO_CONTENT
    )
    async def disconnect(
        connection_id: UUID,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> None:
        """Remove a connection; endpoints keep their settings."""
        await handler.disconnect(tenant, connection_id)

    # --- the model catalogue -----------------------------------------------

    @router.get("/connections/{connection_id}/models")
    async def list_models(
        connection_id: UUID,
        q: str = "",
        vendor: str = "",
        supports: str = "",
        lacks: str = "",
        web_search: str = "",
        include_retired: bool = False,
        limit: int = 0,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """The benchmark's model catalogue, passed through unchanged.

        Args:
            q: Free text over the identifier and the shown name
            vendor: One vendor only
            supports: Comma-separated request parameters the model must honour
            lacks: Comma-separated request parameters the model must not take
            web_search: native, plugin, none, or any (native or plugin)
            include_retired: Keep models the provider has dated for withdrawal
            limit: Cap on the answer; zero — everything
        """
        return await handler.models(
            tenant,
            connection_id,
            {
                "q": q,
                "vendor": vendor,
                "supports": supports,
                "lacks": lacks,
                "web_search": web_search,
                "include_retired": include_retired,
                "limit": limit,
            },
        )

    @router.post("/connections/{connection_id}/models/refresh")
    async def refresh_models(
        connection_id: UUID,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """Have the benchmark refetch its provider's model list."""
        return await handler.refresh_models(tenant, connection_id)

    # --- the model providers -------------------------------------------------

    @router.get(
        "/connections/{connection_id}/provider", response_model=ProviderResponse
    )
    async def get_provider(
        connection_id: UUID,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> ProviderResponse:
        """The shared default provider, and the per-role overrides."""
        return await handler.get_provider(tenant, connection_id)

    @router.put(
        "/connections/{connection_id}/provider", response_model=ProviderResponse
    )
    async def save_provider(
        connection_id: UUID,
        urls: ProviderUrls,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> ProviderResponse:
        """Set provider URLs per role; keys use ``/provider/credentials/{name}``."""
        return await handler.save_provider(tenant, connection_id, urls)

    @router.put(
        "/connections/{connection_id}/provider/credentials/{name}",
        response_model=ProviderKeyState,
    )
    async def save_provider_credential(
        connection_id: UUID,
        name: str,
        credential: ProviderCredential,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> ProviderKeyState:
        """Set one provider key; it is never returned, only whether it is set."""
        return await handler.save_provider_credential(
            tenant, connection_id, name, credential.value
        )

    @router.delete(
        "/connections/{connection_id}/provider/credentials/{name}",
        response_model=ProviderKeyState,
    )
    async def delete_provider_credential(
        connection_id: UUID,
        name: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> ProviderKeyState:
        """Clear one provider key; the role falls back to the shared default."""
        return await handler.delete_provider_credential(tenant, connection_id, name)

    # --- per endpoint ------------------------------------------------------

    @router.get("/endpoints/{slug}", response_model=TargetResponse)
    async def get_target(
        slug: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> TargetResponse:
        """This endpoint's benchmark settings and last job.

        ``measured: false`` means the endpoint is not opted in.
        """
        return await handler.get_target(tenant, slug)

    @router.put("/endpoints/{slug}", response_model=TargetResponse)
    async def save_target(
        slug: str,
        request: TargetRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> TargetResponse:
        """Start measuring this endpoint, or change how."""
        return await handler.save_target(tenant, slug, request)

    @router.get("/endpoints/{slug}/window", response_model=WindowResponse)
    async def get_window(
        slug: str,
        days: int | None = Query(default=None, ge=0),
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> WindowResponse:
        """Articles in the time window; ``days`` overrides the saved window."""
        return await handler.window(tenant, slug, days)

    @router.post(
        "/endpoints/{slug}/runs",
        response_model=JobResponse,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            409: {"description": "A run with documents met an active job"},
        },
    )
    async def start_run(
        slug: str,
        request: RunRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> JobResponse | JSONResponse:
        """Start a run; 202, the job runs in the background. A run with
        ``documents`` while a job is queued or running is the benchmark's 409,
        ``{"detail", "active_job_id"}``."""
        return await _or_refusal(handler.start_run(tenant, slug, request))

    @router.post(
        "/endpoints/{slug}/reasks",
        response_model=None,
        status_code=status.HTTP_202_ACCEPTED,
        responses={
            200: {"description": "A dry run: what the re-ask would ask and cost"},
            409: {"description": "A re-ask of this endpoint is queued or running"},
            422: {"description": "The runs cannot be re-asked"},
        },
    )
    async def start_reask(
        slug: str,
        request: ReaskRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> JobResponse | JSONResponse:
        """Re-ask finished runs (202, the job); it runs beside the endpoint's
        other jobs. ``dry_run`` answers 200 with ``{questions,
        answers_planned, estimated_usd, max_job_usd}``. The benchmark's 409
        ``{"detail", "active_job_id"}`` and 422 pass through."""
        reply = await _or_refusal(handler.start_reask(tenant, slug, request))
        if isinstance(reply, dict):
            return JSONResponse(content=reply)
        return reply

    # --- the console, embedded: pairs, results, judging, report ------------

    @router.patch("/endpoints/{slug}/console/pairs/{pair_id}")
    async def update_pair(
        slug: str,
        pair_id: str,
        body: dict,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """Set a pair's status by hand: ``{"status": ..., "note": ...}``."""
        return await handler.update_pair(tenant, slug, pair_id, body)

    @router.get("/endpoints/{slug}/console/results")
    async def list_results(
        slug: str,
        verdict: str = "",
        qa_id: str = "",
        model: str = "",
        job: str = "",
        limit: int | None = None,
        offset: int | None = None,
        prompts: bool = False,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """This endpoint's graded answers, filterable and paged.

        ``job`` limits them to one job and marks the row its figures count
        (``counted``). ``prompts`` adds the prompts sent to the model and judges
        plus the retrieved chunks; use it with ``qa_id``.
        """
        return await handler.list_results(
            tenant,
            slug,
            {
                "verdict": verdict,
                "qa_id": qa_id,
                "model": model,
                "job": job,
                "limit": limit,
                "offset": offset,
                # Empty is dropped by the client; `False` would be sent as "False".
                "prompts": "true" if prompts else "",
            },
        )

    @router.post("/endpoints/{slug}/console/results/{result_id}/verdict")
    async def override_verdict(
        slug: str,
        result_id: str,
        body: dict,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """Add a manual verdict; earlier verdicts are kept."""
        return await handler.override_verdict(tenant, slug, result_id, body)

    @router.delete(
        "/endpoints/{slug}/console/results/{result_id}/verdict",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def withdraw_verdict(
        slug: str,
        result_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> None:
        """Remove the manual verdict; the judges' verdict applies again."""
        await handler.withdraw_verdict(tenant, slug, result_id)

    # --- benchmark results ---------------------------------------------------

    @router.get("/endpoints/{slug}/report/runs")
    async def list_report_runs(
        slug: str,
        date_from: str = Query(default="", alias="from"),
        date_to: str = Query(default="", alias="to"),
        limit: int | None = None,
        offset: int | None = None,
        show_combined_members: bool = False,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """Runs in progress, and finished runs paged. Runs a combined run holds
        are left out unless ``show_combined_members``."""
        query: dict = {
            "from": date_from,
            "to": date_to,
            "limit": limit,
            "offset": offset,
        }
        if show_combined_members:
            query["show_combined_members"] = "true"
        return await handler.list_report_runs(tenant, slug, query)

    @router.post("/endpoints/{slug}/report/combined/check")
    async def check_combined(
        slug: str,
        body: CombineRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """Whether runs combine: ``{ok, members, settings_hash, differences,
        repeated_questions}``."""
        return await handler.check_combined(
            tenant, slug, body.model_dump(exclude_none=True)
        )

    @router.post(
        "/endpoints/{slug}/report/combined",
        status_code=status.HTTP_201_CREATED,
        response_model=None,
        responses={422: {"description": "Fewer than two runs, or runs that differ"}},
    )
    async def create_combined(
        slug: str,
        body: CombineRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict | JSONResponse:
        """Combine runs into a new combined run; the reply is its runs-list
        item. Runs that differ are the benchmark's 422, ``{"detail",
        "differences"}``."""
        return await _or_refusal(
            handler.create_combined(tenant, slug, body.model_dump(exclude_none=True))
        )

    @router.post(
        "/endpoints/{slug}/report/combined/{job_id}/members",
        response_model=None,
        responses={422: {"description": "Not a combined run, or runs that differ"}},
    )
    async def add_combined_members(
        slug: str,
        job_id: str,
        body: CombineMembersRequest,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict | JSONResponse:
        """Add runs to a combined run; the reply is its runs-list item."""
        return await _or_refusal(
            handler.add_combined_members(tenant, slug, job_id, body.model_dump())
        )

    @router.get("/endpoints/{slug}/report/retrieval-history")
    async def get_retrieval_history(
        slug: str,
        request: Request,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """The endpoint's search quality, one point per run that measured it
        (``retrieval_eval``), oldest first. Query passed through."""
        return await handler.get_retrieval_history(
            tenant, slug, dict(request.query_params)
        )

    @router.get("/endpoints/{slug}/report/runs/{job_id}")
    async def get_report_run(
        slug: str,
        job_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """One run's report, without per-question rows."""
        return await handler.get_report_run(tenant, slug, job_id)

    @router.delete(
        "/endpoints/{slug}/report/runs/{job_id}",
        status_code=status.HTTP_204_NO_CONTENT,
    )
    async def delete_report_run(
        slug: str,
        job_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> None:
        """Delete a finished run and its answers; questions stay. 409 while
        running. A combined run goes alone; its runs stay."""
        await handler.delete_report_run(tenant, slug, job_id)

    @router.get("/endpoints/{slug}/report/runs/{job_id}/questions")
    async def list_run_questions(
        slug: str,
        job_id: str,
        request: Request,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """One run's questions for one model, paged. Query passed through."""
        return await handler.list_run_questions(
            tenant, slug, job_id, dict(request.query_params)
        )

    @router.get("/endpoints/{slug}/report/runs/{job_id}/generated")
    async def list_run_generated(
        slug: str,
        job_id: str,
        request: Request,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """The questions the run wrote with their writer and entity-check calls,
        paged, and its build per kind. Query passed through (``generator``,
        ``status``, ``limit``, ``offset``)."""
        return await handler.list_run_part(
            tenant, slug, job_id, "generated", dict(request.query_params)
        )

    @router.get("/endpoints/{slug}/report/runs/{job_id}/filter")
    async def list_run_filter(
        slug: str,
        job_id: str,
        request: Request,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """The run's filter decisions, paged; ``limit=0`` with a ``generator``
        gives all of that kind. Query passed through (``generator``, ``stage``,
        ``outcome``, ``limit``, ``offset``)."""
        return await handler.list_run_part(
            tenant, slug, job_id, "filter", dict(request.query_params)
        )

    @router.get("/endpoints/{slug}/report/runs/{job_id}/writing")
    async def list_run_writing(
        slug: str,
        job_id: str,
        request: Request,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """The run's writer calls that dropped drafts or failed, paged. Query
        passed through (``generator``, ``limit``, ``offset``)."""
        return await handler.list_run_part(
            tenant, slug, job_id, "writing", dict(request.query_params)
        )

    @router.get("/endpoints/{slug}/report/runs/{job_id}/pairs")
    async def list_run_pairs(
        slug: str,
        job_id: str,
        ids: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """Questions of the target by id (comma-separated), with their meta and
        calls, whichever job wrote them."""
        return await handler.list_run_part(tenant, slug, job_id, "pairs", {"ids": ids})

    @router.get("/endpoints/{slug}/report/runs/{job_id}/pairs/{qa_id}")
    async def get_run_pair(
        slug: str,
        job_id: str,
        qa_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """One question of the target with its meta and calls, read from a run."""
        return await handler.get_run_pair(tenant, slug, job_id, qa_id)

    @router.get("/endpoints/{slug}/report/runs/{job_id}/questions/{qa_id}")
    async def get_run_question(
        slug: str,
        job_id: str,
        qa_id: str,
        request: Request,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """One question of a run in full. Query passed through (``model``)."""
        return await handler.get_run_question(
            tenant, slug, job_id, qa_id, dict(request.query_params)
        )

    @router.get("/endpoints/{slug}/report/runs/{job_id}/questions/{qa_id}/fragments")
    async def get_run_question_fragments(
        slug: str,
        job_id: str,
        qa_id: str,
        request: Request,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> list:
        """The passages sent with the with-data answer."""
        return await handler.get_run_question_fragments(
            tenant, slug, job_id, qa_id, dict(request.query_params)
        )

    @router.get("/endpoints/{slug}/report/runs/{job_id}/summary.docx")
    async def download_run_summary(
        slug: str,
        job_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> Response:
        """The run's summary document (.docx)."""
        content, headers = await handler.download_run_summary(tenant, slug, job_id)
        return Response(content=content, **_file_meta(headers, DOCX))

    @router.get("/endpoints/{slug}/report/runs/{job_id}/export.xlsx")
    async def stream_run_export(
        slug: str,
        job_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> StreamingResponse:
        """The run's Excel export, streamed."""
        body, headers = await handler.stream_run_export(tenant, slug, job_id)
        return StreamingResponse(body, **_file_meta(headers, XLSX))

    # --- test sets of this endpoint's questions ----------------------------

    @router.get("/endpoints/{slug}/test-sets")
    async def list_test_sets(
        slug: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> list[dict]:
        """Test sets taken from this endpoint's questions."""
        return await handler.list_test_sets(tenant, slug)

    @router.get("/endpoints/{slug}/test-sets/{set_id}")
    async def get_test_set(
        slug: str,
        set_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """One test set with its items and their gold."""
        return await handler.get_test_set(tenant, slug, set_id)

    @router.post("/endpoints/{slug}/test-sets", status_code=status.HTTP_201_CREATED)
    async def create_test_set(
        slug: str,
        body: dict,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> dict:
        """Freeze this endpoint's questions into a test set: ``{name, jobs,
        statuses, kinds, created_from, created_to, exclude, derive_evidence,
        version, corpus, notes}``; 409 when the name and version exist."""
        return await handler.create_test_set(tenant, slug, body)

    @router.delete(
        "/endpoints/{slug}/test-sets/{set_id}", status_code=status.HTTP_204_NO_CONTENT
    )
    async def delete_test_set(
        slug: str,
        set_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> None:
        """Delete a test set; 409 while something refers to it."""
        await handler.delete_test_set(tenant, slug, set_id)

    @router.get("/endpoints/{slug}/jobs", response_model=list[JobResponse])
    async def list_jobs(
        slug: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> list[JobResponse]:
        """Runs of this endpoint, newest first."""
        return await handler.list_jobs(tenant, slug)

    @router.post("/endpoints/{slug}/jobs/{job_id}/cancel", response_model=JobResponse)
    async def cancel_run(
        slug: str,
        job_id: str,
        tenant: Tenant = Depends(get_tenant_dependency),
        handler: BenchmarkHandler = Depends(get_handler),
    ) -> JobResponse:
        """Cancel a run after its current question; results so far are kept."""
        return await handler.cancel_run(tenant, slug, job_id)

    return router
