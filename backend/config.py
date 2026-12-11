"""Central configuration for the Queryable Chatbot backend.

All secrets are read from the server-side environment (``.env`` in the
project root). Nothing in this module is ever sent to the browser.
"""

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _bool(name, default=False):
    value = os.getenv(name)
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _float(name, default):
    try:
        return float(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _list(name, default=""):
    raw = os.getenv(name, default) or ""
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass(frozen=True)
class Settings:
    # MongoDB
    mongodb_uri: str = os.getenv("MONGODB_URI", "mongodb://localhost:27017")
    # Optional second connection for everything the chatbot reads (query
    # tool, schema discovery). Point it at a MongoDB user with only the
    # built-in ``read`` role so "read-only" is enforced by the database too,
    # not just by the query validator. Empty = reuse MONGODB_URI.
    mongodb_readonly_uri: str = os.getenv("MONGODB_READONLY_URI", "")
    mongodb_db: str = os.getenv("MONGODB_DB", "queryable_chatbot")
    # Collections the chatbot may query. Empty means "every business
    # collection", which still excludes the internal app_* collections.
    queryable_collections: list = field(
        default_factory=lambda: _list("QUERYABLE_COLLECTIONS")
    )
    mongo_max_time_ms: int = _int("MONGO_MAX_TIME_MS", 5000)
    max_result_rows: int = _int("MAX_RESULT_ROWS", 200)

    # LLM providers
    openrouter_api_key: str = os.getenv("OPENROUTER_API_KEY", "")
    openrouter_base_url: str = os.getenv(
        "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"
    )
    agent_model: str = os.getenv("AGENT_MODEL", "google/gemini-3.5-flash")

    # OpenUI generation: "openrouter" (default) or "thesys" (OpenUI Gateway)
    openui_provider: str = os.getenv("OPENUI_PROVIDER", "openrouter").lower()
    openui_model: str = os.getenv("OPENUI_MODEL", "google/gemini-3.5-flash")
    openui_model_options: list = field(
        default_factory=lambda: _list(
            "OPENUI_MODEL_OPTIONS",
            "google/gemini-3.5-flash,openai/gpt-4.1-mini,anthropic/claude-sonnet-4.5",
        )
    )
    thesys_api_key: str = os.getenv("THESYS_API_KEY", "")
    thesys_base_url: str = os.getenv(
        "THESYS_BASE_URL", "https://api.thesys.dev/v1/embed"
    )
    thesys_model: str = os.getenv("THESYS_MODEL", "openai/gpt-5")
    llm_timeout_seconds: float = _float("LLM_TIMEOUT_SECONDS", 60)
    # Hard caps on generated tokens, so a runaway answer stops being billed.
    # (OpenUI answers are also cut at 60 000 characters, about 15 000 tokens.)
    answer_max_tokens: int = _int("ANSWER_MAX_TOKENS", 16000)
    query_max_tokens: int = _int("QUERY_MAX_TOKENS", 2000)
    # Fast mode: skip the model's hidden "thinking" pass. Measured on query
    # generation with gemini-2.5-flash (interleaved runs): median 4.8 s
    # instead of 8.9 s, same output. OpenRouter's provider "sort: latency"
    # was measured too and made things slower, so it is not used.
    llm_fast_mode: bool = _bool("LLM_FAST_MODE", True)
    # Newer models (gemini-3.x) reject "reasoning off" with a 400, so fast
    # mode asks for low reasoning effort instead of none.
    llm_reasoning_effort: str = os.getenv("LLM_REASONING_EFFORT", "low")
    # Tried in order by OpenRouter when the chosen model fails or is retired
    # (google/gemini-2.5-flash was removed in 2026 and broke every query).
    llm_fallback_models: list = field(default_factory=lambda: _list("LLM_FALLBACK_MODELS", "openai/gpt-4.1-mini"))

    # JEV routing
    jev_enabled: bool = _bool("JEV_ENABLED", True)
    jev_model: str = os.getenv("JEV_MODEL", "typesafe/jev-1.13")
    jev_timeout_seconds: float = _float("JEV_TIMEOUT_SECONDS", 8)
    jev_min_confidence: float = _float("JEV_MIN_CONFIDENCE", 0.6)

    # Authentication: sign-in, sessions and accounts are handled by the Better
    # Auth service (auth-service/). The backend asks it who a session cookie
    # belongs to, authenticated with AUTH_INTERNAL_SECRET.
    auth_service_url: str = os.getenv("AUTH_SERVICE_URL", "http://127.0.0.1:4000").rstrip("/")
    auth_internal_secret: str = os.getenv("AUTH_INTERNAL_SECRET", "")
    # How long a verified Better Auth session is trusted before asking again.
    auth_session_cache_seconds: int = _int("AUTH_SESSION_CACHE_SECONDS", 10)

    # Environment: "production" turns on the fresh-deployment safety checks.
    app_env: str = os.getenv("APP_ENV", "development").strip().lower()
    # Create the demo projects for the bundled sample datasets at startup.
    # Off by default: a fresh deployment starts with an empty library.
    seed_sample_projects: bool = _bool("SEED_SAMPLE_PROJECTS", False)

    # Interactive /docs and /openapi.json; keep off in production.
    expose_api_docs: bool = _bool("EXPOSE_API_DOCS", False)
    # Chat and /ask requests per user per minute (protects LLM spend).
    chat_requests_per_minute: int = _int("CHAT_REQUESTS_PER_MINUTE", 20)

    # Plans and API keys (Settings page). Billing is simulated: no payment
    # processor is connected, so switching plan only changes the limits.
    plan_limits_enforced: bool = _bool("PLAN_LIMITS_ENFORCED", True)
    # Billing is simulated, so users may not pick their own plan unless this
    # is switched on (demo only). Admins assign plans in the Admin console.
    self_service_plans: bool = _bool("SELF_SERVICE_PLANS", False)
    default_plan: str = os.getenv("DEFAULT_PLAN", "free").lower()

    # Guardrails
    max_question_chars: int = _int("MAX_QUESTION_CHARS", 2000)
    redact_pii: bool = _bool("REDACT_PII", True)

    # External web research lane (backend/web_research.py). Never receives
    # internal data; only the user's question goes to the search provider.
    web_research_enabled: bool = _bool("WEB_RESEARCH_ENABLED", True)
    # auto | tavily | brave | duckduckgo ("auto" = first configured, DuckDuckGo needs no key)
    web_search_provider: str = os.getenv("WEB_SEARCH_PROVIDER", "auto").lower()
    tavily_api_key: str = os.getenv("TAVILY_API_KEY", "")
    brave_search_api_key: str = os.getenv("BRAVE_SEARCH_API_KEY", "")
    web_max_sources: int = _int("WEB_MAX_SOURCES", 6)
    web_pages_to_read: int = _int("WEB_PAGES_TO_READ", 3)
    web_fetch_timeout_seconds: float = _float("WEB_FETCH_TIMEOUT_SECONDS", 8.0)
    web_cache_seconds: int = _int("WEB_CACHE_SECONDS", 900)

    # KPI monitors (backend/monitors.py): background check interval, 0 = only on demand
    monitor_interval_minutes: int = _int("MONITOR_INTERVAL_MINUTES", 60)

    # Optional services
    graphiti_enabled: bool = _bool("GRAPHITI_ENABLED", False)
    neo4j_password: str = os.getenv("NEO4J_PASSWORD", "")
    langfuse_public_key: str = os.getenv("LANGFUSE_PUBLIC_KEY", "")
    langfuse_secret_key: str = os.getenv("LANGFUSE_SECRET_KEY", "")
    langfuse_host: str = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com")

    frontend_url: str = os.getenv("FRONTEND_URL", "http://localhost:3000")


settings = Settings()


def openrouter_speed_options():
    """Extra OpenRouter request fields for LLM_FAST_MODE (empty when off)."""

    if not settings.llm_fast_mode:
        return {}
    return {"reasoning": {"effort": settings.llm_reasoning_effort}}


def openrouter_routing(model):
    """OpenRouter model fallbacks: try model first, then LLM_FALLBACK_MODELS."""

    chain = [model] + [m for m in settings.llm_fallback_models if m and m != model]
    return {"models": chain[:3]} if len(chain) > 1 else {}



# Collections that belong to the application itself. They are never exposed
# to schema discovery, query generation or the query validator.
INTERNAL_COLLECTIONS = frozenset(
    {"app_users", "app_sessions", "chat_threads", "audit_log", "app_api_keys", "app_usage", "app_feedback",
     "app_artifacts", "app_datasets", "app_dataset_edits", "app_projects", "app_catalog_meta", "agent_query_log",
     "security_log", "app_dataset_versions", "app_monitors", "app_saved_questions",
     "app_query_events", "app_import_jobs", "app_dataset_files.files", "app_dataset_files.chunks"}
)


# Database names that belong to development, tests or MongoDB itself. A
# production deployment must use its own fresh database.
NON_PRODUCTION_DATABASES = {"queryable_chatbot", "queryable_chatbot_test", "test", "admin", "local", "config"}


def production_problems(config=None):
    """Settings that are unsafe for APP_ENV=production (empty list = fine)."""

    config = config or settings
    if config.app_env != "production":
        return []
    problems = []
    if len(config.auth_internal_secret) < 32:
        problems.append("AUTH_INTERNAL_SECRET must be set to 32+ random characters.")
    if config.mongodb_db in NON_PRODUCTION_DATABASES:
        problems.append(f"MONGODB_DB '{config.mongodb_db}' is a development/test database; use a fresh one.")
    if config.seed_sample_projects:
        problems.append("SEED_SAMPLE_PROJECTS must be false (the library starts empty).")
    return problems

