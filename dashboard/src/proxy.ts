import { NextResponse, type NextRequest } from "next/server";
import { createServerClient } from "@supabase/ssr";
import { supabaseAnonKey, supabaseConfigured, supabaseUrl } from "@/lib/env";

/**
 * Optimistic check only (per Next.js guidance): refresh the Supabase session cookie and send visitors
 * without a session to /login. Authoritative checks happen in lib/dal.ts and in the backend API.
 */
export async function proxy(request: NextRequest) {
  const response = NextResponse.next({ request });
  if (!supabaseConfigured) {
    return NextResponse.redirect(new URL("/login", request.url));
  }
  const supabase = createServerClient(supabaseUrl, supabaseAnonKey, {
    cookies: {
      getAll: () => request.cookies.getAll(),
      setAll: (toSet) => toSet.forEach(({ name, value, options }) => response.cookies.set(name, value, options)),
    },
  });
  const { data } = await supabase.auth.getClaims();
  if (!data?.claims) {
    return NextResponse.redirect(new URL("/login", request.url));
  }
  return response;
}

export const config = {
  // Everything except the login page, Next internals and static files.
  matcher: ["/((?!login|_next/static|_next/image|favicon.ico|.*\\.(?:svg|png|jpg|woff2?)$).*)"],
};
