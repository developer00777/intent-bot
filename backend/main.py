import asyncio
import contextvars
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel
from pymongo.errors import PyMongoError

from backend import a2a, account, admin, admin_analytics, agent_api, agent_playground, agents, artifacts, auth, data_catalog, explorer, feedback, opportunities, projects, threads
from backend import audit, permissions
from backend.auth import require_user
from backend.chat_service import ChatRun, model_options, with_heartbeat
from backend.config import production_problems, settings
from backend.db import ping, project_scope
from backend.guardrails import GuardrailViolation, check_question
from backend import dashboard, insights, project_lab
from backend import ai_briefing, auto_insights, datacard_extras, mcp_connections, mcp_oauth, monitors, semantic_mapping, suggestions, web_research, zoom_meetings
from backend.langchain_agent import run_langchain_agent
from backend.jev_router import route_question
from backend.observability import logger, metrics_snapshot
from backend.openui_engine import ASSET_DIR
from backend.openui_validator import status as validator_status
from backend.openui_validator import validate as validate_openui


@asynccontextmanager
async def lifespan(app):
    problems = production_problems()
    if problems:
        # Fail fast: a misconfigured production server must not start serving.
        raise RuntimeError("Unsafe production settings: " + " ".join(problems))
    startup()
    monitor_task = asyncio.create_task(monitors.background_loop())
    yield
    monitor_task.cancel()
    executor.shutdown(wait=False, cancel_futures=True)


# Interactive API docs are off unless EXPOSE_API_DOCS=true (local development).
_docs = settings.expose_api_docs
app = FastAPI(title="Queryable Chatbot API", lifespan=lifespan,
              docs_url="/docs" if _docs else None, redoc_url="/redoc" if _docs else None,
              openapi_url="/openapi.json" if _docs else None)

app.include_router(auth.session_router)
app.include_router(threads.router)
app.include_router(account.router)
app.include_router(feedback.router)
app.include_router(artifacts.router)
app.include_router(admin.router)
app.include_router(admin_analytics.router)
app.include_router(agents.router)
app.include_router(data_catalog.router)
app.include_router(explorer.router)
app.include_router(projects.router)
app.include_router(projects.meta_router)
app.include_router(opportunities.router)
app.include_router(agent_api.router)
app.include_router(agent_api.admin_router)
app.include_router(a2a.router)
app.include_router(agent_playground.router)
app.include_router(monitors.router)
app.include_router(suggestions.router)
app.include_router(semantic_mapping.router)
app.include_router(datacard_extras.router)
app.include_router(mcp_oauth.router)
app.include_router(zoom_meetings.router)
app.include_router(mcp_connections.router)

executor = ThreadPoolExecutor(max_workers=4)


# --------------------------------------------------
# Startup and request protection
# --------------------------------------------------

def startup():
    try:
        auth.ensure_indexes()
        audit.ensure_indexes()
        admin_analytics.ensure_indexes()
        threads.ensure_indexes()
        account.ensure_indexes()
        feedback.ensure_indexes()
        artifacts.ensure_indexes()
        data_catalog.ensure_indexes()
        explorer.ensure_indexes()
        projects.ensure_indexes()
        agent_api.ensure_indexes()
        monitors.ensure_indexes()
        zoom_meetings.ensure_indexes()
        mcp_connections.ensure_indexes()
        mcp_oauth.ensure_indexes()
        # Demo projects for the bundled sample datasets: off unless asked for,
        # so a fresh deployment starts with an empty library.
        created = projects.bootstrap_defaults() if settings.seed_sample_projects else 0
        if created:
            logger.info("Created %s default project(s) for the sample data", created)
    except Exception as error:  # MongoDB down: the API still starts
        logger.warning("MongoDB index setup skipped: %s", error)

    # Start the official OpenUI validator now instead of on the first answer.
    threading.Thread(
        target=validate_openui, args=("root = Card([])",), daemon=True
    ).start()

    # Datasets imported before blank header cells were named (fields "column_2",
    # "column_3"...): read their kept original again, in the background.
    def _repair_headers():
        try:
            data_catalog.repair_generic_columns()
        except Exception as error:  # noqa: BLE001 - never blocks the start-up
            logger.warning("Header repair skipped: %s", error)

    threading.Thread(target=_repair_headers, daemon=True).start()

    missing = [
        name for name, value in (
            ("OPENROUTER_API_KEY", settings.openrouter_api_key),
        ) if not value
    ]
    if missing:
        logger.warning("Missing configuration: %s", ", ".join(missing))
    if len(settings.auth_internal_secret) < 32:
        logger.warning("AUTH_INTERNAL_SECRET is missing or short: nobody can sign in until it matches the auth service.")


def _allowed_origins():
    origins = {settings.frontend_url.rstrip("/")}
    parsed = urlparse(settings.frontend_url)
    if parsed.hostname == "localhost":
        origins.add(settings.frontend_url.replace("localhost", "127.0.0.1").rstrip("/"))
    elif parsed.hostname == "127.0.0.1":
        origins.add(settings.frontend_url.replace("127.0.0.1", "localhost").rstrip("/"))
    return origins


@app.middleware("http")
async def reject_cross_site_writes(request: Request, call_next):
    """CSRF protection: state-changing calls must come from the app.

    Covers the JSON API (``/api/...``) and the root-level ``/ask`` and
    ``/a2a`` endpoints, which also accept the session cookie. Calls with no
    Origin header (scripts, other agents using an API key) are not browser
    cross-site requests and pass.
    """

    path = request.url.path
    protected = path.startswith(("/api/", "/ask/", "/a2a/")) or path in {"/ask", "/a2a"}
    if request.method in {"POST", "PUT", "PATCH", "DELETE"} and protected:
        origin = request.headers.get("origin")
        if origin and origin.rstrip("/") not in _allowed_origins():
            return JSONResponse(
                {"detail": {"code": "forbidden_origin", "message": "Cross-site request blocked."}},
                status_code=403,
            )
    return await call_next(request)


@app.middleware("http")
async def audit_request_context(request: Request, call_next):
    """Give audit events written during this request its address and user agent."""

    token = audit.set_request(audit.new_request_context(request))
    try:
        return await call_next(request)
    finally:
        audit.reset_request(token)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """API responses must never be cached or framed, wherever they are served from."""

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    if request.url.path.startswith("/api/"):
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    detail = exc.detail
    if not isinstance(detail, dict):
        detail = {"code": "error", "message": str(detail)}
    # OpenUI's error helpers read `error.message`.
    return JSONResponse({"detail": detail, "error": detail}, status_code=exc.status_code)


@app.exception_handler(PyMongoError)
async def database_error(request: Request, exc: PyMongoError):
    """MongoDB down or unreachable: a clear 503 instead of a 500 traceback."""

    # The connection string can contain credentials: never put it in a response.
    logger.warning("MongoDB error on %s: %s", request.url.path, type(exc).__name__)
    detail = {
        "code": "database_unavailable",
        "message": "The database is not reachable right now. Please try again shortly.",
    }
    return JSONResponse({"detail": detail, "error": detail}, status_code=503)


# --------------------------------------------------
# Public endpoints
# --------------------------------------------------

@app.get("/")
def home():
    return RedirectResponse(settings.frontend_url)


@app.get("/api/livez")
def livez():
    """Liveness probe: the process is up and serving requests."""

    return {"status": "ok"}


@app.get("/api/readyz")
def readyz():
    """Readiness probe: MongoDB answers and an LLM key is configured."""

    try:
        mongodb_ok = ping()
    except Exception:  # noqa: BLE001
        mongodb_ok = False
    ready = mongodb_ok and bool(settings.openrouter_api_key)
    # Public probe: no configuration details (admins see them in the Admin console).
    return JSONResponse({"status": "ready" if ready else "not_ready"}, status_code=200 if ready else 503)


@app.get("/api/health")
def health():
    try:
        mongodb = "ok" if ping() else "unavailable"
    except Exception:  # noqa: BLE001
        mongodb = "unavailable"

    # Public: the login page only needs to know whether MongoDB answers.
    # Providers, integrations and validator state are not disclosed here.
    return {"status": "ok", "mongodb": mongodb}


@app.get("/api/health/details")
def health_details(user=Depends(permissions.require("system:read", session_only=True))):
    """Configuration overview for administrators (not public)."""

    return {
        **health(),
        "openrouter_configured": bool(settings.openrouter_api_key),
        "openui_provider": settings.openui_provider,
        "thesys_configured": bool(settings.thesys_api_key),
        "openui_assets": (ASSET_DIR / "system_prompt.txt").exists(),
        "openui_validator": validator_status(),
        "jev_enabled": settings.jev_enabled,
        "graphiti_enabled": settings.graphiti_enabled,
        "langfuse_enabled": bool(settings.langfuse_public_key and settings.langfuse_secret_key),
    }


# --------------------------------------------------
# Per-user request rate limit for the LLM endpoints
# --------------------------------------------------

_recent_requests = {}
_recent_lock = threading.Lock()


def check_rate_limit(user):
    """At most CHAT_REQUESTS_PER_MINUTE chat/ask requests per user per minute."""

    limit = settings.chat_requests_per_minute
    if limit <= 0:
        return
    now = time.monotonic()
    with _recent_lock:
        recent = [stamp for stamp in _recent_requests.get(user["username"], []) if now - stamp < 60]
        if len(recent) >= limit:
            _recent_requests[user["username"]] = recent
            retry = max(1, int(60 - (now - recent[0])))
            raise HTTPException(
                status_code=429,
                detail={"code": "rate_limited",
                        "message": f"Too many questions in a short time. Try again in {retry} seconds."},
                headers={"Retry-After": str(retry)},
            )
        recent.append(now)
        _recent_requests[user["username"]] = recent


agent_api.rate_limit = check_rate_limit


def trusted_messages(client_messages, stored_thread):
    """Conversation history the server can vouch for.

    The browser resends the whole conversation on every turn. Earlier turns
    are taken from the stored thread (matched by message id) so a client
    cannot forge "assistant" or earlier "user" turns to steer the model;
    only the new, final user message comes from the request.
    """

    known = {
        message["id"]: message
        for message in ((stored_thread or {}).get("messages") or [])
        if isinstance(message, dict) and message.get("id")
    }
    history = [
        known[message["id"]]
        for message in client_messages[:-1]
        if isinstance(message, dict) and message.get("id") in known
    ]
    return history + [client_messages[-1]]


# --------------------------------------------------
# Authenticated endpoints
# --------------------------------------------------

@app.get("/api/models")
def models(user=Depends(require_user)):
    return {"default": settings.openui_model, "models": model_options(user)}


@app.get("/api/metrics")
def metrics(user=Depends(permissions.require("system:read", session_only=True))):
    return metrics_snapshot()


def _data_call(function, *args, **kwargs):
    try:
        return function(*args, **kwargs)
    except ValueError as error:
        raise HTTPException(status_code=400, detail={"code": "bad_request", "message": str(error)})
    except Exception as error:  # noqa: BLE001 - MongoDB unavailable
        logger.warning("data endpoint failed: %s", error)
        raise HTTPException(status_code=503, detail={"code": "database_unavailable",
                                                     "message": "The database is not reachable right now."})


# The collection each fixed dashboard reads; the user must be allowed to read it.
async def _scoped(user, project, function, *args):
    """Run a data helper limited to what this user may read (and the chosen project).

    asyncio.to_thread copies the current context, so the scope set here is
    the one every schema read inside ``function`` sees.
    """

    allowed = await asyncio.to_thread(projects.allowed_collections, user, project or None)
    with project_scope(allowed):
        return await asyncio.to_thread(_data_call, function, *args)


@app.get("/api/analytics/project-lab")
async def analytics_project_lab(project: str | None = None, user=Depends(permissions.require("analytics:read"))):
    """Animated analytics for any project's company data (VAF samples and uploads)."""

    return await _scoped(user, project, project_lab.lab)


@app.get("/api/analytics/dataset-lab")
async def analytics_dataset_lab(collection: str, project: str | None = None, user=Depends(permissions.require("analytics:read"))):
    """Animated deep dive into one dataset (any kind: companies, employees, orders)."""

    return await _scoped(user, project, project_lab.dataset_lab, collection)


@app.get("/api/insights/auto")
async def automatic_insights(collection: str, project: str | None = None, views: bool = False,
                             user=Depends(permissions.require("analytics:read"))):
    """Ranked insights discovered from every record of one dataset the user may read.

    ``views=1`` adds the descriptive cards (one per kind, new chart types);
    clients that do not ask get only the pattern insights, as before.
    """

    allowed = await asyncio.to_thread(projects.allowed_collections, user, project or None)
    if collection not in allowed:
        raise HTTPException(status_code=404, detail={"code": "not_available",
                                                     "message": "This dataset is not available to you."})
    with project_scope(allowed):
        return await asyncio.to_thread(_data_call, auto_insights.analyze, collection, descriptive=views)


@app.get("/api/analytics/chart-source")
async def chart_source(collection: str, columns: str = "", project: str | None = None,
                       user=Depends(permissions.require("analytics:read"))):
    """The real records behind one chart (charted columns only, with original file rows)."""

    from backend import chart_explain

    allowed = await asyncio.to_thread(projects.allowed_collections, user, project or None)
    if collection not in allowed:
        raise HTTPException(status_code=404, detail={"code": "not_available",
                                                     "message": "This dataset is not available to you."})
    cols = [c.strip() for c in columns.split(",") if c.strip()]
    with project_scope(allowed):
        return await asyncio.to_thread(_data_call, chart_explain.chart_source, collection, cols)


def _briefing_for(collection, view):
    """Findings of one page (insights or lab analytics) turned into an AI briefing."""

    from backend.dashboard import _label_of

    if view == "lab":
        result = project_lab.dataset_lab(collection)
        findings, rows = result.get("analytics") or [], None
        if result.get("kpis"):
            rows = int(result["kpis"][0]["value"])
    else:
        result = auto_insights.analyze(collection)
        findings, rows = result["insights"], result["rows_analyzed"]
    return ai_briefing.briefing(_label_of(collection), findings, rows)


@app.get("/api/insights/briefing")
async def insights_briefing(collection: str, project: str | None = None, view: str = "insights",
                            user=Depends(permissions.require("analytics:read"))):
    """A short AI summary of the computed findings; the model never sees a record."""

    allowed = await asyncio.to_thread(projects.allowed_collections, user, project or None)
    if collection not in allowed:
        raise HTTPException(status_code=404, detail={"code": "not_available",
                                                     "message": "This dataset is not available to you."})
    if settings.openrouter_api_key:
        check_rate_limit(user)  # the AI call costs money; the computed fallback does not
    with project_scope(allowed):
        return await asyncio.to_thread(_data_call, _briefing_for, collection, "lab" if view == "lab" else "insights")


@app.get("/api/research/status")
async def research_status(user=Depends(require_user)):
    """Whether the external web research lane is available (no secrets)."""

    return web_research.status()


@app.post("/api/research")
async def research(request: Request, user=Depends(permissions.require("chat:create"))):
    """External web research on its own: cited findings, never internal data."""

    check_rate_limit(user)
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        body = {}
    question = str((body or {}).get("question") or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail={"code": "bad_request", "message": "question is required."})
    try:
        question = check_question(question)
        return await asyncio.to_thread(web_research.research, question)
    except GuardrailViolation as violation:
        raise HTTPException(status_code=400, detail={"code": violation.code, "message": violation.message})
    except web_research.ResearchBlocked as blocked:
        raise HTTPException(status_code=400, detail={"code": "pii_blocked", "message": str(blocked)})
    except web_research.ResearchUnavailable as unavailable:
        raise HTTPException(status_code=503, detail={"code": "research_unavailable", "message": str(unavailable)})


@app.get("/api/dashboard")
async def project_dashboard(project: str | None = None, collection: str | None = None, user=Depends(permissions.require("analytics:read"))):
    """Auto-built dashboard (KPIs + charts) for a project or one of its datasets."""

    return await _scoped(user, project, dashboard.build, collection)


@app.get("/api/geo/datasets")
async def geo_datasets(project: str | None = None, user=Depends(permissions.require("analytics:read"))):
    return {"datasets": await _scoped(user, project, insights.geo_datasets)}


@app.get("/api/geo/explore")
async def geo_explore(collection: str, place_field: str, value_field: str | None = None,
                      op: str = "count", project: str | None = None, user=Depends(permissions.require("analytics:read"))):
    payload = await _scoped(user, project, insights.geo_explore, collection, place_field, value_field, op)
    return payload or {"places": [], "insights": [], "continents": []}


@app.post("/api/chat")
async def chat(request: Request, user=Depends(permissions.require("chat:create"))):
    """OpenUI chat endpoint (AG-UI RunAgentInput in, AG-UI SSE out)."""

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=400, detail={"code": "bad_request", "message": "Invalid JSON body."})

    messages = body.get("messages")
    thread_id = body.get("threadId")

    if not isinstance(messages, list) or not messages or not isinstance(messages[-1], dict):
        raise HTTPException(status_code=400, detail={"code": "bad_request", "message": "messages must be a non-empty list."})
    if messages[-1].get("role") != "user":
        raise HTTPException(status_code=400, detail={"code": "bad_request", "message": "The last message must be from the user."})

    check_rate_limit(user)

    stored = await asyncio.to_thread(threads.get_owned, thread_id, user["username"]) if thread_id else None
    messages = trusted_messages(messages, stored)

    # Project scope: only the user's authorised datasets in active projects,
    # narrowed to the selected project when there is one. Checked before the
    # stream starts so a disabled or forbidden project is a clear 4xx.
    project = body.get("project") or None
    if project is not None and not isinstance(project, str):
        raise HTTPException(status_code=400, detail={"code": "bad_request", "message": "project must be a string."})
    scope = await asyncio.to_thread(projects.allowed_collections, user, project)

    run = ChatRun(user, thread_id, messages, body.get("model"), project=project, scope=scope)

    return StreamingResponse(
        with_heartbeat(run.events()),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
    )


class QuestionRequest(BaseModel):
    question: str
    project: str | None = None


@app.post("/ask")
@app.post("/api/ask")  # same endpoint, reachable through the frontend's /api proxy
async def ask_question(request: QuestionRequest, user=Depends(permissions.require("chat:create"))):
    """Plain-text answer endpoint kept for scripts and the evaluation runner."""

    start_time = time.perf_counter()
    check_rate_limit(user)
    try:
        question = check_question(request.question)
    except GuardrailViolation as violation:
        raise HTTPException(status_code=400, detail={"code": violation.code, "message": violation.message})

    try:
        await asyncio.to_thread(account.count_message, user)
    except account.QuotaExceeded as limit:
        raise HTTPException(status_code=429, detail={"code": "quota_exceeded", "message": limit.message})

    loop = asyncio.get_running_loop()
    allowed = await asyncio.to_thread(projects.allowed_collections, user, request.project)

    try:
        # run_in_executor does not carry context variables: run inside a copied context.
        with project_scope(allowed):
            context = contextvars.copy_context()
        answer = await loop.run_in_executor(executor, context.run, run_langchain_agent, question)
    except Exception:
        logger.exception("/ask failed after %.2fs", time.perf_counter() - start_time)
        raise

    logger.info("/ask answered in %.2fs", time.perf_counter() - start_time)
    return {"answer": answer}
