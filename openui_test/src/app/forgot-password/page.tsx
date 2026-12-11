"use client";

import { Suspense } from "react";

import { AuthScreen } from "@/components/auth-screen";
import { ClientOnly } from "@/components/client-only";

export default function ForgotPasswordPage() {
  return (
    <ClientOnly>
      <Suspense>
        <AuthScreen initialMode="forgot" />
      </Suspense>
    </ClientOnly>
  );
}
