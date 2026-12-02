import type { Metadata } from "next";
import type { ReactNode } from "react";

// Spec 18.5: never indexed (also sent as an X-Robots-Tag header).
export const metadata: Metadata = {
  title: "Support dashboard",
  robots: { index: false, follow: false },
};

export default function DashboardRootLayout({ children }: { children: ReactNode }) {
  return children;
}
