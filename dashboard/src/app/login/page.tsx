import type { Metadata } from "next";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { supabaseConfigured } from "@/lib/env";
import { LoginForm } from "./login-form";

export const metadata: Metadata = { title: "Sign in" };

export default function LoginPage() {
  return (
    <main className="flex min-h-screen items-center justify-center bg-background p-4">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <p className="font-heading text-sm font-semibold">PRCUISA <span className="text-brand">Agent Studio</span></p>
          <CardTitle className="font-heading text-xl">Sign in</CardTitle>
          <CardDescription>Access is limited to members of PRCUISA Labs.</CardDescription>
        </CardHeader>
        <CardContent>
          {supabaseConfigured ? (
            <LoginForm />
          ) : (
            <div role="status" className="rounded-md border border-warning/40 bg-warning/10 p-3 text-sm">
              Authentication is not configured. Set <code>NEXT_PUBLIC_SUPABASE_URL</code> and{" "}
              <code>NEXT_PUBLIC_SUPABASE_ANON_KEY</code> to enable sign-in.
            </div>
          )}
        </CardContent>
      </Card>
    </main>
  );
}
