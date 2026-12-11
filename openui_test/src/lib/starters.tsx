import type { ReactNode } from "react";
import { PromptTemplate } from "@openuidev/react-ui";

export const BRAND_LOGOS = {
  LIGHT: "/queryable-logo-light.svg",
  DARK: "/queryable-logo-dark.svg",
};

/*
 * A fresh workspace shows nothing under the chat box. Suggestions appear only
 * once the user has data: they are built from the columns of their own
 * datasets (GET /api/suggestions) in cloud-chat.tsx.
 */
export const PROMPT_TEMPLATES: PromptTemplate[] = [];

export const STARTERS: { displayText: string; prompt: string; icon: ReactNode }[] = [];
