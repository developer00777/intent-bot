# GitHub and Cloudflare deployment guide

Status: **deferred by the project owner.** Nothing was pushed, no repository was created or changed, and
nothing was deployed to Cloudflare or Render as part of this work. The work is committed locally on the
branch `feature/production-readiness` so the owner can review and push it.

## Pushing the branch (owner)

```bash
git checkout feature/production-readiness
git log --oneline -5                 # review
git push -u origin feature/production-readiness
```

Then open a pull request into `main`. Keep the repository **private**.

Before pushing, confirm no secrets are tracked:

```bash
git ls-files | grep -Ei '(^|/)\.env($|\.)' | grep -v '\.env\.example$'    # must print nothing
```

## Repository settings to apply when this part is resumed

* Private visibility; branch protection on `main` (pull request + passing checks required, no force push).
* Actions secrets for any CI that needs them; never in the workflow file.
* Dependabot / secret scanning on.
* CI should run: backend `pytest`, `auth-service` `npm test`, frontend `npm run typecheck`, `npm run lint`,
  `npm run build`.

## Deployment targets (prepared, not executed)

| Part | Target | Prepared in |
|---|---|---|
| Backend (FastAPI) | Render, Docker | `render.yaml` service `intentbot-api`, `Dockerfile` |
| Auth service (Better Auth) | Render, Docker | `render.yaml` service `intentbot-auth`, `auth-service/Dockerfile` |
| Frontend (Next.js) | Cloudflare Workers via OpenNext | `openui_test/wrangler.jsonc`; build with `BACKEND_URL` and `AUTH_URL` |
| Database | MongoDB Atlas (new database names) | FRESH_DEPLOYMENT_AND_DATA_RESET.md |

The remaining Cloudflare steps (Worker name, custom domain, build-time variables, Access policies if
wanted) are to be decided with the owner when this part is resumed. See
PRODUCTION_DEPLOYMENT_CHECKLIST.md for the full go-live list.
