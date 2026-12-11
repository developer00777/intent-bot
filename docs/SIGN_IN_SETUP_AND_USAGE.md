# Sign-in: how to set it up and how to use it

Queryable Chatbot signs people in with **Better Auth** (https://www.better-auth.com), a self-hosted
service in `auth-service/`. It follows the standard Better Auth flows and nothing else.

| Method | What the person does | When it is available |
|---|---|---|
| **Email + password** | types their email and password; no link is emailed | always |
| **Email verification** | clicks the link emailed to a new address before the first sign-in | only when `EMAIL_VERIFICATION=true` is set (default: off) |
| **Forgot password** | asks for a link by email, clicks it, chooses a new password | when mail can be sent |
| **Google** (OAuth 2.0 / OpenID Connect) | "Continue with Google" | once `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set |
| **Microsoft** | "Continue with Microsoft" | once `MICROSOFT_CLIENT_*` is set |
| **Passkey** (WebAuthn) | fingerprint, face or device PIN | only with `PASSKEYS=true` |

There is **no two-step verification and no emailed sign-in code**. Better Auth offers two-factor as an
optional plugin; this project does not install it.

Every person gets **their own private workspace**. Their uploads, conversations, saved questions and
results are visible only to them. Datasets are shared deliberately, through project membership or
"share with everyone".

---

## 1. Run it on your computer

```powershell
powershell -ExecutionPolicy Bypass -File start-fresh.ps1
```

* It uses the databases `intentbot_app` and `intentbot_auth`. The old development database
  (`queryable_chatbot`) is not touched.
* The first run creates `auth-service\.env` with new random secrets (`BETTER_AUTH_SECRET`,
  `AUTH_INTERNAL_SECRET`). Git ignores that file.
* The first run also prints a **Manager invite link** (Manager = full access). Open it, enter your email and choose a
  password (10+ characters).
* With `SELF_SIGNUP=true`, anyone can open http://localhost:3000 and click **Create account**. They become
  a User with an empty workspace. Set `SELF_SIGNUP=false` for invite-only access.

### The first Manager

The first person to register is **not** made an administrator. A Manager (full access) is created only
from the server shell:

```bash
cd auth-service
# a one-time invite link, bound to that address
node --env-file=.env scripts/invite-admin.js --name "Your Name" --email you@company.com
# or promote an account that already exists
node --env-file=.env scripts/bootstrap-manager.js --email you@company.com
```

### Where do emailed links go?

* **Without mail settings**, each link is printed in the **auth** window, for example
  `[dev email] verify link for name@example.com: http://localhost:3000/api/auth/verify-email?...`.
  This only happens outside production.
* **Online (Render, and any host that blocks SMTP): use Brevo.** Brevo sends over HTTPS, is free for
  300 emails a day, and can send from your own Gmail address without owning a domain.
  1. Sign up at https://www.brevo.com (free plan).
  2. *Senders, domains & dedicated IPs → Senders → Add a sender*: your name and your Gmail address.
     Brevo emails that address a confirmation link; click it.
  3. *SMTP & API → API keys → Generate a new API key* (starts with `xkeysib-`). Copy it once.
  4. On the auth service (Render → intentbot-auth → Environment, or `auth-service\.env`):

     ```
     BREVO_API_KEY=xkeysib-...
     MAIL_FROM=Intent Bot <the.verified.sender@gmail.com>
     ```

  5. Save (Render redeploys). The log shows `[email] sending through Brevo`.

  A Gmail sender sent through Brevo may land in spam at first; ask people to check it, or verify your
  own domain in Brevo later for best delivery. Brevo is used when both it and SMTP are set.
* **On your computer you can use SMTP instead**, filling these in `auth-service\.env` and restarting:

  ```
  SMTP_HOST=smtp.gmail.com
  SMTP_PORT=587
  SMTP_USER=the.sender@gmail.com
  SMTP_PASS=<16-character App Password>
  MAIL_FROM=Queryable Chatbot <the.sender@gmail.com>
  ```

  To get a Gmail App Password:
  1. Go to Google Account → Security and turn on 2-Step Verification for the sender account.
  2. Search for "App passwords" and create one named "Queryable Chatbot".
  3. Copy the 16 characters into `SMTP_PASS`. The spaces don't matter. Your normal Gmail password
     does not work here.

  Microsoft 365 (`smtp.office365.com`, 587), SendGrid, Amazon SES and Mailgun work the same way.
* At start the service checks the mail settings once (Brevo key or SMTP login). If the login fails, it says so in its window
  and switches email verification and "Forgot password?" emails off, so nobody waits for a link that
  cannot arrive. Administrators can still create password links in the admin console.

## 2. How each person uses it

**Create an account** (when `SELF_SIGNUP=true`)
1. Open the site, choose **Create account**, enter your email and a password (10+ characters).
2. If email verification is on, open the email and click **Confirm email address**. You are signed in.

**Sign in**: email and password. Five attempts a minute per IP address; an account locks for 15 minutes
after 10 wrong passwords.

**Forgot password**
1. Click **Forgot password?**, enter your email.
2. The page always says the same thing, whether or not the address has an account.
3. Click the link in the email (valid 30 minutes, works once) and choose a new password. Your other
   devices are signed out and your API keys are revoked.

If mail is not configured, ask an administrator for a password link instead
(*Admin console → People → key icon*; valid 24 hours, works once).

**Settings → Security**: change your password, see and sign out your devices, and manage passkeys when
they are enabled.

## 3. For administrators

| Task | Where |
|---|---|
| Invite someone with a role | Admin console → People → Invite (optionally emailed to their address) |
| Change a role, suspend someone, sign them out everywhere | Admin console → People (row actions) |
| Create a password link | Admin console → People (key icon) |
| See roles and what each may do | Admin console → Roles |
| Audit log and sign-in activity | Admin console → Audit log |

Roles (User, Admin, Manager) are described in
`docs/USER_ROLES_AND_PERMISSIONS.md`.

## 4. Turn on Google sign-in (optional)

These steps follow https://www.better-auth.com/docs/authentication/google.

1. Go to https://console.cloud.google.com and create (or pick) a project.
2. Open *Google Auth Platform → Branding* (older consoles: *APIs & Services → OAuth consent screen*):
   app name "Intent Bot", support email, developer email. Audience: **Internal** with a Google Workspace,
   **External** with a personal Gmail. An External app starts in *Testing*: only the addresses added
   under *Audience → Test users* can sign in, until you press **Publish app**. With only the basic
   scopes (email, profile, openid) publishing needs no Google review.
3. Open *Clients → Create client → Web application* (older: *Credentials → OAuth client ID*):
   * authorized JavaScript origins: `http://localhost:3000` and
     `https://data-intent-bot.veeresh-s.workers.dev`
   * authorized redirect URIs: `http://localhost:3000/api/auth/callback/google` and
     `https://data-intent-bot.veeresh-s.workers.dev/api/auth/callback/google`
4. Copy the client ID and client secret into `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, in
   `auth-service\.env` for your computer and on Render (intentbot-auth → Environment) for the site.
   Restart or redeploy.

The button appears on the sign-in page only when both values are set. Linking is safe by design: a
Google identity is attached to an existing password account only when the email matches **and** that
address was verified here first. With `SELF_SIGNUP=false`, Google signs in existing accounts only.

## 5. Turn on Microsoft sign-in (optional; Microsoft 365 / Entra ID)

1. Go to https://entra.microsoft.com and open *App registrations → New registration*: name
   "Queryable Chatbot"; supported accounts **this organizational directory only**.
2. Add a Web redirect URI: `http://localhost:3000/api/auth/callback/microsoft`.
3. Copy the *Application (client) ID* and the *Directory (tenant) ID*.
4. Open *Certificates & secrets → New client secret* and copy the **Value**.
5. Set `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET` and `MICROSOFT_TENANT_ID` in
   `auth-service\.env`, then restart.

## 6. Production (when you deploy)

Put these settings in the hosting provider's secret settings, never in committed files. `render.yaml`
already lists them.

| Service | Settings |
|---|---|
| Auth service | `MONGODB_URI`, `MONGODB_AUTH_DB`, `MONGODB_APP_DB`, `FRONTEND_URL` (https), `BETTER_AUTH_SECRET`, `AUTH_INTERNAL_SECRET`, `SELF_SIGNUP`, `EMAIL_VERIFICATION=true`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`, `MAIL_FROM`; optional `GOOGLE_*`, `MICROSOFT_*`, `PASSKEYS` |
| Backend | `APP_ENV=production`, `AUTH_SERVICE_URL`, `AUTH_INTERNAL_SECRET` (same value as the auth service), `MONGODB_URI`, `MONGODB_DB`, `FRONTEND_URL` |
| Frontend build | `BACKEND_URL`, `AUTH_URL` |

Generate each secret with `openssl rand -base64 32`. They must be at least 32 characters.

## Security notes

* Passwords are hashed by Better Auth (scrypt). They are never stored or logged in plain text.
* Sessions are httpOnly cookies, `Secure` on https, with an absolute lifetime (`SESSION_HOURS`, 8).
  Revoking a session or suspending an account applies at once.
* Sign-in, sign-up and the emailed-link endpoints are rate limited, and the limits are stored in MongoDB.
* "Forgot password" answers the same whether or not an address has an account.
* Email addresses cannot be changed and accounts cannot be self-deleted, because the email is the key
  the application stores data under.
* SAML / Okta and SCIM provisioning are not included.
