"use client";

import { useState, type MouseEvent, type ReactNode } from "react";
import { browserFetch, browserToken } from "../lib/browser-session";

export function DownloadLink({ href, filename, className, children }: {
  href: string; filename: string; className: string; children: ReactNode;
}) {
  const [error, setError] = useState(false);

  async function download(event: MouseEvent<HTMLAnchorElement>) {
    if (!browserToken()) return;
    event.preventDefault();
    setError(false);
    try {
      const response = await browserFetch(href, { cache: "no-store" });
      if (!response.ok) throw new Error("Download failed");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = filename;
      link.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setError(true);
    }
  }

  return <>
    <a className={className} href={href} onClick={download}>{children}</a>
    {error && <span role="alert" className="failure">Could not download the evidence. Try again.</span>}
  </>;
}
