import { ShieldAlert, ShieldCheck } from "lucide-react";
import { getCurrentUser } from "@/lib/dal";

export async function UserBadge() {
  const user = await getCurrentUser();
  return (
    <div className="flex items-center gap-2 text-sm">
      {user.mfaVerified ? (
        <ShieldCheck className="size-4 text-success" aria-label="MFA verified" />
      ) : (
        <ShieldAlert className="size-4 text-warning" aria-label="MFA not verified: admin actions disabled" />
      )}
      <span className="max-w-48 truncate text-muted-foreground">{user.email}</span>
    </div>
  );
}
