// Outgoing email: the links for verifying an address, resetting a password and
// accepting an invite. Sent through Brevo's HTTPS API when BREVO_API_KEY is set
// (works on hosts that block SMTP, like Render's free plan), otherwise SMTP
// (e.g. Gmail with an app password).
//
// Without either, and only outside production, the link is
// printed in this service's console so local testing works. In production a
// missing SMTP configuration turns the emailed links off (see loadConfig).
// Credentials stay in this process; nothing here is ever sent to a browser.

import nodemailer from "nodemailer";

const APP_NAME = "Queryable Chatbot";

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
}

function transportFor(smtp, extra = {}) {
  return nodemailer.createTransport({
    host: smtp.host,
    port: smtp.port,
    secure: smtp.port === 465,
    requireTLS: smtp.port !== 465,
    auth: { user: smtp.user, pass: smtp.pass },
    ...extra,
  });
}

// Logs in to the SMTP server once (sends nothing). Returns null when it works,
// otherwise the reason, so the service can stop offering emailed links instead
// of telling people a link is on its way when it can never arrive.
export async function checkSmtp(smtp) {
  const transport = transportFor(smtp, { connectionTimeout: 10_000, greetingTimeout: 10_000 });
  try {
    await transport.verify();
    return null;
  } catch (error) {
    return error?.message?.split("\n")[0] || String(error);
  } finally {
    transport.close();
  }
}

const BREVO_API = "https://api.brevo.com/v3";

function brevoHeaders(brevo) {
  return { "api-key": brevo.apiKey, accept: "application/json", "content-type": "application/json" };
}

// Checks the Brevo key once (sends nothing). Returns null when it works, otherwise the reason.
export async function checkBrevo(brevo, fetchImpl = fetch) {
  try {
    const response = await fetchImpl(`${BREVO_API}/account`, { headers: brevoHeaders(brevo), signal: AbortSignal.timeout(10_000) });
    return response.ok ? null : `Brevo answered ${response.status} (check BREVO_API_KEY)`;
  } catch (error) {
    return error?.message || String(error);
  }
}

/** Send one email through Brevo. Throws when Brevo refuses it. */
export async function sendWithBrevo(brevo, { to, name, subject, text, html }, fetchImpl = fetch) {
  const response = await fetchImpl(`${BREVO_API}/smtp/email`, {
    method: "POST",
    headers: brevoHeaders(brevo),
    body: JSON.stringify({
      sender: brevo.from,
      to: [name ? { email: to, name } : { email: to }],
      subject,
      textContent: text,
      htmlContent: html,
    }),
    signal: AbortSignal.timeout(15_000),
  });
  if (!response.ok) {
    const detail = await response.text().catch(() => "");
    throw new Error(`Brevo refused the email (${response.status}): ${detail.slice(0, 200)}`);
  }
}

function duration(minutes) {
  const value = Number(minutes) || 0;
  if (value >= 120 && value % 60 === 0) return `${value / 60} hours`;
  if (value === 60) return "1 hour";
  return `${value} minutes`;
}

// What each kind of link email says. Text only: nothing here is user-controlled HTML.
const LINKS = {
  verify: {
    subject: `Confirm your email address for ${APP_NAME}`,
    heading: "Confirm your email address",
    intro: "Click the button to confirm this is your address and finish signing in.",
    button: "Confirm email address",
    ignore: "If you didn't create an account, you can ignore this email.",
  },
  reset: {
    subject: `Reset your ${APP_NAME} password`,
    heading: "Reset your password",
    intro: "Click the button to choose a new password. Your other devices will be signed out.",
    button: "Choose a new password",
    ignore: "If you didn't ask for this, you can ignore this email; your password stays the same.",
  },
  invite: {
    subject: `You're invited to ${APP_NAME}`,
    heading: "You're invited",
    intro: "An administrator invited you. Click the button to create your account and choose your password.",
    button: "Accept the invitation",
    ignore: "If you weren't expecting this, you can ignore this email.",
  },
};

export function linkEmail({ kind, name, url, minutes }) {
  const copy = LINKS[kind];
  if (!copy) throw new Error(`Unknown email kind: ${kind}`);
  const hello = name ? `Hi ${name},` : "Hi,";
  const expires = `This link works once and expires in ${duration(minutes)}.`;
  return {
    subject: copy.subject,
    text: `${hello}\n\n${copy.intro}\n\n${url}\n\n${expires}\n${copy.ignore}`,
    html: `<div style="font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;max-width:460px;margin:auto;padding:24px;color:#16181d">
<p style="margin:0 0 18px;font-size:15px;font-weight:700">${escapeHtml(APP_NAME)}</p>
<p style="margin:0 0 8px;font-size:20px;font-weight:700">${escapeHtml(copy.heading)}</p>
<p style="margin:0 0 6px;color:#5b616e">${escapeHtml(hello)}</p>
<p style="margin:0 0 22px;color:#5b616e">${escapeHtml(copy.intro)}</p>
<p style="margin:0 0 22px"><a href="${escapeHtml(url)}" style="display:inline-block;padding:11px 18px;border-radius:8px;background:#16181d;color:#ffffff;text-decoration:none;font-weight:600">${escapeHtml(copy.button)}</a></p>
<p style="margin:0 0 6px;color:#5b616e;font-size:13px">${escapeHtml(expires)}</p>
<p style="margin:0 0 14px;color:#5b616e;font-size:13px">${escapeHtml(copy.ignore)}</p>
<p style="margin:0;color:#8a909c;font-size:12px;word-break:break-all">If the button doesn't work, paste this into your browser:<br>${escapeHtml(url)}</p></div>`,
  };
}

/** `{ link }`: send one of the link emails above. */
export function createMailer(config) {
  const { brevo, smtp } = config;
  const transport = !brevo && smtp ? transportFor(smtp) : null;

  const link = config.sendLink // tests inject a fake
    ?? (brevo
      ? async (message) => {
        await sendWithBrevo(brevo, { to: message.to, name: message.name, ...linkEmail(message) }, config.fetch);
      }
      : transport
      ? async (message) => {
        const { subject, text, html } = linkEmail(message);
        await transport.sendMail({ from: smtp.from, to: message.to, subject, text, html });
      }
      : async ({ kind, to, url }) => {
        console.log(`[dev email] ${kind} link for ${to}: ${url}  (set BREVO_API_KEY or SMTP_* in auth-service/.env to send real emails)`);
      });

  return { link };
}
