import type { Palette, PaletteInput } from "./types.js";

const DEFAULTS: Required<PaletteInput> = {
  bg: "#120a1f",
  lavender: "#c9b6ff",
  text: "#ede7fb",
  muted: "#9c8fb8",
  ink: "#07030d",
  accent: "#ff9f45",
};

export interface Rgb {
  r: number;
  g: number;
  b: number;
}

export function hexToRgb(hex: string): Rgb {
  const h = hex.startsWith("#") ? hex.slice(1) : hex;
  const full =
    h.length === 3
      ? h
          .split("")
          .map((c) => c + c)
          .join("")
      : h;
  const n = Number.parseInt(full.slice(0, 6), 16);
  if (!Number.isFinite(n) || full.length < 6) return { r: 0, g: 0, b: 0 };
  return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
}

export function rgbToHex(c: Rgb): string {
  const ch = (v: number) =>
    Math.max(0, Math.min(255, Math.round(v)))
      .toString(16)
      .padStart(2, "0");
  return `#${ch(c.r)}${ch(c.g)}${ch(c.b)}`;
}

export function mixHex(a: string, b: string, t: number): string {
  const ca = hexToRgb(a);
  const cb = hexToRgb(b);
  return rgbToHex({
    r: ca.r + (cb.r - ca.r) * t,
    g: ca.g + (cb.g - ca.g) * t,
    b: ca.b + (cb.b - ca.b) * t,
  });
}

export function createPalette(input: PaletteInput = {}): Palette {
  const tokens = { ...DEFAULTS, ...input };
  const resolve = (color: string): string => {
    if (color === "bg") return tokens.bg;
    if (color === "lavender") return tokens.lavender;
    if (color === "text") return tokens.text;
    if (color === "muted") return tokens.muted;
    if (color === "ink") return tokens.ink;
    if (color === "accent") return tokens.accent;
    if (/^#[0-9a-fA-F]{3}([0-9a-fA-F]{3})?$/.test(color)) return color;
    const rgbFn =
      /^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*(?:,\s*[\d.]+\s*)?\)$/.exec(color);
    if (rgbFn) {
      // The alpha channel of rgba() is ignored: colours are drawn solid and faded with alpha.
      const channel = (index: number): number =>
        Math.max(0, Math.min(255, Number.parseInt(rgbFn[index], 10)));
      return rgbToHex({ r: channel(1), g: channel(2), b: channel(3) });
    }
    throw new Error(
      `color ${JSON.stringify(color)} is not a palette token, hex or rgb() string; ` +
        `write: color: "accent" (tokens: bg, lavender, text, muted, ink, accent), ` +
        `color: "#ff9f45" or color: "rgb(255, 159, 69)"`,
    );
  };
  return { ...tokens, resolve };
}

export interface Bands {
  top: string;
  front: string;
  side: string;
}

const bandsCache = new Map<string, Bands>();

// Pure function; memoized because update() loops call it per cell per frame.
export function bandsFor(baseHex: string): Bands {
  let bands = bandsCache.get(baseHex);
  if (!bands) {
    bands = {
      top: mixHex(baseHex, "#ffffff", 0.22),
      front: baseHex,
      side: mixHex(baseHex, "#000000", 0.22),
    };
    if (bandsCache.size > 512) bandsCache.clear();
    bandsCache.set(baseHex, bands);
  }
  return bands;
}

function channelLuminance(v: number): number {
  const s = v / 255;
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
}

export function relativeLuminance(c: Rgb): number {
  return (
    0.2126 * channelLuminance(c.r) + 0.7152 * channelLuminance(c.g) + 0.0722 * channelLuminance(c.b)
  );
}

export function contrastRatio(a: Rgb, b: Rgb): number {
  const la = relativeLuminance(a);
  const lb = relativeLuminance(b);
  const hi = Math.max(la, lb);
  const lo = Math.min(la, lb);
  return (hi + 0.05) / (lo + 0.05);
}

export function blendRgb(fg: Rgb, bg: Rgb, alpha: number): Rgb {
  return {
    r: fg.r * alpha + bg.r * (1 - alpha),
    g: fg.g * alpha + bg.g * (1 - alpha),
    b: fg.b * alpha + bg.b * (1 - alpha),
  };
}
