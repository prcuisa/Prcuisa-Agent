import { API_URL } from "@/lib/api";
import { createSupabaseServerClient } from "@/lib/supabase/server";
import { supabaseConfigured } from "@/lib/env";

// Relays the backend's change stream to the browser with the user's token attached server-side, so the
// browser never needs the backend's address. The backend ends the stream when the token expires; the
// browser's EventSource then reconnects and this handler forwards the refreshed token.
export async function GET(request: Request) {
  if (!supabaseConfigured) return new Response("unauthorized", { status: 401 });
  const supabase = await createSupabaseServerClient();
  const { data: user } = await supabase.auth.getUser();
  const { data } = await supabase.auth.getSession();
  if (!user.user || !data.session) return new Response("unauthorized", { status: 401 });
  let upstream: Response;
  try {
    upstream = await fetch(`${API_URL}/api/v1/events`, {
      headers: { Authorization: `Bearer ${data.session.access_token}`, Accept: "text/event-stream" },
      signal: request.signal,
      cache: "no-store",
    });
  } catch {
    return new Response("backend unreachable", { status: 502 });
  }
  if (!upstream.ok || !upstream.body) return new Response("upstream error", { status: upstream.status || 502 });
  return new Response(upstream.body, {
    headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no" },
  });
}
