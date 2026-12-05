import "server-only";
import { redirect } from "next/navigation";
import { supabaseConfigured } from "@/lib/env";
import { createSupabaseServerClient } from "@/lib/supabase/server";

export type CurrentUser = { id: string; email: string | null; mfaVerified: boolean };

/**
 * Data Access Layer: the authoritative session check. proxy.ts only does an optimistic cookie check;
 * every data read must go through here (and the FastAPI backend re-verifies the JWT and role).
 */
export async function getCurrentUser(): Promise<CurrentUser> {
  if (!supabaseConfigured) redirect("/login");
  const supabase = await createSupabaseServerClient();
  const { data, error } = await supabase.auth.getUser(); // validates the token with Supabase Auth
  if (error || !data.user) redirect("/login");
  const { data: aal } = await supabase.auth.mfa.getAuthenticatorAssuranceLevel();
  return { id: data.user.id, email: data.user.email ?? null, mfaVerified: aal?.currentLevel === "aal2" };
}
