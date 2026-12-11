import { analyticsProxy } from "../../../../analytics-proxy.mjs";

// Product analytics relay for the Node.js server (local and Docker). On
// Cloudflare the Worker answers /ingest/* before Next.js (custom-worker.js).
// See analytics-proxy.mjs for what is and is not forwarded.

export const dynamic = "force-dynamic";

async function relay(request: Request): Promise<Response> {
  const forwarded = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim() || null;
  const response = await analyticsProxy(request, { host: process.env.POSTHOG_HOST, clientIp: forwarded });
  return response ?? new Response(null, { status: 404 });
}

export const GET = relay;
export const POST = relay;
export const OPTIONS = relay;
