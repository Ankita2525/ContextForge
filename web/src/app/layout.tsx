import type { Metadata, Viewport } from "next";
import Link from "next/link";
import type { ReactNode } from "react";
import { NavLinks } from "@/components/NavLinks";
import { ConfigError, serverConfig } from "@/lib/server/config";
import "./globals.css";

export const metadata: Metadata = {
  title: "ContextForge · verified search workspace",
  description: "Local search workspace over real open-source documentation and issues, with ranking and verification provenance.",
  robots: { index: false, follow: false },
};
export const viewport: Viewport = { width: "device-width", initialScale: 1 };
export const dynamic = "force-dynamic";

export default function RootLayout({ children }: { children: ReactNode }) {
  let sandbox = false;
  try {
    sandbox = serverConfig().sandboxEnabled;
  } catch (e) {
    if (!(e instanceof ConfigError)) throw e;
  }
  return (
    <html lang="en">
      <body>
        <a className="skip" href="#main">Skip to content</a>
        <header className="topbar">
          <div className="shell">
            <Link className="brand" href="/"><span className="brand-mark" aria-hidden="true">CF</span><span className="brand-name">Context<span>Forge</span></span></Link>
            <NavLinks sandbox={sandbox} />
            <span className="local-indicator"><span aria-hidden="true" /> Local workspace</span>
          </div>
        </header>
        <main id="main" className="shell">{children}</main>
        <footer className="foot">
          <div className="shell">Local workspace · Results are verified against PostgreSQL at query time. Sources are snapshots or on-demand syncs, not live upstream search or a hosted service.</div>
        </footer>
      </body>
    </html>
  );
}
