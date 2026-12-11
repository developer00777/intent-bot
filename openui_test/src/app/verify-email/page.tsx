"use client";

import { ClientOnly } from "@/components/client-only";
import { VerifyEmailScreen } from "@/components/auth-pages";

export default function VerifyEmailPage() {
  return (
    <ClientOnly>
      <VerifyEmailScreen />
    </ClientOnly>
  );
}
