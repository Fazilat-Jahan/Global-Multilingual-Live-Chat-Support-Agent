"use client";

import Link from "next/link";

import { useAuth } from "@/components/dashboard/AuthProvider";

/** Overview: counts and the AI model status strip arrive in 22.4. */
export default function OverviewPage() {
  const { me } = useAuth();
  return (
    <section className="space-y-4">
      <h1 className="text-2xl font-semibold text-gray-900">Welcome, {me.name || me.email}</h1>
      <p className="text-sm text-gray-600">
        Start with the <Link className="text-brand-700 hover:underline" href="/dashboard/tickets">ticket queue</Link>.
      </p>
    </section>
  );
}
