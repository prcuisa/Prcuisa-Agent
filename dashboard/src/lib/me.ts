import "server-only";
import { cache } from "react";
import { apiGet } from "@/lib/api";
import type { Me } from "@/lib/types";

/** The caller's role in the organization as the backend sees it (once per request). */
export const getMe = cache(() => apiGet<Me>("/me"));
