import { useState } from "react";
import { type Theme, applyTheme, readTheme } from "../lib";

const OPTIONS: Array<[Theme, string]> = [["system", "System"], ["light", "Light"], ["dark", "Dark"]];

export function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>(readTheme);
  return (
    <div className="theme-toggle" role="group" aria-label="Colour theme">
      {OPTIONS.map(([value, label]) => (
        <button key={value} type="button" aria-pressed={theme === value} onClick={() => { setTheme(value); applyTheme(value); }}>
          {label}
        </button>
      ))}
    </div>
  );
}
