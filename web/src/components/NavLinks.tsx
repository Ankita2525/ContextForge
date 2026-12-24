"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

export function NavLinks({ sandbox }: { sandbox: boolean }) {
  const path = usePathname();
  const items = [
    { href: "/", label: "Search" },
    { href: "/context", label: "Context API" },
    { href: "/sources", label: "Sources" },
    ...(sandbox ? [{ href: "/sandbox", label: "Sandbox", tag: "synthetic" }] : []),
  ];
  return (
    <nav className="nav" aria-label="Primary">
      {items.map((i) => (
        <Link key={i.href} href={i.href} aria-current={path === i.href ? "page" : undefined}>
          {i.label}
          {"tag" in i ? <span className="tag">{i.tag}</span> : null}
        </Link>
      ))}
    </nav>
  );
}
