# User roles and permissions

Status: **implemented and tested**. Every rule below is enforced **on the server**. The FastAPI backend
checks a permission on each route (`backend/permissions.py` `require(...)`), and the Better Auth service
checks the role again on its own admin endpoints. The interface only hides what a role cannot use. Hiding
is a convenience, not the control.

## Roles

There are three roles. Each role has every permission of the roles below it, plus its own.

| Rank | Role | Stored as | Intended for |
|---|---|---|---|
| 30 | **Manager** | `manager` | **Full access.** Everything an admin can do, plus appointing and managing admins and other managers, roles and per-person permission overrides. |
| 20 | **Admin** | `admin` | Runs the workspace: the admin console, people (users only), invites, projects, every dataset, integrations and system status. |
| 10 | **User** | `user` | Asks questions, opens dashboards and insights, and uploads, edits, shares and exports their own data. This is the default for new accounts. |

Roles of the earlier five-role model are renamed automatically when the services start, both in the app
database and in the Better Auth `user` collection: `viewer` and `analyst` become `user`, `data_manager`
becomes `admin`, and `super_admin` becomes `manager`. Any unknown role is treated as `user` (least access).

A read-only person is a **User with denied permissions** (for example `datasets:create` and
`exports:create`), set by a Manager under *Admin console → People → details*.

## Rules that stop privilege escalation

* **Nobody changes their own account**: their own role, suspension, permission overrides or sessions
  from the admin console. The server returns 400.
* **Only a Manager** can grant or remove `admin` / `manager`, or change, suspend, reset or sign out an
  admin's or a manager's account. An Admin gets 403, and the console shows those rows locked.
* **The last active Manager** cannot be demoted or suspended.
* **`roles:manage`, `permissions:manage` and `system:manage` come only with the Manager role.** They can
  never be granted to an individual through an override, so an override can never create a hidden Manager.
* **A role sent by the client is ignored.** Sign-up, invite acceptance and profile updates cannot choose
  a role. The role comes from the invite, which was created by someone allowed to give it, or from the
  default.
* **Invites can only give roles the inviter may assign.** Inviting someone as `admin` or `manager`
  requires a Manager.
* **Refused attempts are written to the audit log** (`access.denied`, outcome `denied`).

## The first Manager

The first person to register does **not** become a Manager. A Manager is created only from the server
shell, which a website visitor cannot reach:

```bash
# A: send a one-time invite link (the person chooses their own password)
cd auth-service && node scripts/invite-admin.js --name "Your Name" --email you@company.com
# B: promote an account that already exists and has signed in once
cd auth-service && npm run bootstrap-manager -- --email you@company.com
```

`bootstrap-manager` refuses when an active Manager already exists (use `--force` to add a second one
deliberately), when the account is unknown, and when it is suspended. Each promotion is written to the
audit log with `actor: server-shell`.

## Signing in

* **Email + password** is a normal sign-in: no link is emailed. Email verification is **off** unless
  `EMAIL_VERIFICATION=true` is set on the auth service; accounts come from invite links an admin creates.
* **Continue with Google** is offered when Google sign-in is configured.
* **Forgot password?** emails a single-use link to choose a new password (Brevo or SMTP must be set).

## Per-person overrides

A Manager can **grant** or **deny** single permissions for one person, under *Admin console → People
→ details*. Denies win over grants and over the role. The role-only permissions above cannot be granted.

## Permission matrix

This table is generated from `backend/permissions.py`. The admin console shows the same matrix live under
*Admin console → Roles*.

| Permission | User | Admin | Manager |
|---|:-:|:-:|:-:|
| `chat:create` | ✔ | ✔ | ✔ |
| `conversations:create` | ✔ | ✔ | ✔ |
| `conversations:read` | ✔ | ✔ | ✔ |
| `conversations:update` | ✔ | ✔ | ✔ |
| `conversations:delete` | ✔ | ✔ | ✔ |
| `artifacts:read` | ✔ | ✔ | ✔ |
| `artifacts:update` | ✔ | ✔ | ✔ |
| `artifacts:delete` | ✔ | ✔ | ✔ |
| `datasets:read` | ✔ | ✔ | ✔ |
| `datasets:create` | ✔ | ✔ | ✔ |
| `datasets:update` | ✔ | ✔ | ✔ |
| `datasets:delete` | ✔ | ✔ | ✔ |
| `datasets:share` | ✔ | ✔ | ✔ |
| `datasets:curate` | · | ✔ | ✔ |
| `datasets:manage` | · | ✔ | ✔ |
| `projects:read` | ✔ | ✔ | ✔ |
| `projects:create` | · | ✔ | ✔ |
| `projects:update` | · | ✔ | ✔ |
| `projects:delete` | · | ✔ | ✔ |
| `projects:manage` | · | ✔ | ✔ |
| `analytics:read` | ✔ | ✔ | ✔ |
| `exports:create` | ✔ | ✔ | ✔ |
| `api_keys:manage` | ✔ | ✔ | ✔ |
| `monitors:manage` | ✔ | ✔ | ✔ |
| `feedback:create` | ✔ | ✔ | ✔ |
| `feedback:read` | · | ✔ | ✔ |
| `users:read` | · | ✔ | ✔ |
| `users:create` | · | ✔ | ✔ |
| `users:update` | · | ✔ | ✔ |
| `users:suspend` | · | ✔ | ✔ |
| `users:reset` | · | ✔ | ✔ |
| `invitations:read` | · | ✔ | ✔ |
| `invitations:create` | · | ✔ | ✔ |
| `invitations:delete` | · | ✔ | ✔ |
| `sessions:manage` | · | ✔ | ✔ |
| `roles:read` | · | ✔ | ✔ |
| `roles:manage` | · | · | ✔ |
| `permissions:manage` | · | · | ✔ |
| `admin_analytics:read` | · | ✔ | ✔ |
| `admin_analytics:export` | · | ✔ | ✔ |
| `audit_logs:read` | · | ✔ | ✔ |
| `audit_logs:export` | · | ✔ | ✔ |
| `integrations:read` | · | ✔ | ✔ |
| `integrations:manage` | · | ✔ | ✔ |
| `agents:read` | · | ✔ | ✔ |
| `system:read` | · | ✔ | ✔ |
| `system:manage` | · | · | ✔ |
| `usage:unlimited` | · | ✔ | ✔ |

## Where it is enforced

| Rule | Code |
|---|---|
| Permission catalogue, role ranks, overrides, escalation rules | `backend/permissions.py` (`require`, `has`, `check_role_change`, `assignable_roles`) |
| Signed in at all | `backend/auth.py` (Better Auth session cookie checked through the auth service, or an API key) |
| Admin console endpoints | `backend/admin.py`, `backend/admin_analytics.py`, `backend/audit.py` (each route has a permission) |
| Dataset scope | `backend/projects.py` `allowed_collections(user, project)` and `backend/data_catalog.py` `can_manage` |
| Better Auth side | `auth-service/src/config.js` (`ROLES`, `LEGACY_ROLES`, `normalizeRole`: the same three roles) and `auth-service/src/server.js` (`requireAdminSession`, `requireManagerFor`) |
| Interface guards (convenience only) | `openui_test/src/lib/api.ts` `can()`, `lib/session.tsx` `useCan()`, `components/admin-only.tsx` `Restricted`, `app-sidebar.tsx` `ROUTE_PERMISSIONS` |
| Audit trail | `backend/audit.py` (`audit_log` collection) and auth-service events (`qc_auth_events`, 90 days) |

## Evidence

* `tests/test_permissions.py`: role matrix over real routes, private uploads, escalation rules, the last
  Manager, forged roles, overrides, audited refusals, old role names.
* `auth-service/test/roles.test.js`: the same rules on the Better Auth side (invites, role changes,
  sessions, renaming old roles, bootstrap script).
* `auth-service/test/config.test.js`: sign-in sends no email link unless `EMAIL_VERIFICATION=true`.
