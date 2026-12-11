// Invite links (account creation) and password links (resets), shared by an
// administrator directly with the person or, when the invite names an address
// and mail can be sent, emailed to them. Also the sign-in event log.
//
// Tokens are 256-bit random values. Only their SHA-256 is stored, every link
// is single use and expires. The token travels in the URL fragment (#...), so
// it never reaches server logs or Referer headers.

import { createHash, randomBytes } from "node:crypto";

import { ObjectId } from "mongodb";

import { LEGACY_ROLES, MAX_PASSWORD, MIN_PASSWORD, ROLES } from "./config.js";

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export function hashToken(token) {
  return createHash("sha256").update(token, "utf8").digest("hex");
}

function newToken() {
  return randomBytes(32).toString("base64url");
}

export class OnboardingError extends Error {
  constructor(status, code, message) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

export function validateEmail(value) {
  const email = String(value ?? "").trim().toLowerCase();
  if (!email || email.length > 254 || !EMAIL.test(email)) {
    throw new OnboardingError(422, "invalid_email", "Enter a valid email address.");
  }
  return email;
}

export function validatePassword(value) {
  const password = String(value ?? "");
  if (password.length < MIN_PASSWORD) {
    throw new OnboardingError(422, "weak_password", `Use at least ${MIN_PASSWORD} characters.`);
  }
  if (password.length > MAX_PASSWORD) {
    throw new OnboardingError(422, "password_too_long", `Use at most ${MAX_PASSWORD} characters.`);
  }
  return password;
}

function cleanName(value) {
  return String(value ?? "").replace(/\s+/g, " ").trim().slice(0, 80);
}

export class Onboarding {
  constructor(db, config) {
    this.config = config;
    this.invites = db.collection("qc_invitations");
    this.resetLinks = db.collection("qc_password_links");
    this.failures = db.collection("qc_login_failures");
    this.events = db.collection("qc_auth_events");
  }

  async ensureIndexes() {
    await this.invites.createIndex({ token_hash: 1 }, { unique: true });
    await this.invites.createIndex({ created_at: -1 });
    await this.resetLinks.createIndex({ token_hash: 1 }, { unique: true });
    // Expired, unused links are removed by MongoDB a day after they lapse.
    await this.resetLinks.createIndex({ expires_at: 1 }, { expireAfterSeconds: 86400 });
    await this.failures.createIndex({ email: 1 }, { unique: true });
    await this.failures.createIndex({ updated_at: 1 }, { expireAfterSeconds: 86400 });
    await this.events.createIndex({ at: 1 }, { expireAfterSeconds: 90 * 86400 });
    await this.events.createIndex({ email: 1, at: -1 });
    await this.events.createIndex({ action: 1, at: -1 });
  }

  /** Rename roles from the three-role model on open invites. Safe on every start. */
  async migrateRoles() {
    for (const [from, to] of Object.entries(LEGACY_ROLES)) {
      await this.invites.updateMany({ role: from }, { $set: { role: to } });
    }
  }

  // ---------------- sign-in activity (admin console) ----------------

  static dayStart(value, addDays = 0) {
    if (!value) return null;
    const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value));
    if (!match) throw new OnboardingError(400, "bad_request", "Dates must look like 2026-12-31.");
    return new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]) + addDays));
  }

  /** One page of events, newest first. Filters: email, action ("login." = every login event), dates. */
  async listEvents({ page = 1, pageSize = 50, email, action, dateFrom, dateTo } = {}) {
    const size = Math.max(1, Math.min(200, Number.parseInt(pageSize, 10) || 50));
    const current = Math.max(1, Number.parseInt(page, 10) || 1);
    const query = {};
    if (email) {
      const value = String(email).trim().toLowerCase().slice(0, 254);
      query.$or = [{ email: value }, { actor: value }];
    }
    if (action) {
      const value = String(action).trim().slice(0, 60);
      query.action = value.endsWith(".")
        ? { $regex: "^" + value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") }
        : value;
    }
    const from = Onboarding.dayStart(dateFrom);
    const to = Onboarding.dayStart(dateTo, 1);
    if (from || to) query.at = { ...(from ? { $gte: from } : {}), ...(to ? { $lt: to } : {}) };
    const total = await this.events.countDocuments(query);
    const docs = await this.events.find(query).sort({ at: -1 }).skip((current - 1) * size).limit(size).toArray();
    return {
      events: docs.map((doc) => ({
        id: String(doc._id),
        at: doc.at?.toISOString?.() ?? null,
        action: doc.action,
        email: doc.email ?? null,
        actor: doc.actor ?? null,
        ip: doc.ip ?? null,
        details: doc.details ?? {},
      })),
      total,
      page: current,
      page_size: size,
      pages: Math.max(1, Math.ceil(total / size)),
      actions: (await this.events.distinct("action")).filter(Boolean).sort(),
    };
  }

  /** Sign-ins, failures, lockouts and registrations per UTC day (aggregated in MongoDB). */
  async summarizeEvents(days) {
    const span = Math.max(1, Math.min(180, Number.parseInt(days, 10) || 30));
    const today = new Date();
    const start = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() - (span - 1)));
    const groups = {
      success: ["login.success", "login.passkey", "login.sso"],
      failed: ["login.failed"],
      lockouts: ["login.lockout"],
      signups: ["signup", "invite.accept"],
      resets: ["password_link.use", "password.reset"],
      verified: ["email.verified"],
    };
    const wanted = Object.values(groups).flat();
    const rows = await this.events.aggregate([
      { $match: { at: { $gte: start }, action: { $in: wanted } } },
      { $group: { _id: { day: { $dateToString: { format: "%Y-%m-%d", date: "$at", timezone: "UTC" } }, action: "$action" }, n: { $sum: 1 } } },
    ]).toArray();
    const keyOf = (action) => Object.keys(groups).find((key) => groups[key].includes(action));
    const byDay = new Map();
    const totals = Object.fromEntries(Object.keys(groups).map((key) => [key, 0]));
    for (const row of rows) {
      const key = keyOf(row._id.action);
      const day = byDay.get(row._id.day) ?? {};
      day[key] = (day[key] ?? 0) + row.n;
      byDay.set(row._id.day, day);
      totals[key] += row.n;
    }
    const series = [];
    for (let offset = 0; offset < span; offset += 1) {
      const day = new Date(start.getTime() + offset * 86400000).toISOString().slice(0, 10);
      series.push({ day, ...Object.fromEntries(Object.keys(groups).map((key) => [key, byDay.get(day)?.[key] ?? 0])) });
    }
    const distinct = await this.events.distinct("email", { at: { $gte: start }, action: { $in: groups.success }, email: { $ne: null } });
    return { ...totals, distinct_sign_ins: distinct.length, series };
  }

  /** Security event log. Never stores passwords or tokens. */
  async record(action, { email = null, actor = null, ip = null, details = {} } = {}) {
    try {
      await this.events.insertOne({ at: new Date(), action, email, actor, ip, details });
    } catch {
      // Logging must never break sign-in.
    }
  }

  // ---------------- invites ----------------

  /** `email` (optional) binds the invite to one address: only that address can accept it. */
  async createInvite({ name, role, createdBy, email = null }) {
    const displayName = cleanName(name);
    if (!displayName) throw new OnboardingError(422, "invalid_name", "Enter the person's name.");
    if (!ROLES.includes(role)) throw new OnboardingError(422, "invalid_role", "Unknown role.");
    const boundEmail = email ? validateEmail(email) : null;
    const token = newToken();
    const now = new Date();
    const doc = {
      token_hash: hashToken(token),
      name: displayName,
      role,
      email: boundEmail,
      created_by: createdBy,
      created_at: now,
      expires_at: new Date(now.getTime() + this.config.inviteHours * 3600 * 1000),
      accepted_at: null,
      accepted_email: null,
      revoked_at: null,
    };
    const { insertedId } = await this.invites.insertOne(doc);
    await this.record("invite.create", { actor: createdBy, email: boundEmail, details: { role, name: displayName } });
    return {
      id: String(insertedId),
      name: displayName,
      role,
      email: boundEmail,
      expires_at: doc.expires_at.toISOString(),
      url: `${this.config.frontendUrl}/invite#${token}`,
    };
  }

  async listInvites() {
    const docs = await this.invites.find({}, { projection: { token_hash: 0 } })
      .sort({ created_at: -1 }).limit(200).toArray();
    const now = Date.now();
    return docs.map((doc) => ({
      id: String(doc._id),
      name: doc.name,
      role: doc.role,
      email: doc.email ?? null,
      created_by: doc.created_by,
      created_at: doc.created_at?.toISOString?.() ?? null,
      expires_at: doc.expires_at?.toISOString?.() ?? null,
      accepted_email: doc.accepted_email,
      status: doc.revoked_at ? "revoked" : doc.accepted_at ? "accepted"
        : doc.expires_at.getTime() <= now ? "expired" : "pending",
    }));
  }

  async revokeInvite(id, actor) {
    let _id;
    try {
      _id = new ObjectId(String(id));
    } catch {
      throw new OnboardingError(404, "not_found", "Invite not found.");
    }
    const result = await this.invites.updateOne(
      { _id, accepted_at: null, revoked_at: null },
      { $set: { revoked_at: new Date() } },
    );
    if (!result.modifiedCount) throw new OnboardingError(404, "not_found", "No open invite with that id.");
    await this.record("invite.revoke", { actor, details: { id: String(id) } });
  }

  async inspectInvite(token) {
    const doc = await this.invites.findOne({
      token_hash: hashToken(String(token ?? "")),
      accepted_at: null,
      revoked_at: null,
      expires_at: { $gt: new Date() },
    });
    if (!doc) throw new OnboardingError(404, "invalid_invite", "This invite link is invalid, used or expired.");
    return { name: doc.name, role: doc.role, email: doc.email ?? null, expires_at: doc.expires_at.toISOString() };
  }

  /** Atomically claim an invite so a link can never create two accounts. */
  async claimInvite(token, email) {
    const doc = await this.invites.findOneAndUpdate(
      {
        token_hash: hashToken(String(token ?? "")),
        accepted_at: null,
        revoked_at: null,
        expires_at: { $gt: new Date() },
        // An invite sent to one address can only be accepted with that address.
        $or: [{ email: null }, { email: { $exists: false } }, { email }],
      },
      { $set: { accepted_at: new Date(), accepted_email: email } },
      { returnDocument: "after" },
    );
    if (!doc) {
      // Whoever holds the link already sees the address it was sent to, so
      // saying "wrong address" tells them nothing new and is far clearer.
      const open = await this.invites.findOne({
        token_hash: hashToken(String(token ?? "")), accepted_at: null, revoked_at: null, expires_at: { $gt: new Date() },
      });
      if (open?.email && open.email !== email) {
        throw new OnboardingError(403, "invite_email_mismatch", "This invitation was sent to a different email address. Use that address.");
      }
      throw new OnboardingError(404, "invalid_invite", "This invite link is invalid, used or expired.");
    }
    return doc;
  }

  async releaseInvite(id) {
    await this.invites.updateOne({ _id: id }, { $set: { accepted_at: null, accepted_email: null } });
  }

  // ---------------- password links ----------------

  async createResetLink({ userId, email, createdBy }) {
    const token = newToken();
    const now = new Date();
    // A new link replaces any older unused one for the same person.
    await this.resetLinks.deleteMany({ user_id: userId, used_at: null });
    await this.resetLinks.insertOne({
      token_hash: hashToken(token),
      user_id: userId,
      email,
      created_by: createdBy,
      created_at: now,
      expires_at: new Date(now.getTime() + this.config.resetLinkHours * 3600 * 1000),
      used_at: null,
    });
    await this.record("password_link.create", { email, actor: createdBy });
    return {
      email,
      expires_at: new Date(now.getTime() + this.config.resetLinkHours * 3600 * 1000).toISOString(),
      url: `${this.config.frontendUrl}/reset-password#${token}`,
    };
  }

  async inspectResetLink(token) {
    const doc = await this.resetLinks.findOne({
      token_hash: hashToken(String(token ?? "")),
      used_at: null,
      expires_at: { $gt: new Date() },
    });
    if (!doc) throw new OnboardingError(404, "invalid_link", "This password link is invalid, used or expired.");
    return { email: doc.email, expires_at: doc.expires_at.toISOString() };
  }

  async claimResetLink(token) {
    const doc = await this.resetLinks.findOneAndUpdate(
      { token_hash: hashToken(String(token ?? "")), used_at: null, expires_at: { $gt: new Date() } },
      { $set: { used_at: new Date() } },
      { returnDocument: "after" },
    );
    if (!doc) throw new OnboardingError(404, "invalid_link", "This password link is invalid, used or expired.");
    return doc;
  }

  async releaseResetLink(id) {
    await this.resetLinks.updateOne({ _id: id }, { $set: { used_at: null } });
  }

  // ---------------- per-account lockout ----------------
  // Better Auth limits sign-in attempts per IP address. This adds a limit per
  // account across all addresses, which stops guessing from rotating IPs.

  async lockedFor(email) {
    const doc = await this.failures.findOne({ email });
    if (!doc?.locked_until) return 0;
    const remaining = Math.ceil((doc.locked_until.getTime() - Date.now()) / 1000);
    return remaining > 0 ? remaining : 0;
  }

  async registerFailure(email) {
    const now = new Date();
    const windowStart = new Date(now.getTime() - this.config.loginLockoutMinutes * 60 * 1000);
    const doc = await this.failures.findOne({ email });
    const fresh = !doc || doc.first_at < windowStart;
    const count = fresh ? 1 : doc.count + 1;
    const update = { count, first_at: fresh ? now : doc.first_at, updated_at: now, locked_until: null };
    if (count >= this.config.loginMaxFailures) {
      update.locked_until = new Date(now.getTime() + this.config.loginLockoutMinutes * 60 * 1000);
    }
    await this.failures.updateOne({ email }, { $set: update }, { upsert: true });
    return Boolean(update.locked_until);
  }

  async clearFailures(email) {
    await this.failures.deleteOne({ email });
  }
}

export { cleanName };
