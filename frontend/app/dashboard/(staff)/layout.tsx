import type { ReactNode } from "react";

import { AuthProvider } from "@/components/dashboard/AuthProvider";
import { Shell } from "@/components/dashboard/Shell";

export default function StaffLayout({ children }: { children: ReactNode }) {
  return (
    <AuthProvider>
      <Shell>{children}</Shell>
    </AuthProvider>
  );
}
