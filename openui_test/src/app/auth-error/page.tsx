"use client";

import { ClientOnly } from "@/components/client-only";
import { AuthErrorScreen } from "@/components/auth-pages";

export default function AuthErrorPage() {
  return (
    <ClientOnly>
      <AuthErrorScreen />
    </ClientOnly>
  );
}
