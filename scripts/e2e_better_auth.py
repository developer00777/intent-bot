"""Live end-to-end check of the fresh deployment flow, through the real frontend.

Starts the Better Auth service, the FastAPI backend and the Next.js frontend
on spare ports with two throwaway databases (intentbot_e2e_app,
intentbot_e2e_auth), walks the whole flow through the frontend's proxy the way
a browser does, then stops everything and drops both databases.

    python -m scripts.e2e_better_auth --admin-email you@company.com
    python -m scripts.e2e_better_auth --admin-email you@company.com --with-llm   # also asks one real question

Needs: MongoDB on localhost:27017, `npm install` in auth-service/ and openui_test/.
--with-llm makes one OpenRouter call (OPENROUTER_API_KEY from .env).
"""

import argparse
import io
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from pymongo import MongoClient

ROOT = Path(__file__).resolve().parent.parent
APP_DB, AUTH_DB = "intentbot_e2e_app", "intentbot_e2e_auth"
PORTS = {"auth": 4110, "backend": 8110, "frontend": 3110}
FRONTEND = f"http://localhost:{PORTS['frontend']}"
PASSWORD_ADMIN = "e2e-" + secrets.token_urlsafe(12)
PASSWORD_TOM = "e2e-" + secrets.token_urlsafe(12)
TOM_EMAIL = "tom.e2e@example.test"  # reserved test domain, not a real mailbox
NEW_EMAIL = "nia.e2e@example.test"
PASSWORD_NEW = "e2e-" + secrets.token_urlsafe(12)


results = []


def check(name, condition, detail=""):
    results.append((name, bool(condition), detail))
    print(f"  {'PASS' if condition else 'FAIL'}  {name}{'  - ' + str(detail) if detail and not condition else ''}", flush=True)
    return bool(condition)


def start(name, args, cwd, env):
    log = open(ROOT / "logs" / f"e2e_{name}.log", "w", encoding="utf-8")
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    return subprocess.Popen(args, cwd=cwd, env={**os.environ, **env}, stdout=log, stderr=subprocess.STDOUT,
                            creationflags=flags, start_new_session=os.name != "nt"), log


def stop(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True)
    else:
        os.killpg(process.pid, signal.SIGTERM)


def wait_for(url, seconds, expect=(200,)):
    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=10, follow_redirects=False).status_code in expect:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(1.5)
    return False


def client():
    # Browsers send Origin on POST; the auth service and backend check it.
    return httpx.Client(base_url=FRONTEND, timeout=180, headers={"origin": FRONTEND}, follow_redirects=False)


def token_of(url):
    return urlparse(url).fragment


def emailed_link(kind, email):
    """The last link of this kind 'sent' to email. Without SMTP the auth service prints it."""

    import re

    log = (ROOT / "logs" / "e2e_auth.log").read_text(encoding="utf-8", errors="replace")
    found = re.findall(rf"\[dev email\] {kind} link for {re.escape(email)}: (\S+)", log)
    return found[-1] if found else ""


def open_link(http, url):
    """Open an emailed link in this browser (same origin as the frontend)."""

    parsed = urlparse(url)
    return http.get(parsed.path + (f"?{parsed.query}" if parsed.query else ""))


def sign_in(http, email, password):
    return http.post("/api/auth/sign-in/email", json={"email": email, "password": password})


def run_flow(admin_email, with_llm):
    browser = client()

    print("\nFresh start")
    check("sign-in page renders", browser.get("/login").status_code == 200)
    root = browser.get("/")
    check("signed-out visitor is sent to /login", root.status_code in (302, 307) and "/login" in root.headers.get("location", ""))
    check("invite page is public", browser.get("/invite").status_code == 200)
    config = browser.get("/api/session/config").json()
    check("backend reports Better Auth, no public sign-up", config == {"provider": "better_auth", "signup_enabled": False}, config)
    providers = browser.get("/api/auth/onboarding/providers")
    options = providers.json()
    check("sign-in options endpoint answers", providers.status_code == 200, providers.text)
    check("sign-up is open (SELF_SIGNUP)", options.get("self_signup") is True, options)
    check("email verification and forgot password are on",
          options.get("email_verification") is True and options.get("password_reset") is True, options)
    check("no passkeys or company login unless configured, and no emailed-code step at all",
          "email_code" not in options and options.get("providers") == [] and options.get("passkeys") is False, options)

    print("\nFirst manager (one-time invite from the server shell, never 'first to register')")
    env = {**os.environ, **auth_env()}
    out = subprocess.run(["node", "scripts/invite-admin.js", "--name", "E2E Admin", "--email", admin_email],
                         cwd=ROOT / "auth-service", env=env, capture_output=True, text=True, timeout=60)
    link = out.stdout.strip().splitlines()[-1] if out.returncode == 0 else ""
    check("invite-admin script prints a one-time link", link.startswith(f"{FRONTEND}/invite#"), out.stderr[-300:])
    inspect = browser.post("/api/auth/onboarding/invite", json={"token": token_of(link)})
    check("invite link is valid and carries the manager role",
          inspect.status_code == 200 and inspect.json().get("role") == "manager", inspect.text)
    other = client().post("/api/auth/onboarding/accept",
                          json={"token": token_of(link), "email": "someone.else@example.test", "password": PASSWORD_ADMIN})
    check("the invite cannot be used with a different email", other.status_code == 403, other.text[:200])
    accept = browser.post("/api/auth/onboarding/accept",
                          json={"token": token_of(link), "email": admin_email, "password": PASSWORD_ADMIN})
    check("person sets their own password and is signed in", accept.status_code == 200 and browser.get("/api/session").status_code == 200,
          accept.text[:300])
    check("session cookie is httpOnly", any("httponly" in c.lower() for c in accept.headers.get_list("set-cookie")))
    reuse = client().post("/api/auth/onboarding/accept",
                          json={"token": token_of(link), "email": admin_email, "password": PASSWORD_ADMIN})
    check("the same invite link cannot be used twice", reuse.status_code in (404, 409), reuse.status_code)

    me = browser.get("/api/session").json().get("user", {})
    check("backend sees the manager by email", me.get("username") == admin_email.lower() and me.get("role") == "manager", me)
    check("app home opens when signed in", browser.get("/").status_code == 200)

    print("\nEmpty workspace (no old data)")
    check("no datasets", browser.get("/api/explorer/datasets").json().get("datasets") == [])
    check("no conversations", browser.get("/api/threads/get").json().get("threads") == [])
    check("no artifacts", browser.get("/api/artifacts").json().get("artifacts", []) == [])
    groups = browser.get("/api/suggestions").json()
    check("no starter questions built from old data", not groups.get("groups"), groups)
    check("no sample projects", browser.get("/api/projects").json().get("projects", []) == [])
    check("no built-in datasets (their endpoint is gone)", browser.get("/api/datasets").status_code == 404)

    print("\nUpload a new dataset")
    csv = b"region,product,revenue,units\nNorth,Widget,1200,10\nSouth,Widget,800,7\nNorth,Gadget,1500,5\nEast,Gadget,600,4\n"
    upload = browser.post("/api/catalog/upload", files={"file": ("Quarterly Sales.csv", io.BytesIO(csv), "text/csv")})
    check("CSV upload accepted", upload.status_code == 201, upload.text[:300])
    name = upload.json().get("name") if upload.status_code == 201 else None
    listed = [d.get("name") for d in browser.get("/api/explorer/datasets").json().get("datasets", [])]
    check("dataset appears in the library", name in listed, listed)
    rows = browser.get(f"/api/explorer/{name}/rows").json() if name else {}
    check("rows are readable", rows.get("total") == 4 or len(rows.get("rows", [])) == 4, str(rows)[:200])
    import pandas as pd

    sheet = io.BytesIO()
    pd.DataFrame({"company": ["Acme", "Globex", "Initech"], "industry": ["Retail", "Energy", "Software"],
                  "employees": [120, 5400, 860]}).to_excel(sheet, index=False)
    excel = browser.post("/api/catalog/upload", files={"file": (
        "CRM Datacard.xlsx", io.BytesIO(sheet.getvalue()), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    check("Excel datacard upload accepted", excel.status_code == 201, excel.text[:300])
    if excel.status_code == 201:
        excel_rows = browser.get(f"/api/explorer/{excel.json()['name']}/rows").json()
        check("datacard rows are filled in with their columns",
              len(excel_rows.get("rows", [])) == 3
              and {"company", "industry", "employees"} <= {c["name"] for c in excel_rows.get("columns", [])},
              str(excel_rows)[:300])
    bad = browser.post("/api/catalog/upload", files={"file": ("evil.exe", io.BytesIO(b"MZ"), "application/octet-stream")})
    check("disallowed file type is refused", bad.status_code in (400, 415, 422), bad.status_code)
    if name:
        original = browser.get(f"/api/catalog/{name}/original")
        check("the original file is kept unchanged and downloadable", original.status_code == 200 and original.content == csv,
              original.status_code)
        compare = browser.get(f"/api/catalog/{name}/compare?rows=2").json()
        check("original vs standardized view answers",
              (compare.get("original") or {}).get("columns") == ["region", "product", "revenue", "units"], str(compare)[:200])
    scan = browser.post("/api/catalog/upload", files={"file": ("scan.csv", io.BytesIO(b"%PDF-1.7 scan"), "text/csv")})
    check("a PDF named .csv is refused honestly (no OCR claimed)", scan.status_code == 400 and "OCR" in scan.text, scan.text[:200])
    jobs = browser.get("/api/catalog/jobs").json().get("jobs", [])
    check("import history lists completed and failed jobs with their stage",
          {"completed", "failed"} <= {j["status"] for j in jobs}
          and any(j["status"] == "failed" and (j.get("error") or {}).get("stage") == "validating" for j in jobs), str(jobs)[:300])

    print("\nSecond person (user) and data isolation")
    invite = browser.post("/api/admin/invites", json={"name": "Tom", "role": "user", "email": TOM_EMAIL})
    check("admin creates an invite for Tom's address", invite.status_code == 201, invite.text[:200])
    check("the invite is emailed to Tom", emailed_link("invite", TOM_EMAIL) == invite.json().get("url"))
    tom = client()
    accepted = tom.post("/api/auth/onboarding/accept",
                        json={"token": token_of(invite.json()["url"]), "email": TOM_EMAIL, "password": PASSWORD_TOM})
    check("Tom accepts and is signed in", accepted.status_code == 200 and tom.get("/api/session").status_code == 200,
          accepted.text[:200])
    check("Tom is a user", tom.get("/api/session").json()["user"]["role"] == "user")
    tom_sets = [d.get("name") for d in tom.get("/api/explorer/datasets").json().get("datasets", [])]
    check("Tom cannot see the admin's private upload", name not in tom_sets, tom_sets)
    check("Tom cannot read its rows by name", tom.get(f"/api/explorer/{name}/rows").status_code in (403, 404))
    tom_suggestions = tom.get("/api/suggestions").json().get("groups", [])
    check("Tom's start screen is empty: no suggestions from the admin's datacards", tom_suggestions == [], tom_suggestions)
    own_suggestions = browser.get("/api/suggestions").json().get("groups", [])
    check("the uploader's start screen fills in from their own datacards", {g["dataset"] for g in own_suggestions} >= {name}, own_suggestions)
    check("Tom cannot open the admin console", tom.get("/api/admin/overview").status_code == 403)
    check("Tom cannot create invites", tom.post("/api/admin/invites", json={"name": "X", "role": "admin"}).status_code == 403)
    check("a user cannot open the agent map (agents:read)", tom.get("/api/admin/agents").status_code == 403)
    check("Tom can open the data catalog, scoped to his own data",
          name not in {d["name"] for d in tom.get("/api/projects").json().get("unassigned", [])})
    tom_up = tom.post("/api/catalog/upload", files={"file": ("tom_pipeline.csv", io.BytesIO(b"deal,amount\nA,10\nB,20\n"), "text/csv")})
    check("Tom uploads his own datacard", tom_up.status_code == 201, tom_up.text[:200])
    tom_name = tom_up.json().get("name", "") if tom_up.status_code == 201 else ""
    admin_sees = {d.get("name") for d in browser.get("/api/explorer/datasets").json().get("datasets", [])}
    check("the admin (boss) does not see Tom's private datacard either", tom_name and tom_name not in admin_sees)
    check("nor in the admin's start-screen suggestions",
          tom_name not in {g["dataset"] for g in browser.get("/api/suggestions").json().get("groups", [])})
    thread = browser.post("/api/threads/create", json={"messages": []}).json()["id"]
    check("Tom cannot open the admin's conversation", tom.get(f"/api/threads/get/{thread}").status_code == 404)

    print("\nRoles, password links, sign-out")
    promote = browser.patch(f"/api/admin/users/{TOM_EMAIL}", json={"role": "admin"})
    check("the manager makes Tom an admin", promote.status_code == 200, promote.text[:200])
    time.sleep(11)  # backend trusts a verified session for 10 s
    check("an admin can read the admin console", tom.get("/api/admin/overview").status_code == 200)
    check("an admin cannot change the manager",
          tom.patch(f"/api/admin/users/{admin_email}", json={"role": "user"}).status_code == 403)
    reset = browser.post(f"/api/admin/users/{TOM_EMAIL}/reset-link")
    check("admin creates a password link", reset.status_code == 201, reset.text[:200])
    done = client().post("/api/auth/onboarding/reset", json={"token": token_of(reset.json()["url"]), "password": PASSWORD_TOM + "-new"})
    check("Tom sets a new password with it", done.status_code == 200, done.text[:200])
    time.sleep(11)
    check("Tom's old session no longer works", tom.get("/api/session").status_code == 401)
    fresh = client()
    login = sign_in(fresh, TOM_EMAIL, PASSWORD_TOM + "-new")
    check("Tom signs in with the new password", login.status_code == 200, login.text[:200])
    wrong = client().post("/api/auth/sign-in/email", json={"email": TOM_EMAIL, "password": "wrong-password-1"})
    check("wrong password is refused", wrong.status_code == 401, wrong.status_code)
    out_resp = fresh.post("/api/auth/sign-out", json={})
    check("sign-out succeeds", out_resp.status_code == 200)
    time.sleep(11)
    check("signed-out session is rejected by the backend", fresh.get("/api/session").status_code == 401)

    print("\nForgot password (emailed link, Better Auth requestPasswordReset / resetPassword)")
    forgot = client()
    asked = forgot.post("/api/auth/request-password-reset", json={"email": TOM_EMAIL, "redirectTo": "/reset-password"})
    unknown = client().post("/api/auth/request-password-reset", json={"email": "nobody.e2e@example.test", "redirectTo": "/reset-password"})
    check("asking for a reset link answers the same for known and unknown emails",
          asked.status_code == unknown.status_code == 200 and asked.json() == unknown.json(), (asked.text, unknown.text))
    time.sleep(0.5)
    landing = open_link(forgot, emailed_link("reset", TOM_EMAIL))
    location = landing.headers.get("location", "")
    check("the emailed link lands on the reset page with a token", landing.status_code in (302, 307) and "/reset-password?token=" in location,
          location)
    token = location.split("token=", 1)[-1].split("&", 1)[0]
    done = forgot.post("/api/auth/reset-password", json={"token": token, "newPassword": PASSWORD_TOM + "-2"})
    check("a new password is set with it", done.status_code == 200, done.text[:200])
    again = client().post("/api/auth/reset-password", json={"token": token, "newPassword": PASSWORD_TOM + "-3"})
    check("the reset link works only once", again.status_code != 200, again.status_code)
    check("the old password no longer works", sign_in(client(), TOM_EMAIL, PASSWORD_TOM + "-new").status_code == 401)
    check("the new password works", sign_in(client(), TOM_EMAIL, PASSWORD_TOM + "-2").status_code == 200)

    print("\nAnyone signs up, confirms their email, and gets a fresh private workspace")
    newbie = client()
    signup = newbie.post("/api/auth/sign-up/email", json={"name": "Nia", "email": NEW_EMAIL, "password": PASSWORD_NEW,
                                                           "callbackURL": "/verify-email"})
    check("a new person creates an account with their email", signup.status_code == 200, signup.text[:200])
    check("sign-up alone gives no session (email not confirmed yet)", newbie.get("/api/session").status_code == 401)
    early = sign_in(client(), NEW_EMAIL, PASSWORD_NEW)
    check("signing in before confirming is refused with EMAIL_NOT_VERIFIED",
          early.status_code == 403 and early.json().get("code") == "EMAIL_NOT_VERIFIED", early.text[:200])
    time.sleep(0.5)
    verified = open_link(newbie, emailed_link("verify", NEW_EMAIL))
    check("the emailed link confirms the address and signs them in",
          verified.status_code in (302, 307) and newbie.get("/api/session").status_code == 200, verified.text[:200])
    me_new = newbie.get("/api/session").json().get("user", {})
    check("new accounts are users, never admins", me_new.get("role") == "user", me_new)
    check("their workspace starts empty (no one else's data)",
          newbie.get("/api/explorer/datasets").json().get("datasets") == [], newbie.get("/api/explorer/datasets").text[:200])
    check("no one else's conversations", newbie.get("/api/threads/get").json().get("threads") == [])
    check("they cannot open the admin console", newbie.get("/api/admin/overview").status_code == 403)
    eve = client().post("/api/auth/sign-up/email", json={"name": "E", "email": "eve.e2e@example.test", "password": PASSWORD_NEW,
                                                          "role": "admin"})
    eve_doc = MongoClient("mongodb://127.0.0.1:27017")[AUTH_DB]["user"].find_one({"email": "eve.e2e@example.test"}) or {}
    check("sign-up cannot choose its own role", eve.status_code == 400 or eve_doc.get("role") in (None, "user"),
          (eve.status_code, eve_doc.get("role")))

    print("\nNo second step: the standard Better Auth email + password flow")
    check("two-factor endpoints do not exist", newbie.post("/api/auth/two-factor/enable", json={"password": PASSWORD_NEW}).status_code == 404)
    check("emailed sign-in codes do not exist",
          client().post("/api/auth/email-otp/send-verification-otp", json={"email": NEW_EMAIL, "type": "sign-in"}).status_code == 404)
    check("there is no MFA reset in the admin console", browser.post(f"/api/admin/users/{NEW_EMAIL}/reset-mfa").status_code in (404, 405))
    check("passkeys are off unless PASSKEYS=true", client().get("/api/auth/passkey/generate-authenticate-options").status_code == 404)

    if with_llm:
        print("\nChat about the new dataset (one real model call)")
        message = {"id": "u1", "role": "user", "content": "What is the total revenue by region?"}
        body = {"runId": "e2e", "messages": [message], "tools": [], "context": [], "threadId": thread}
        events = []
        with browser.stream("POST", "/api/chat", json=body) as response:
            check("chat streams", response.status_code == 200, response.status_code)
            for line in response.iter_lines():
                if line.startswith("data:"):
                    try:
                        events.append(json.loads(line[5:].strip()))
                    except ValueError:
                        pass
        results_by_tool = {}
        names = {e.get("toolCallId"): e.get("toolCallName") for e in events if e.get("type") == "TOOL_CALL_START"}
        for e in events:
            if e.get("type") == "TOOL_CALL_RESULT":
                try:
                    results_by_tool[names.get(e["toolCallId"])] = json.loads(e["content"])
                except (KeyError, ValueError):
                    pass
        query = results_by_tool.get("query_mongodb", {})
        check("question was answered from the uploaded dataset", query.get("ok") is True, str(query)[:300])
        preview = {str(r.get("_id") or r.get("region")): r for r in query.get("preview", [])}
        north = preview.get("North", {})
        value = next((v for k, v in north.items() if k not in ("_id", "region") and isinstance(v, (int, float))), None)
        check("figures are correct (North = 2700)", value == 2700, north)
        check("run finished cleanly", events and events[-1].get("type") == "RUN_FINISHED")


def auth_env():
    return {
        "PORT": str(PORTS["auth"]),
        "MONGODB_URI": "mongodb://127.0.0.1:27017",
        "MONGODB_AUTH_DB": AUTH_DB,
        "MONGODB_APP_DB": APP_DB,
        "FRONTEND_URL": FRONTEND,
        "BETTER_AUTH_SECRET": SECRET,
        "AUTH_INTERNAL_SECRET": INTERNAL,
        "COOKIE_SECURE": "false",
        "SELF_SIGNUP": "true",
        # The standard flow. No SMTP here: emailed links are printed in logs/e2e_auth.log.
        "EMAIL_VERIFICATION": "true",
        "NODE_ENV": "development",
        "SMTP_HOST": "", "SMTP_USER": "", "SMTP_PASS": "",
    }


SECRET = secrets.token_urlsafe(32)
INTERNAL = secrets.token_urlsafe(32)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--admin-email", required=True)
    parser.add_argument("--with-llm", action="store_true")
    parser.add_argument("--keep", action="store_true", help="keep the two e2e databases afterwards")
    parser.add_argument("--skip-build", action="store_true", help="reuse the last frontend build")
    args = parser.parse_args()

    (ROOT / "logs").mkdir(exist_ok=True)
    mongo = MongoClient("mongodb://127.0.0.1:27017", serverSelectionTimeoutMS=3000)
    for name in (APP_DB, AUTH_DB):
        mongo.drop_database(name)

    processes = []
    try:
        processes.append(start("auth", ["node", "src/server.js"], ROOT / "auth-service", auth_env()))
        processes.append(start("backend", [sys.executable, "-m", "uvicorn", "backend.main:app", "--port", str(PORTS["backend"])],
                               ROOT, {
                                   # Explicit, so a cloud MONGODB_URI in .env is never touched.
                                   "MONGODB_URI": "mongodb://127.0.0.1:27017",
                                   "MONGODB_READONLY_URI": "mongodb://127.0.0.1:27017",
                                   "MONGODB_DB": APP_DB,
                                   "AUTH_SERVICE_URL": f"http://127.0.0.1:{PORTS['auth']}",
                                   "AUTH_INTERNAL_SECRET": INTERNAL, "FRONTEND_URL": FRONTEND,
                                   "APP_ENV": "production", "QUERYABLE_LOG_DIR": str(ROOT / "logs" / "e2e"),
                               }))
        # A production build (rewrites are fixed at build time), served with
        # `next start`, so a developer's own `next dev` can keep running.
        npx = "npx.cmd" if os.name == "nt" else "npx"
        front_env = {
            "BACKEND_URL": f"http://127.0.0.1:{PORTS['backend']}",
            "AUTH_URL": f"http://127.0.0.1:{PORTS['auth']}",
            "NEXT_TELEMETRY_DISABLED": "1",
        }
        if not args.skip_build:
            print("Building the frontend (next build)...", flush=True)
            build = subprocess.run([npx, "next", "build"], cwd=ROOT / "openui_test", env={**os.environ, **front_env},
                                   capture_output=True, text=True, encoding="utf-8", errors="replace")
            (ROOT / "logs" / "e2e_build.log").write_text(build.stdout + build.stderr, encoding="utf-8")
            if not check("frontend production build succeeds", build.returncode == 0, "see logs/e2e_build.log"):
                return 1
        processes.append(start("frontend", [npx, "next", "start", "--port", str(PORTS["frontend"])],
                               ROOT / "openui_test", front_env))
        ready = (wait_for(f"http://127.0.0.1:{PORTS['auth']}/healthz", 60)
                 and wait_for(f"http://127.0.0.1:{PORTS['backend']}/api/livez", 90)
                 and wait_for(f"{FRONTEND}/login", 120))
        if not check("all three services started", ready, "see logs/e2e_*.log"):
            return 1
        run_flow(args.admin_email.strip().lower(), args.with_llm)
    finally:
        for process, log in processes:
            stop(process)
            log.close()
        if not args.keep:
            for name in (APP_DB, AUTH_DB):
                mongo.drop_database(name)

    failed = [name for name, ok, _ in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    if failed:
        print("Failed: " + "; ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
