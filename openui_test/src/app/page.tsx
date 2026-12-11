import "@openuidev/react-ui/styles/index.css";

import CloudChat from "@/components/cloud-chat-client";

// Pre-built at build time: <CloudChat> renders only in the browser (ssr: false),
// so the page is a static shell. Signed-out visitors are sent to /login by
// src/proxy.ts (and by custom-worker.js on Cloudflare).

export default function Page() {
  return <CloudChat />;
}
