import { useRef } from "react";
import type { ChangeEvent, ClipboardEvent, KeyboardEvent } from "react";
import { toLatinKeyboard } from "../utils/persian";

export const VIN_LENGTH = 17;

/** A VIN is always 17 Latin capitals, whatever keyboard layout was active. */
export function normalizeVin(value: string): string {
  return toLatinKeyboard(value)
    .toUpperCase()
    .replace(/[^A-Z0-9]/g, "");
}

type Props = {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
};

// A VIN as 17 separate one-character boxes (left-to-right, always
// Latin capitals): typing advances to the next box, Backspace on an
// empty box goes back, and pasting a whole VIN fills the boxes from
// the focused one. Persian-keyboard input is mapped to Latin keys.
export const VinInput = ({ value, onChange, disabled }: Props) => {
  const refs = useRef<(HTMLInputElement | null)[]>([]);

  const focusBox = (index: number) => {
    const clamped = Math.max(0, Math.min(VIN_LENGTH - 1, index));
    refs.current[clamped]?.focus();
    refs.current[clamped]?.select();
  };

  const handleChange = (index: number, raw: string) => {
    const clean = normalizeVin(raw);
    if (!clean) {
      // Cleared (Backspace/Delete): drop the character at this box.
      if (index < value.length) {
        onChange(value.slice(0, index) + value.slice(index + 1));
      }
      return;
    }
    // Take the last character: typing over a filled box replaces it.
    const char = clean[clean.length - 1];
    const next = value.slice(0, index) + char + value.slice(index + 1);
    onChange(next.slice(0, VIN_LENGTH));
    if (index < VIN_LENGTH - 1) focusBox(index + 1);
  };

  const handleKeyDown = (
    index: number,
    event: KeyboardEvent<HTMLInputElement>,
  ) => {
    if (event.key === "Backspace" && !value[index] && index > 0) {
      event.preventDefault();
      onChange(value.slice(0, index - 1) + value.slice(index));
      focusBox(index - 1);
    } else if (event.key === "ArrowLeft") {
      event.preventDefault();
      focusBox(index - 1);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      focusBox(index + 1);
    }
  };

  const handlePaste = (
    index: number,
    event: ClipboardEvent<HTMLInputElement>,
  ) => {
    event.preventDefault();
    const clean = normalizeVin(event.clipboardData.getData("text"));
    if (!clean) return;
    const next =
      value.slice(0, index) + clean + value.slice(index + clean.length);
    onChange(next.slice(0, VIN_LENGTH));
    focusBox(Math.min(VIN_LENGTH - 1, index + clean.length));
  };

  return (
    <div
      dir="ltr"
      className="flex flex-wrap gap-1"
      role="group"
      aria-label="شماره شاسی (VIN)"
    >
      {Array.from({ length: VIN_LENGTH }, (_, index) => (
        <input
          key={index}
          ref={(el) => {
            refs.current[index] = el;
          }}
          type="text"
          inputMode="text"
          autoComplete="off"
          aria-label={`کاراکتر ${index + 1} از VIN`}
          value={value[index] ?? ""}
          disabled={disabled}
          onChange={(event: ChangeEvent<HTMLInputElement>) =>
            handleChange(index, event.target.value)
          }
          onKeyDown={(event) => handleKeyDown(index, event)}
          onPaste={(event) => handlePaste(index, event)}
          onFocus={(event) => event.target.select()}
          className="h-10 w-8 rounded-lg border border-slate-600/50 bg-slate-700/50 text-center font-mono text-sm uppercase text-white placeholder-slate-500 focus:outline-none focus:ring-2 focus:ring-blue-500/40 sm:w-9"
        />
      ))}
    </div>
  );
};
