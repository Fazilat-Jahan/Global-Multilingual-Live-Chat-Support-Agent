"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, type ReactNode } from "react";

import { useAuth } from "./AuthProvider";

interface NavItem {
  href: string;
  label: string;
  adminOnly?: boolean;
}

const NAV: NavItem[] = [
  { href: "/dashboard", label: "Overview" },
  { href: "/dashboard/tickets", label: "Tickets" },
  { href: "/dashboard/conversations", label: "Conversations" },
  { href: "/dashboard/team", label: "Team", adminOnly: true },
  { href: "/dashboard/account", label: "Account" },
];

function isActive(pathname: string, href: string): boolean {
  return href === "/dashboard" ? pathname === href : pathname === href || pathname.startsWith(`${href}/`);
}

export function Shell({ children }: { children: ReactNode }) {
  const { me, isAdmin, signOut } = useAuth();
  const pathname = usePathname() ?? "";
  const [open, setOpen] = useState(false);
  const items = NAV.filter((item) => !item.adminOnly || isAdmin);

  const links = (
    <ul className="space-y-1">
      {items.map((item) => {
        const active = isActive(pathname, item.href);
        return (
          <li key={item.href}>
            <Link
              href={item.href}
              onClick={() => setOpen(false)}
              aria-current={active ? "page" : undefined}
              className={`block rounded-md px-3 py-2 text-sm font-medium ${
                active ? "bg-brand-50 text-brand-700" : "text-gray-700 hover:bg-gray-100"
              }`}
            >
              {item.label}
            </Link>
          </li>
        );
      })}
    </ul>
  );

  return (
    <div className="min-h-screen bg-gray-50 md:flex">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:left-2 focus:top-2 focus:z-50 focus:rounded focus:bg-white focus:px-3 focus:py-2">
        Skip to content
      </a>
      <header className="flex items-center justify-between border-b border-gray-200 bg-white px-4 py-3 md:hidden">
        <span className="font-semibold text-gray-900">Support dashboard</span>
        <button
          type="button"
          className="rounded-md px-2 py-1 text-sm text-gray-700 hover:bg-gray-100"
          aria-expanded={open}
          aria-controls="dashboard-nav"
          onClick={() => setOpen((value) => !value)}
        >
          {open ? "Close menu" : "Menu"}
        </button>
      </header>
      <nav
        id="dashboard-nav"
        aria-label="Dashboard"
        className={`${open ? "block" : "hidden"} border-b border-gray-200 bg-white p-4 md:block md:min-h-screen md:w-56 md:shrink-0 md:border-b-0 md:border-r`}
      >
        <p className="mb-4 hidden font-semibold text-gray-900 md:block">Support dashboard</p>
        {links}
        <div className="mt-6 border-t border-gray-100 pt-4 text-sm">
          <p className="truncate font-medium text-gray-900" title={me.email}>
            {me.name || me.email}
          </p>
          <p className="text-xs capitalize text-gray-500">{me.role}</p>
          <button type="button" onClick={() => void signOut()} className="mt-3 text-sm text-brand-700 hover:underline">
            Sign out
          </button>
        </div>
      </nav>
      <main id="main" className="min-w-0 flex-1 p-4 md:p-8">
        {children}
      </main>
    </div>
  );
}
