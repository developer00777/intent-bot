# Implementation plan and status

Legend: ✅ done and verified · ⏸ deferred by the owner · ➖ not done (reason given)

| # | Work item | Status | Where |
|---|---|---|---|
| 1 | Audit of the existing system | ✅ | ARCHITECTURE_REVIEW.md |
| 2 | Better Auth service (email/password, sessions, rate limit, lockout) | ✅ | `auth-service/` |
| 3 | No public sign-up; invite links; person enters own email | ✅ | `auth-service/src/onboarding.js`, `/invite` page |
| 4 | Forgot password without email (admin-issued link) | ✅ | `/reset-password` page, Admin → Users → Password link |
| 5 | Professional sign-in page (centred card, SSO buttons, no showcase panel) | ✅ | `openui_test/src/components/auth-screen.tsx`, `auth-pro.css` |
| 6 | Optional Google / Microsoft SSO for invited users | ✅ code + tests; needs client ids to switch on | `auth-service/src/auth.js` |
| 7 | Backend trusts Better Auth sessions; the old local login was removed | ✅ | `backend/better_auth.py`, `backend/auth.py` |
| 8 | Five roles (Viewer, Analyst, Data Manager, Admin, Super Admin), server-side (`backend/permissions.py`) | ✅ | `backend/admin.py`, `auth-service/src/auth.js` |
| 9 | Role-aware sidebar | ✅ | `openui_test/src/components/app-sidebar.tsx` |
| 10 | Data isolation fixes (agent map, A2A tasks, PII on secondary reads, staging names, private uploads) | ✅ | SECURITY_REVIEW.md |
| 11 | Prompt-injection and remote-image defences in generated UI | ✅ | `backend/openui_engine.py` |
| 12 | Fresh environment: no seeding, generic texts, separate DBs, production guard | ✅ | `backend/config.py`, `backend/main.py` |
| 13 | `init_production` and `reset_app_data` scripts | ✅ | `scripts/` |
| 14 | MCP UI on `ask_data` / `list_datasets` + host renderer + demo | ✅ | `mcp_server/ui.py`, `mcp-ui-frame.tsx` |
| 15 | MCP HTTP transport protected by bearer token | ✅ | `mcp_server/server.py` |
| 16 | Deployment files (Render blueprint, docker-compose, Dockerfiles, env examples) include the auth service | ✅ prepared, not deployed | `render.yaml`, `docker-compose.yml` |
| 17 | Automated tests + live end-to-end script | ✅ | TESTING_REPORT.md |
| 18 | Documentation (10 documents) | ✅ | `docs/` |
| 19 | Local branch with the work, not pushed | ✅ | `feature/production-readiness` |
| 20 | GitHub repository, CI, Cloudflare deployment | ⏸ | GITHUB_DEPLOYMENT_GUIDE.md |
| 21 | Email delivery (invites, resets) | ➖ owner has no email provider; links are shared manually | |
| 22 | Removing old backup/debug files from disk | ➖ already git-ignored; deleting local files was not requested | |
