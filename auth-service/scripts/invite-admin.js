// Create a one-time invite link from the server shell.
// This is how the very first account, the first Manager, is created: there
// is no public way to become an administrator, and the first person to register
// is never promoted automatically.
//
//   node scripts/invite-admin.js --name "Santhosh"                      (role manager)
//   node scripts/invite-admin.js --name "Tom" --role user
//   node scripts/invite-admin.js --name "Ana" --email ana@company.com   (only that address can accept)
//
// To promote an account that already exists, use scripts/bootstrap-manager.js.
//
// Share the printed link with the person directly. They open it, enter their
// own email address and choose their own password. Nothing secret is printed
// except the link itself, which works once and expires (INVITE_HOURS).

import { MongoClient } from "mongodb";

import { loadConfig, ROLES } from "../src/config.js";
import { Onboarding } from "../src/onboarding.js";

function arg(name, fallback = undefined) {
  const index = process.argv.indexOf(`--${name}`);
  return index > -1 ? process.argv[index + 1] : fallback;
}

const name = arg("name");
const role = arg("role", "manager");
const email = arg("email", null);
if (!name) {
  console.error(`Usage: node scripts/invite-admin.js --name "Full Name" [--role ${ROLES.join("|")}] [--email address]`);
  process.exit(2);
}
if (!ROLES.includes(role)) {
  console.error(`Unknown role "${role}". Use one of: ${ROLES.join(", ")}`);
  process.exit(2);
}

const config = loadConfig();
const client = new MongoClient(config.mongodbUri, { serverSelectionTimeoutMS: 5000 });
try {
  await client.connect();
  const onboarding = new Onboarding(client.db(config.authDb), config);
  await onboarding.ensureIndexes();
  const invite = await onboarding.createInvite({ name, role, email, createdBy: "server-shell" });
  console.log(`Invite for ${invite.name} (${invite.role}), valid until ${invite.expires_at}:`);
  console.log(invite.url);
} finally {
  await client.close();
}
