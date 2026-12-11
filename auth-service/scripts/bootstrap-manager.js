// Promote an account that already exists to Manager (full access), from the server shell.
//
//   node scripts/bootstrap-manager.js --email owner@company.com
//
// This is the one-time bootstrap for a workspace that has accounts but no
// Manager (for example after upgrading from an earlier role model). It is
// deliberately not reachable over HTTP: whoever can run it already has shell
// access to the server and its database credentials.
//
// It refuses to run when a Manager already exists; from then on Managers are
// appointed in the admin console by an existing Manager.
// Pass --force only to recover a workspace whose Managers are all locked out.
//
// For a brand-new workspace with no accounts, use scripts/invite-admin.js.

import { MongoClient } from "mongodb";

import { LEGACY_ROLES, loadConfig, normalizeRole, TOP_ROLE } from "../src/config.js";
import { Onboarding } from "../src/onboarding.js";

function arg(name) {
  const index = process.argv.indexOf(`--${name}`);
  return index > -1 ? process.argv[index + 1] : undefined;
}

const email = String(arg("email") ?? "").trim().toLowerCase();
const force = process.argv.includes("--force");
if (!email || !email.includes("@")) {
  console.error("Usage: node scripts/bootstrap-manager.js --email address [--force]");
  process.exit(2);
}

const config = loadConfig();
const client = new MongoClient(config.mongodbUri, { serverSelectionTimeoutMS: 5000 });
let exitCode = 0;
try {
  await client.connect();
  const db = client.db(config.authDb);
  const users = db.collection("user");
  const onboarding = new Onboarding(db, config);

  const user = await users.findOne({ email });
  if (!user) {
    console.error(`No account with the email ${email}. Create it first (invite link), then run this again.`);
    exitCode = 1;
  } else if (user.banned) {
    console.error(`${email} is suspended. Reactivate the account before promoting it.`);
    exitCode = 1;
  } else if (normalizeRole(user.role) === TOP_ROLE) {
    console.log(`${email} is already a Manager. Nothing changed.`);
  } else {
    // Also count records the service has not migrated yet (e.g. "super_admin").
    const topNames = [TOP_ROLE, ...Object.keys(LEGACY_ROLES).filter((name) => LEGACY_ROLES[name] === TOP_ROLE)];
    const existing = await users.countDocuments({ role: { $in: topNames }, banned: { $ne: true } });
    if (existing > 0 && !force) {
      console.error(`This workspace already has ${existing} Manager(s). Ask one of them to change the role in the admin console.`);
      console.error("Use --force only to recover a workspace whose Managers are locked out.");
      exitCode = 1;
    } else {
      await users.updateOne({ _id: user._id }, { $set: { role: TOP_ROLE, updatedAt: new Date() } });
      await onboarding.record("user.role", {
        email,
        actor: "server-shell",
        details: { from: normalizeRole(user.role), role: TOP_ROLE, bootstrap: true, forced: force },
      });
      console.log(`${email} is now a Manager (was ${normalizeRole(user.role)}).`);
    }
  }
} finally {
  await client.close();
}
process.exit(exitCode);
