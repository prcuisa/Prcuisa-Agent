// Public values (safe in the browser): Supabase URL + publishable/anon key. Never put service keys here.
export const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL ?? "";
export const supabaseAnonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? "";

// HTTPS is required, except for a local Auth server (Supabase CLI or the E2E test double) on loopback.
const LOCAL_AUTH = /^http:\/\/(localhost|127\.0\.0\.1)(:\d+)?(\/|$)/;
export const supabaseConfigured =
  (supabaseUrl.startsWith("https://") || LOCAL_AUTH.test(supabaseUrl)) && supabaseAnonKey.length > 20;
