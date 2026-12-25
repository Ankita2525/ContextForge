import type { ReactNode } from "react";
import { useState } from "react";
import { type Theme, applyTheme, readTheme } from "../lib";
import { MoonIcon, MonitorIcon, SunIcon } from "./icons";

const OPTIONS: Array<[Theme, string, ReactNode]> = [
  ["system", "System", <MonitorIcon key="s" />],
  ["light", "Light", <SunIcon key="l" />],
  ["dark", "Dark", <MoonIcon key="d" />],
];

/** Three icon buttons; each keeps a text name for assistive technology and a tooltip for sighted users. */
export function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>(readTheme);
  return (
    <div className="theme-toggle" role="group" aria-label="Colour theme">
      {OPTIONS.map(([value, label, icon]) => (
        <button key={value} type="button" aria-pressed={theme === value} aria-label={label} title={label} onClick={() => { setTheme(value); applyTheme(value); }}>
          {icon}
        </button>
      ))}
    </div>
  );
}
