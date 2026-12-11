# Architecture review

Scope: the whole repository (backend, frontend, MCP server, scripts, tests, deployment files), reviewed
before and after the production-readiness work. Cloudflare and GitHub specifics are deferred.

## System after this work

```text
Browser ──► Next.js 16 frontend (openui_test/, OpenNext on Cloudflare in production)
              │  /login /invite /reset-password  (public pages)
              │  /api/auth/*  ──► auth-service/  Better Auth 1.7 on Node 22 ──► MongoDB <auth db>
              │  /api/*, /a2a ──► backend/       FastAPI (Python 3.12)     ──► MongoDB <app db>
              │                                     │  └─► OpenRouter (LLMs), optional web search
              │                                     └─ GET /internal/session (shared secret) ─► auth-service
MCP clients ──► mcp_server/ (stdio, or HTTP with bearer token) ──► backend /api/agent/* with a user API key
Other agents ──► /a2a (A2A JSON-RPC, user API key)
```

## Findings before the work (summary)

| Area | Finding | Resolution |
|---|---|---|
| Accounts | home-grown username/password; optional self sign-up; no invite flow; no SSO | Better Auth service, invite-only, admin-issued password links, optional Google/Microsoft SSO (BETTER_AUTH_DESIGN.md) |
| Roles | only `admin` / `analyst` | five roles, Viewer to Super Admin, with a central permission service (USER_ROLES_AND_PERMISSIONS.md) |
| Fresh environment | demo projects created at every start; UI, prompts and agent texts hard-coded to old datasets (SPAN, India, payroll, HR tech) | seeding off by default; generic texts; production config guard; init/reset scripts (FRESH_DEPLOYMENT_AND_DATA_RESET.md) |
| Isolation | agent map listed every collection to any user; A2A tasks readable across users; secondary queries (analytics, insights) skipped PII masking and time limits; staging collections visible | fixed (SECURITY_REVIEW.md) |
| Prompt injection via data | data could carry instructions or image URLs into generated UI | untrusted-data rule in prompts; remote images and markdown images refused by the sanitizer |
| MCP | text-only results; HTTP transport unauthenticated | MCP UI resources; bearer token on HTTP (MCP_UI_RESEARCH.md) |
| Dead code | many `*_backup*`, `*_before_*`, `test_*.py`, `debug_*.py` files | already git-ignored (not shipped); left on disk, untouched |

## Design decisions

1. **Separate auth service** instead of Better Auth inside the Worker: Better Auth's MongoDB adapter on
   Workers is unproven; a Node service is the supported path and keeps secrets off the edge.
2. **Server-side session lookup** (not JWT) between backend and auth service: instant revocation, no key
   distribution; cost is one internal call per 10 s per active session (cached).
3. **Users mirrored by email** into `app_users`: every existing feature keyed on `username` keeps working
   unchanged, and the `local` provider still runs the full test suite.
4. **No email provider**: invites and password links are shown to the admin to share; tokens live in the
   URL fragment and are single-use and short-lived.
5. **Own MCP UI host component** instead of `@mcp-ui/client`: avoids 1.8 MB and a zod version conflict.

## Known limits

* Better Auth's admin HTTP endpoints are blocked; administration goes through `/api/admin/*`.
* Session changes reach the backend within 10 s (cache), immediately at the auth service.
* Several Next.js lint warnings (10, unused types) pre-date this work.
* GitHub, CI and Cloudflare deployment are deferred (GITHUB_DEPLOYMENT_GUIDE.md).
