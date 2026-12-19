// Palette tokens inside raw three.js colours.
//
// Scenes may import three directly, and `new THREE.MeshBasicMaterial({ color: "muted" })`
// reads like the kit's palette syntax — but three.js does not know the kit's tokens. It warns
// ("THREE.Color: Unknown color") and leaves the colour untouched, which on a fresh material is
// pure white: a flat, blown-out, unshaded blob (seen live in revision 2ce689cf, the growing
// lookup table at ~80 s). The kit and the scene share one three.js module instance inside the
// render page, so this module teaches that shared Color class the active job's palette tokens,
// and rejects bare words that are no colour at all instead of letting them silently become
// white. Colours with real syntax (hex, rgb(), hsl(), CSS names) keep three.js behaviour.
import * as THREE from "three";
import type { Palette } from "../shared/types.js";

const TOKEN_NAMES = ["bg", "lavender", "text", "muted", "ink", "accent"] as const;

/** The active job's token -> hex map, set by createKit before any scene code runs. */
let activeTokens: Record<string, string> | null = null;
let installed = false;

/** Point the patch at one job's palette. Called by createKit for every kit it builds. */
export function setActiveColorTokens(palette: Palette): void {
  const tokens: Record<string, string> = {};
  for (const name of TOKEN_NAMES) tokens[name] = palette.resolve(name);
  activeTokens = tokens;
}

/**
 * A bare word that three.js cannot resolve: not a palette token and not a CSS colour keyword.
 * Only bare words are rejected. Anything with syntax (#hex, rgb(...), hsl(...), punctuation,
 * spaces) is left to three.js, which parses or warns on its own, so this never rejects a
 * colour three.js understands.
 */
const BARE_WORD = /^[A-Za-z][A-Za-z0-9_-]*$/;

function isResolvableName(word: string): boolean {
  const names = (THREE.Color as unknown as { NAMES?: Record<string, number> }).NAMES;
  if (names && names[word.toLowerCase()] !== undefined) return true;
  return Boolean(activeTokens && activeTokens[word] !== undefined);
}

type SetStyleFn = (this: THREE.Color, style: string, colorSpace?: THREE.ColorSpace) => THREE.Color;

/**
 * Patch the shared three.js Color once per render page. Idempotent: later createKit calls only
 * swap the token map. The patch resolves palette tokens first, rejects unknown bare words with
 * an actionable message, then delegates everything else to three.js.
 */
export function installColorTokenSupport(): void {
  if (installed) return;
  installed = true;
  const prototype = THREE.Color.prototype as unknown as { setStyle: SetStyleFn };
  const original = prototype.setStyle;
  prototype.setStyle = function setStyleWithTokens(
    this: THREE.Color,
    style: string,
    colorSpace?: THREE.ColorSpace,
  ): THREE.Color {
    if (typeof style === "string") {
      const token = activeTokens ? activeTokens[style] : undefined;
      if (token !== undefined) return original.call(this, token, colorSpace);
      const trimmed = style.trim();
      if (BARE_WORD.test(trimmed) && !isResolvableName(trimmed)) {
        throw new Error(
          `color ${JSON.stringify(style)} is not a palette token or a colour; ` +
            `write: color: "accent" (tokens: bg, lavender, text, muted, ink, accent), ` +
            `color: "#ff9f45" or color: "rgb(255, 159, 69)" — an unknown name would ` +
            `otherwise render as flat pure white`,
        );
      }
    }
    return original.call(this, style, colorSpace);
  };
}
