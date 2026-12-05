// Public values (safe in the browser): Supabase URL + publishable/anon key. Never put service keys here.
export const supabaseUrl = process.env.NEXT_PUBLIC_SUPABASE_URL ?? "";
export const supabaseAnonKey = process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY ?? "";
export const supabaseConfigured = supabaseUrl.startsWith("https://") && supabaseAnonKey.length > 20;
