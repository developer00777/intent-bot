"""Chat orchestration for the OpenUI frontend.

One request flows through:

    guardrails -> Jev routing (LangChain classifier as fallback)
      -> database: LangChain query generation -> validator -> MongoDB tool
      -> general:  configured LLM (optional Graphiti context)
    -> OpenUI Lang generation -> line sanitizer -> grounding check
    -> AG-UI server-sent events -> OpenUI renderer in the browser

Events follow the AG-UI protocol consumed by ``agUIAdapter`` in
``@openuidev/react-headless``. Routing and the MongoDB query are emitted as
tool calls so the OpenUI interface shows them in its tool timeline.
"""

import asyncio
import json
import re
import time
import uuid

from backend import account, artifacts, lane_planner, langchain_agent, opportunities, provenance, report_artifact, result_summary, value_check, web_research
from backend.analytics import answer_analysis
from backend.config import settings
from backend.db import reset_scope, set_scope
from backend.geo import build_geo_payload
from backend.guardrails import GuardrailViolation, check_question
from backend.insights import result_insights
from backend.jev_router import interpret_route, route_question
from backend import permissions
from backend.observability import finish_trace, logger, record_span, start_trace
from backend.query_repair import normalize_query
from backend.openui_validator import validate as validate_openui
from backend.openui_engine import (
    LineSanitizer,
    OpenUIUnavailable,
    data_messages,
    fallback_data_ui,
    fallback_message_ui,
    general_messages,
    grounding_issues,
    opportunity_messages,
    repair_messages,
    stream_openui,
    web_research_ui,
    wrap_prose,
)
from backend.schema_discovery import get_schema
from backend.threads import message_text, save_messages

def model_options(user=None):
    """Models the user may pick in the OpenUI ModelSwitcher (OpenRouter ids).

    Free-plan users get the default model only, so nobody can run up cost by
    choosing the most expensive model; paid plans and administrators may pick.
    """

    if (user is not None and not permissions.has(user, "usage:unlimited")
            and (user.get("plan") or settings.default_plan) == "free"):
        return [settings.openui_model]
    options = list(settings.openui_model_options)
    if settings.openui_model not in options:
        options.insert(0, settings.openui_model)
    return options


# Validated queries for recently asked questions. A repeat question skips
# the query-generation LLM call (the slowest step); the query still runs
# against MongoDB, so results are always current.
QUERY_CACHE_TTL_SECONDS = 900
QUERY_CACHE_SIZE = 256
_QUERY_CACHE = {}


def _cached_query(key):
    entry = _QUERY_CACHE.get(key)
    if entry is None:
        return None
    query, stored_at = entry
    if time.monotonic() - stored_at > QUERY_CACHE_TTL_SECONDS:
        _QUERY_CACHE.pop(key, None)
        return None
    return query


def _remember_query(key, query):
    if len(_QUERY_CACHE) >= QUERY_CACHE_SIZE:
        _QUERY_CACHE.pop(next(iter(_QUERY_CACHE)))
    _QUERY_CACHE[key] = (query, time.monotonic())


async def with_heartbeat(events, interval=10.0):
    """Interleave SSE comment lines while a slow stage runs.

    Proxies (including the Next.js rewrite) close connections that stay
    silent too long; ``: keep-alive`` comments keep the stream open and are
    ignored by OpenUI's agUIAdapter, which only reads ``data:`` lines.
    """

    queue = asyncio.Queue()
    finished = object()

    async def pump():
        try:
            async for item in events:
                await queue.put(item)
        finally:
            await queue.put(finished)

    task = asyncio.create_task(pump())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), interval)
            except asyncio.TimeoutError:
                yield ": keep-alive\n\n"
                continue
            if item is finished:
                break
            yield item
    finally:
        task.cancel()


def sse(event):
    return f"data: {json.dumps(event, default=str, ensure_ascii=False)}\n\n"


def _history(messages):
    """Text history for the LLM, excluding the current user message."""

    history = []
    for message in messages[:-1]:
        role = message.get("role")
        text = message_text(message)
        if role not in {"user", "assistant"} or not text:
            continue
        if role == "user":
            # A turn the guardrails refused is still saved in the thread;
            # never replay it to the model as trusted context.
            try:
                check_question(text)
            except GuardrailViolation:
                continue
        history.append({"role": role, "content": text})
    return history


def _contextual_question(question, history):
    """Give query generation the earlier questions so follow-ups resolve."""

    earlier = [item["content"] for item in history if item["role"] == "user"][-3:]
    if not earlier:
        return question
    context = "; ".join(q[:200] for q in earlier)
    return f"{question}\n\n(Earlier questions in this conversation, for context only: {context})"


def _safe_summary(build, *args):
    """KPI cards and follow-ups are reporting: a failure there never blocks an answer."""

    try:
        return build(*args)
    except Exception:  # noqa: BLE001
        logger.warning("result summary failed", exc_info=True)
        return []


# "Which companies use X?" asks for individual names; "which X has the most companies?" does not.
_NAME_REQUEST = re.compile(r"\b(which|what|list|name|names|show|who|give)\b[^?]*?\b(compan(?:y|ies)|accounts?|"
                           r"organi[sz]ations?|businesses|firms|people|persons|contacts|customers)\b", re.I)
_AGGREGATE_WORDS = re.compile(r"\b(how many|number of|count|most|least|top|highest|lowest|largest|biggest|"
                              r"smallest|share|percent(?:age)?|total|average|rank|ranking|compare)\b", re.I)


_SAMPLE_REQUEST = re.compile(r"\b(sample|samples|example (contacts|people|leads)|five (people|contacts|leads)|"
                             r"5 (people|contacts|leads))\b", re.I)


def sample_offer(question, query):
    """Whether to offer the five-person sample: only when the person asked for a sample.

    Returns None (no offer, nothing shown), or {"offer": True}, or
    {"offer": False, "reason": ...} when a sample was asked for but the data
    behind this answer holds only summary counts.
    """

    if not _SAMPLE_REQUEST.search(question or ""):
        return None
    from backend.db import db

    names = provenance.datasets_in(query) if isinstance(query, dict) else []
    metas = list(db["app_datasets"].find({"name": {"$in": names}}, {"label": 1, "shape": 1})) if names else []
    if names and len(metas) == len(names) and all((m.get("shape") or {}).get("kind") == "summary" for m in metas):
        return {"offer": False, "reason": (
            f"'{metas[0].get('label') or metas[0]['_id']}' holds only summary counts (no individual companies or "
            "people), so a five-person sample cannot be drawn from it. Ask about a dataset with individual records.")}
    return {"offer": True}


def summary_limitation(question, query):
    """A note when individual names are asked for but the data holds only summary counts.

    Returns None unless the question asks for individual companies/people and
    every dataset the query read is a summary table (see
    ``data_catalog.table_shape``): the answer must then say that names are not
    in the data instead of presenting count rows as companies.
    """

    if not _NAME_REQUEST.search(question or "") or _AGGREGATE_WORDS.search(question or ""):
        return None
    from backend.db import db

    names = provenance.datasets_in(query) if isinstance(query, dict) else []
    if not names:
        return None
    metas = list(db["app_datasets"].find({"name": {"$in": names}}, {"label": 1, "shape": 1, "columns": 1}))
    if len(metas) != len(names) or not all((m.get("shape") or {}).get("kind") == "summary" for m in metas):
        return None
    meta = metas[0]
    dim = meta["shape"].get("dimension")
    original = next((c.get("original") for c in meta.get("columns") or [] if c.get("name") == dim), dim)
    what = f"per {original}"
    return (f"'{meta.get('label') or meta['_id']}' holds summary counts {what}, not individual company or "
            "contact records, so names are not available in this data. The matching counts are shown instead.")


def provider_problem(error: str) -> tuple[str, str]:
    """Title and explanation for a failed answer-generator call, by cause."""

    text = error or ""
    if " 402" in text or "Insufficient credits" in text:
        return (
            "The AI service has run out of credits",
            "Answers are paused until an administrator adds credits to the OpenRouter "
            "account (openrouter.ai/settings/credits).",
        )
    if " 401" in text or " 403" in text:
        return (
            "The language model is unavailable",
            "The AI provider refused the API key. An administrator should check "
            "OPENROUTER_API_KEY.",
        )
    if "not configured" in text or "No OpenUI generation provider" in text:
        return (
            "The language model is unavailable",
            "No AI provider is configured. An administrator should set OPENROUTER_API_KEY.",
        )
    return (
        "The language model is unavailable",
        "The AI service could not be reached. Please try again in a moment.",
    )


class ChatRun:
    def __init__(self, user, thread_id, messages, model=None, project=None, scope=None):
        """``scope``: the collections this user may read for this chat (see
        ``projects.allowed_collections``); ``project`` is the selected project id."""

        self.user = user
        self.project = project
        self.scope = scope
        self.thread_id = thread_id
        self.run_id = str(uuid.uuid4())
        self.messages = messages
        self.model = model if model in model_options(user) else None
        self.generated = []
        # (tool name, args, result) of every tool call, saved as artifacts.
        self.tool_results = []
        self.question = message_text(messages[-1]) if messages else ""
        self.trace = None
        self.text_message_id = None
        self.text_open = False
        self.text_parts = []

    # ---------------- event helpers ----------------

    def tool_events(self, name, args, result):
        call_id = f"call_{uuid.uuid4().hex[:12]}"
        args_text = json.dumps(args, default=str, ensure_ascii=False)
        result_text = json.dumps(result, default=str, ensure_ascii=False)
        self.tool_results.append((name, args, result))

        self.generated.append(
            {
                "id": str(uuid.uuid4()),
                "role": "assistant",
                "content": "",
                "toolCalls": [
                    {"id": call_id, "type": "function", "function": {"name": name, "arguments": args_text}}
                ],
            }
        )
        self.generated.append(
            {"id": str(uuid.uuid4()), "role": "tool", "toolCallId": call_id, "content": result_text}
        )

        return [
            sse({"type": "TOOL_CALL_START", "toolCallId": call_id, "toolCallName": name}),
            sse({"type": "TOOL_CALL_ARGS", "toolCallId": call_id, "delta": args_text}),
            sse({"type": "TOOL_CALL_END", "toolCallId": call_id}),
            sse(
                {
                    "type": "TOOL_CALL_RESULT",
                    "messageId": str(uuid.uuid4()),
                    "toolCallId": call_id,
                    "role": "tool",
                    "content": result_text,
                }
            ),
        ]

    def text_start(self):
        self.text_message_id = str(uuid.uuid4())
        self.text_parts = []
        self.text_open = True
        return sse({"type": "TEXT_MESSAGE_START", "messageId": self.text_message_id, "role": "assistant"})

    def text(self, delta):
        if not delta:
            return ""
        self.text_parts.append(delta)
        return sse({"type": "TEXT_MESSAGE_CONTENT", "messageId": self.text_message_id, "delta": delta})

    def text_end(self):
        self.text_open = False
        self.generated.append(
            {"id": self.text_message_id, "role": "assistant", "content": "".join(self.text_parts)}
        )
        return sse({"type": "TEXT_MESSAGE_END", "messageId": self.text_message_id})

    def answer_meta(self):
        """How each answer text was produced, for feedback analysis."""

        info = {
            "trace_id": self.trace.id if self.trace else None,
            "route": self.trace.route if self.trace else None,
            "status": self.trace.status if self.trace else None,
            "model": self.model or settings.openui_model,
        }
        return {
            message["id"]: info
            for message in self.generated
            if message["role"] == "assistant" and not message.get("toolCalls")
        }

    # ---------------- main flow ----------------

    async def events(self):
        self.trace = start_trace(self.user["username"], self.question, self.thread_id)
        # Every schema read, query validation and dashboard helper below
        # (including work in asyncio.to_thread) sees only these collections.
        scope_token = set_scope(self.scope) if self.scope is not None else None
        yield sse({"type": "RUN_STARTED", "threadId": self.thread_id, "runId": self.run_id})

        try:
            async for event in self._answer():
                yield event
        except Exception as error:  # noqa: BLE001 - last-resort safety net
            logger.exception("chat run failed")
            self.trace.status = "error"
            self.trace.error = type(error).__name__
            if not self.text_open:
                yield self.text_start()
            yield self.text(
                "\n" + fallback_message_ui(
                    "Something went wrong",
                    "The request could not be completed. Please try again.",
                    "error",
                )
            )
            yield self.text_end()
        finally:
            if self.thread_id:
                try:
                    await asyncio.to_thread(
                        save_messages,
                        self.thread_id,
                        self.user["username"],
                        list(self.messages) + self.generated,
                        self.answer_meta(),
                        self.project,
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("could not save thread")
                try:
                    await asyncio.to_thread(
                        artifacts.save_run_artifacts,
                        self.user["username"],
                        self.thread_id,
                        self.question,
                        self.tool_results,
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("could not save artifacts")
            summary = finish_trace(self.trace)
            try:
                await asyncio.to_thread(
                    account.record_usage,
                    self.user["username"],
                    summary.get("total_tokens") or 0,
                    summary.get("cost_usd") or 0.0,
                )
            except Exception:  # noqa: BLE001
                logger.warning("could not record usage", exc_info=True)
            if scope_token is not None:
                reset_scope(scope_token)

        yield sse({"type": "RUN_FINISHED", "threadId": self.thread_id, "runId": self.run_id})

    async def _answer(self):
        try:
            await asyncio.to_thread(account.count_message, self.user)
        except account.QuotaExceeded as limit:
            self.trace.route = "blocked"
            self.trace.status = "blocked:quota"
            yield self.text_start()
            yield self.text(fallback_message_ui("Daily limit reached", limit.message, "warning"))
            yield self.text_end()
            return
        except Exception:  # noqa: BLE001 - usage tracking must never block an answer
            logger.warning("usage tracking skipped", exc_info=True)

        try:
            question = check_question(self.question)
        except GuardrailViolation as violation:
            self.trace.route = "blocked"
            self.trace.status = f"blocked:{violation.code}"
            yield self.text_start()
            yield self.text(fallback_message_ui("Request not processed", violation.message, "warning"))
            yield self.text_end()
            return

        history = _history(self.messages)

        # An explicit wish to meet, get a demo or talk to the team: the booking card,
        # never offered after ordinary data answers (backend/meeting_booking.py).
        from backend import meeting_booking

        if meeting_booking.is_meeting_request(question):
            self.trace.route = "book_meeting"
            ok, reason = await asyncio.to_thread(meeting_booking.status)
            for event in self.tool_events("book_meeting", {"question": question},
                                          {"configured": ok, "message": reason,
                                           "team_timezone": meeting_booking.settings()["timezone"],
                                           "thread_id": self.thread_id}):
                yield event
            yield self.text_start()
            yield self.text(fallback_message_ui(
                "Book a meeting with the team" if ok else "Meeting booking is not available yet",
                "Pick a date and a free time in the card above. You can keep asking data questions at any time."
                if ok else f"{reason} You can keep asking data questions in the meantime.",
                "info" if ok else "warning"))
            yield self.text_end()
            return

        # "What opportunities / use cases / who should we target?" is answered
        # by the opportunity engine over the datasets in scope, with evidence.
        if opportunities.is_opportunity_question(question):
            try:
                summary = await asyncio.to_thread(opportunities.chat_summary)
            except Exception:  # noqa: BLE001 - fall back to the normal flow
                logger.warning("opportunity engine failed", exc_info=True)
                summary = None
            if summary and summary["datasets"]:
                self.trace.route = "opportunities"
                for event in self.tool_events("route_question", {"question": question},
                                              {"route": "opportunities", "source": "intent"}):
                    yield event
                async for event in self.opportunity_answer(question, history, summary):
                    yield event
                return

        # A question that names a connected MCP server or one of its allowed
        # tools is answered by that tool (backend/mcp_orchestrator.py).
        try:
            from backend import mcp_orchestrator

            external = await mcp_orchestrator.run(question, self.user)
        except Exception:  # noqa: BLE001 - never block the normal flow
            logger.warning("external MCP lane failed", exc_info=True)
            external = None
        if external:
            self.trace.route = "external_mcp"
            card = {k: v for k, v in external.items() if k != "answer"}
            for event in self.tool_events("external_mcp_tool", {"question": question}, card):
                yield event
            yield self.text_start()
            if external.get("ok"):
                title = f"Answer from {external['server']} · {external['tool']}"
                yield self.text(fallback_message_ui(
                    title, "External MCP server output, shown as returned. It is not checked against your data.",
                    "info", body=external["answer"]))
            else:
                yield self.text(fallback_message_ui(
                    f"{external['server']}: tool not run" if not external.get("tool") else f"{external['server']} · {external['tool']} failed",
                    external.get("error") or "The external tool could not be used.", "warning"))
            yield self.text_end()
            return

        route, route_info = await self.route(question)
        try:
            schema = await asyncio.to_thread(get_schema)
        except Exception:  # noqa: BLE001 - MongoDB unavailable
            schema = None
        # Which lane(s): internal data, external web research, or both
        # (kept strictly separate; see backend/lane_planner.py).
        decision = lane_planner.plan(question, schema, route)
        if decision["lane"] in {"external", "hybrid"} and not web_research.status()["enabled"]:
            decision = {**decision, "web_unavailable": True}
        route_info = {**route_info, "lane": decision["lane"], "lane_reason": decision["reason"],
                      "external_signals": decision["external"], "internal_signals": decision["internal"]}
        self.trace.route = route if decision["lane"] not in {"external", "hybrid"} else f"{route}+{decision['lane']}"
        for event in self.tool_events("route_question", {"question": question}, route_info):
            yield event

        lane = decision["lane"]
        if lane == "hybrid":
            async for event in self.database_answer(question, history):
                yield event
            for event in await self.research_events(question, section="hybrid"):
                yield event
        elif lane == "external":
            async for event in self.research_answer(question, history):
                yield event
        elif route == "database_query":
            async for event in self.database_answer(question, history):
                yield event
        else:
            async for event in self.general_answer(question, history, browser=route == "browser_task"):
                yield event

    async def research_events(self, question, section="external"):
        """The external web research section as a ``web_research`` tool card.

        Never mixed into the internal answer: the card is labelled as
        external published information and carries its own citations.
        """

        started = time.perf_counter()
        try:
            payload = await asyncio.to_thread(web_research.research, question)
            payload = {**payload, "section": section}
        except web_research.ResearchBlocked as blocked:
            payload = {"lane": "external", "trust": "external", "section": section, "error": str(blocked),
                       "blocked": True, "findings": [], "sources": []}
        except web_research.ResearchUnavailable as unavailable:
            payload = {"lane": "external", "trust": "external", "section": section, "error": str(unavailable),
                       "findings": [], "sources": []}
        except Exception as error:  # noqa: BLE001 - the internal answer must never fail because of the web
            logger.warning("web research failed", exc_info=True)
            payload = {"lane": "external", "trust": "external", "section": section,
                       "error": f"Web research failed ({type(error).__name__}).", "findings": [], "sources": []}
        record_span("web research", time.perf_counter() - started, kind="tool",
                    ok=not payload.get("error"), findings=len(payload.get("findings") or []))
        return self.tool_events("web_research", {"question": question, "section": section}, payload)

    async def research_answer(self, question, history):
        """External-only questions: cited web findings, no internal data."""

        events = await self.research_events(question, section="external")
        for event in events:
            yield event
        payload = self.tool_results[-1][2]
        yield self.text_start()
        yield self.text(web_research_ui(payload))
        yield self.text_end()

    async def route(self, question):
        """Jev first; LangChain classifier when Jev is unsure or unavailable."""

        try:
            schema = await asyncio.to_thread(get_schema)
        except Exception as error:  # MongoDB unavailable
            logger.warning("schema discovery failed: %s", error)
            schema = None

        if settings.jev_enabled and settings.openrouter_api_key:
            started = time.perf_counter()
            try:
                result = await asyncio.to_thread(route_question, question, schema)
                route, confidence, cost = interpret_route(result)
                record_span("jev routing", time.perf_counter() - started, kind="llm",
                            model=settings.jev_model, cost=cost,
                            input_tokens=result.get("usage", {}).get("input_tokens"),
                            output_tokens=result.get("usage", {}).get("output_tokens"))
                if route and confidence >= settings.jev_min_confidence:
                    if route == "database_query" and not schema:
                        return "general_chat", {"route": "general_chat", "source": "jev",
                                                "note": "database unavailable"}
                    self.trace.route_source = "jev"
                    return route, {"route": route, "confidence": confidence, "source": "jev"}
                jev_note = {"jev_route": route, "jev_confidence": confidence}
            except Exception as error:  # noqa: BLE001
                record_span("jev routing failed", time.perf_counter() - started)
                logger.warning("Jev routing failed: %s", error)
                jev_note = {"jev_error": type(error).__name__}
        else:
            jev_note = {"jev": "disabled"}

        if not schema:
            self.trace.route_source = "no-database"
            return "general_chat", {"route": "general_chat", "source": "no-database", **jev_note}

        try:
            is_db = await asyncio.to_thread(langchain_agent.is_database_question, question)
            route = "database_query" if is_db else "general_chat"
            self.trace.route_source = "langchain"
            return route, {"route": route, "source": "langchain-classifier", **jev_note}
        except Exception as error:  # noqa: BLE001
            logger.warning("LangChain routing failed: %s", error)
            self.trace.route_source = "default"
            return "general_chat", {"route": "general_chat", "source": "default", **jev_note}

    async def database_answer(self, question, history):
        query_question = _contextual_question(question, history)
        query, result, repair = None, None, None
        started = time.perf_counter()

        # Queries are cached per data scope: the same words can mean a
        # different collection inside another project.
        scope_key = ",".join(sorted(self.scope)) if self.scope is not None else "*"
        cache_key = f"{scope_key}|" + " ".join(query_question.lower().split())
        cached = _cached_query(cache_key)
        value_fixes, unmatched = [], []
        if cached is not None:
            try:
                cached, value_fixes, unmatched = await asyncio.to_thread(value_check.check, cached)
                result = await asyncio.to_thread(langchain_agent.execute_mongodb_query, cached)
                query = cached
            except Exception:  # noqa: BLE001 - schema changed; regenerate below
                _QUERY_CACHE.pop(cache_key, None)
                result = None

        field_fixes = None
        model_error = None  # set when the LLM itself failed (not the query)
        # Three tries: each retry is told the validator's specific reason.
        for attempt in range(0 if result is not None else 3):
            try:
                query = await asyncio.to_thread(
                    langchain_agent.generate_database_query, query_question, repair
                )
            except Exception as error:  # noqa: BLE001
                repair = f"Query generation exception: {error}"
                model_error = str(error)
                logger.warning("query generation failed: %s", error)
                query = None
                continue
            model_error = None
            if not query:
                repair = "The model did not return a valid JSON query."
                continue
            if isinstance(query, dict) and query.get("unanswerable"):
                break  # the data has no field for what was asked: say so, don't retry
            # Equivalent stricter shape (find+sort -> aggregate, "desc" -> -1,
            # near-miss field names); the validator still has the final say.
            query = await asyncio.to_thread(normalize_query, query)
            field_fixes = query.pop("_field_fixes", None) if isinstance(query, dict) else None
            # Filter values must exist in the data ("delivered" vs "Delivered").
            query, value_fixes, unmatched = await asyncio.to_thread(value_check.check, query)
            try:
                result = await asyncio.to_thread(langchain_agent.execute_mongodb_query, query)
                _remember_query(cache_key, query)
                break
            except Exception as error:  # noqa: BLE001 - validator or DB error
                repair = (
                    f"Previous query:\n{json.dumps(query, default=str)}\n\n"
                    f"Actual database or validation error:\n{error}"
                )
                result = None

        latency = time.perf_counter() - started
        record_span("mongodb tool", latency, kind="tool", ok=result is not None)

        if result is None and isinstance(query, dict) and query.get("unanswerable"):
            missing = str(query["unanswerable"])[:200]
            self.trace.status = "not_in_data"
            for event in self.tool_events("query_mongodb", {"question": question},
                                          {"ok": False, "error": f"Not in the data: {missing}"}):
                yield event
            yield self.text_start()
            yield self.text(fallback_message_ui(
                "This data doesn't contain that",
                f"None of the datasets available here has a field for {missing}, so I won't estimate it. "
                "Pick another project in the header, or ask about a field this data has.",
                "info",
            ))
            yield self.text_end()
            return

        if (result is None or not isinstance(result, list)) and model_error:
            self.trace.status = "model_unavailable"
            for event in self.tool_events("query_mongodb", {"question": question},
                                          {"ok": False, "error": "The AI model could not be reached."}):
                yield event
            yield self.text_start()
            if " 402" in model_error or "Insufficient credits" in model_error:
                title, detail = provider_problem(model_error)
            else:
                title, detail = (
                    "The AI model is unavailable right now",
                    "Your data is fine, but the language model that writes the query did not respond "
                    "(it may be retired, rate-limited or out of credit). Try again, pick another model in the header, "
                    "or ask an administrator to check AGENT_MODEL and OPENROUTER_API_KEY.",
                )
            yield self.text(fallback_message_ui(title, detail, "warning"))
            yield self.text_end()
            return

        if result is None or not isinstance(result, list):
            self.trace.status = "query_failed"
            for event in self.tool_events(
                "query_mongodb",
                query or {"question": question},
                {"ok": False, "error": "The query could not be generated or did not pass validation."},
            ):
                yield event
            yield self.text_start()
            yield self.text(
                fallback_message_ui(
                    "I couldn't answer this from the database",
                    "No validated query produced a result, so I won't guess. "
                    "Try rephrasing the question or naming the collection or field.",
                    "warning",
                )
            )
            yield self.text_end()
            return

        if unmatched and value_check.is_empty_result(query, result):
            # Zero because a filter value is not in the data: say so, never state "0".
            self.trace.status = "filter_value_not_found"
            for event in self.tool_events("query_mongodb", query, {
                    "ok": True, "rows_returned": len(result), "preview": result[:5],
                    "unmatched_values": unmatched, "latency_ms": round(latency * 1000)}):
                yield event
            yield self.text_start()
            yield self.text(fallback_message_ui(
                "That value is not in the data",
                "The query matched nothing because " + value_check.unmatched_message(unmatched)
                + " Ask again with one of the values that exist.",
                "info",
            ))
            yield self.text_end()
            return

        truncated = len(result) >= settings.max_result_rows
        try:
            limitation = await asyncio.to_thread(summary_limitation, question, query)
        except Exception:  # noqa: BLE001 - a missing note never blocks the verified result
            logger.warning("summary limitation check failed", exc_info=True)
            limitation = None
        try:
            offer = await asyncio.to_thread(sample_offer, question, query)
        except Exception:  # noqa: BLE001 - no offer is the safe default
            logger.warning("sample offer check failed", exc_info=True)
            offer = None
        try:
            source = await asyncio.to_thread(provenance.build, query, len(result), truncated)
        except Exception:  # noqa: BLE001 - provenance is reporting, never blocks an answer
            logger.warning("provenance failed", exc_info=True)
            source = None
        for event in self.tool_events(
            "query_mongodb",
            query,
            {
                "ok": True,
                "rows_returned": len(result),
                "truncated": truncated,
                "latency_ms": round(latency * 1000),
                "preview": result[:result_summary.TABLE_ROWS],
                "kpis": _safe_summary(result_summary.kpis, query, result, truncated, source),
                "follow_ups": _safe_summary(result_summary.follow_ups, query, result, truncated),
                **({"field_fixes": field_fixes} if field_fixes else {}),
                **({"value_fixes": value_fixes} if value_fixes else {}),
                **({"provenance": source} if source else {}),
                **({"limitation": limitation} if limitation else {}),
                **({"sample": offer} if offer else {}),
            },
        ):
            yield event

        for event in self.analysis_events(question, rows=result, query=query):
            yield event
        for event in await self.next_actions_events(question, query):
            yield event

        yield self.text_start()

        follow_ups = None
        simple = query.get("operation") in {"count", "distinct"} or not result
        if simple:
            # A count or an empty result needs no extra model call.
            yield self.text(
                fallback_data_ui(question, query, result, follow_ups=follow_ups, note=limitation)
            )
            yield self.text_end()
            for event in await self.report_events(question, query, result):
                yield event
            return

        answer_question = (f"{question}\n\nIMPORTANT DATA LIMITATION (state it in the first lines): {limitation}"
                           if limitation else question)
        async for event in self.stream_ui(
            data_messages(answer_question, query, result, history, truncated),
            "openui data answer",
            data=result,
            question=question,
        ):
            yield event

        if self.ui_problem:
            self.trace.fallback_used = True
            note = (
                "Showing the verified result because the answer generator was unavailable."
                if self.ui_problem == "unavailable"
                else "The generated view did not pass validation, so the verified result is shown instead."
            )
            yield self.text("\n" + fallback_data_ui(question, query, result,
                                                    note=f"{limitation} {note}" if limitation else note))

        yield self.text_end()
        for event in await self.report_events(question, query, result):
            yield event

    async def report_events(self, question, query, rows):
        """The Claude-style report artifact for this answer (see backend/report_artifact.py)."""

        try:
            payload = await asyncio.to_thread(
                report_artifact.build, self.user["username"], self.thread_id, question, query, rows,
                list(self.tool_results), self.project,
            )
        except Exception:  # noqa: BLE001 - the answer itself is already delivered
            logger.warning("report artifact failed", exc_info=True)
            return []
        if not payload:
            return []
        return self.tool_events("answer_artifact", {"question": question, "topic": payload["topic"]}, payload)

    async def opportunity_answer(self, question, history, summary):
        board = {
            "scope": [d["label"] for d in summary["datasets"]],
            "accounts": summary["accounts"],
            "use_cases": summary["use_cases"],
        }
        for event in self.tool_events("next_best_actions", {"question": question, "mode": "overview"}, board):
            yield event
        yield self.text_start()
        async for event in self.stream_ui(
            opportunity_messages(question, summary, history), "openui opportunity answer",
            data=summary, question=question,
        ):
            yield event
        if self.ui_problem:
            self.trace.fallback_used = True
            rows = [{"use_case": c["title"], "status": c["status"].replace("_", " "),
                     "accounts": c["accounts"], "of_accounts": c["considered"],
                     "next_step": c["action"] if c["status"] == "ready" else c["missing"]}
                    for c in summary["use_cases"]]
            yield self.text("\n" + fallback_data_ui(question, {"operation": "opportunities"}, rows))
        yield self.text_end()

    async def general_answer(self, question, history, browser=False):
        context = await self.graphiti_context(question)
        yield self.text_start()

        async for event in self.stream_ui(
            general_messages(question, history, context, browser),
            "openui general answer",
        ):
            yield event

        if self.ui_problem == "unavailable":
            self.trace.fallback_used = True
            self.trace.status = "provider_unavailable"
            title, detail = provider_problem(self.ui_error)
            yield self.text("\n" + fallback_message_ui(title, detail, "warning"))
        elif self.ui_problem and not self.ui_has_root:
            self.trace.fallback_used = True
            if self.ui_prose:
                yield self.text("\n" + wrap_prose(self.ui_prose))
            else:
                yield self.text(
                    "\n" + fallback_message_ui(
                        "No answer was produced",
                        "The model returned an empty or invalid response. Please try again.",
                        "warning",
                    )
                )
        # A general answer with a root but minor schema errors is kept: the
        # OpenUI renderer drops only the invalid components.
        answer_text = "".join(self.text_parts)
        yield self.text_end()

        if not self.ui_problem or self.ui_has_root:
            for event in self.analysis_events(question, answer_text=answer_text):
                yield event

    async def next_actions_events(self, question, query):
        """Use cases the queried datasets support ("what should I do next?").

        Optional enrichment: computed from the same datasets, with evidence,
        and never allowed to break the answer.
        """

        names = set()
        if isinstance(query, dict) and isinstance(query.get("collection"), str):
            names.add(query["collection"])
            for stage in query.get("pipeline") or []:
                if isinstance(stage, dict) and isinstance(stage.get("$lookup"), dict):
                    names.add(stage["$lookup"].get("from"))
                if isinstance(stage, dict) and "$unionWith" in stage:
                    union = stage["$unionWith"]
                    names.add(union if isinstance(union, str) else (union or {}).get("coll"))
        # Which datasets this answer read (usage analytics; names only, never values).
        self.trace.collections = sorted(n for n in names if isinstance(n, str))
        names.discard(None)
        if not names:
            return []
        try:
            actions = await asyncio.to_thread(opportunities.next_best_actions, sorted(names))
        except Exception:  # noqa: BLE001
            logger.warning("next best actions failed", exc_info=True)
            return []
        if not actions:
            return []
        return self.tool_events("next_best_actions", {"question": question, "mode": "after_query"}, actions)

    def analysis_events(self, question, rows=None, answer_text=None, query=None):
        """Geographic map and visual analysis, emitted as tool calls.

        Both are computed from the verified MongoDB rows (or the places named
        in the question/answer) with no extra LLM call. ``visual_analysis``
        covers every database answer (counts, lists, distinct values, groups);
        ``data_insights`` remains the fallback when it has nothing to show.
        A failure here never affects the answer itself.
        """

        events = []
        started = time.perf_counter()
        try:
            geo = build_geo_payload(question, rows, answer_text)
            if geo:
                events += self.tool_events("geo_map", {"question": question, "source": geo["source"]}, geo)
            visual = answer_analysis(query, rows) if rows and query else None
            insights = None if visual else (result_insights(rows) if rows else None)
            if visual:
                events += self.tool_events("visual_analysis", {"question": question}, visual)
            elif insights:
                events += self.tool_events("data_insights", {"question": question}, insights)
        except Exception:  # noqa: BLE001 - optional enrichment
            logger.exception("geo/insight analysis failed")
        record_span("geo and insights", time.perf_counter() - started, kind="check", events=len(events) // 4)
        return events

    # ---------------- OpenUI generation with validation ----------------

    async def problems_in(self, sanitizer, data=None, question=""):
        problems = []
        started = time.perf_counter()
        if not sanitizer.has_root:
            problems.append("The program must start with root = Card([...]).")
        verdict = await asyncio.to_thread(validate_openui, sanitizer.text)
        if verdict is not None:
            problems.extend(verdict.get("errors", []))
            if verdict.get("unresolved"):
                problems.append("Undefined references: " + ", ".join(verdict["unresolved"]))
        if data is not None:
            issues = grounding_issues(sanitizer.text, data, question)
            if issues:
                problems.append(
                    "These numbers are not in the DATABASE RESULT and must be removed or "
                    "corrected: " + ", ".join(f"{n:g}" for n in issues[:10])
                )
        record_span(
            "openui validation", time.perf_counter() - started, kind="check",
            parser="official" if verdict is not None else "unavailable",
            dropped_lines=len(sanitizer.dropped), autofixed=sanitizer.autofixed, problems=problems[:5],
        )
        return problems

    async def stream_ui(self, messages, stage, data=None, question=""):
        """Stream OpenUI Lang, validate it, and repair it once if needed.

        Sets ``self.ui_problem`` to None (valid), "unavailable" or "invalid".
        """

        self.ui_problem, self.ui_has_root, self.ui_prose = None, False, []
        self.ui_error = ""
        sanitizer = LineSanitizer()
        try:
            async for chunk in stream_openui(messages, self.model, stage):
                yield self.text(sanitizer.feed(chunk))
            yield self.text(sanitizer.finish())
        except OpenUIUnavailable as error:
            logger.warning("OpenUI generation unavailable: %s", error)
            self.ui_problem = "unavailable"
            self.ui_error = str(error)
            return

        self.ui_has_root, self.ui_prose = sanitizer.has_root, sanitizer.prose
        problems = await self.problems_in(sanitizer, data, question)
        if not problems:
            return

        # One repair pass, like OpenUI Autofix: give the model the exact
        # parser errors and ask for a corrected full program.
        repaired = LineSanitizer()
        try:
            async for chunk in stream_openui(
                repair_messages(sanitizer.text or "\n".join(sanitizer.prose), problems, messages),
                self.model,
                f"{stage} repair",
            ):
                repaired.feed(chunk)
            repaired.finish()
        except OpenUIUnavailable:
            self.ui_problem = "invalid"
            return

        if repaired.has_root and not await self.problems_in(repaired, data, question):
            self.trace.repaired = True
            # A later `root = ...` replaces the earlier one in the parser.
            yield self.text("\n" + repaired.text + "\n")
            self.ui_has_root = True
            return

        self.ui_problem = "invalid"

    async def graphiti_context(self, question):
        if not settings.graphiti_enabled:
            return None
        started = time.perf_counter()
        try:
            from backend.graphiti_context import search_context

            context = await asyncio.wait_for(search_context(question), timeout=8)
            record_span("graphiti context", time.perf_counter() - started, kind="tool", ok=True)
            return context
        except Exception as error:  # noqa: BLE001 - optional service
            record_span("graphiti context", time.perf_counter() - started, kind="tool", ok=False)
            logger.warning("Graphiti context unavailable: %s", error)
            return None
