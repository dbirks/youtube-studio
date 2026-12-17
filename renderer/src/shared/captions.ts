// Harness-owned captions: deterministic wrapping, placement and drawing.
import { CAPTION_BOTTOM, type Palette, type Rect } from "./types.js";

export interface CaptionCue {
  start_ms: number;
  end_ms: number;
  text: string;
}

export interface CaptionItem {
  id: string;
  text: string;
  lines: string[];
  bounds: Rect;
  fontSize: number;
  color: string;
  alpha: number;
  lineHeight: number;
  centers: number[];
}

export const CAPTION_FONT_SIZE = 60;
export const CAPTION_FONT = "600 60px 'IBM Plex Sans'";
export const CAPTION_MAX_WIDTH = 820;

function fontFor(size: number): string {
  return `600 ${size}px 'IBM Plex Sans'`;
}

function widthOf(ctx: CanvasRenderingContext2D, text: string, size: number): number {
  ctx.font = fontFor(size);
  return ctx.measureText(text).width;
}

function balancedLines(
  ctx: CanvasRenderingContext2D,
  text: string,
  size: number,
  maxWidth: number,
): string[] {
  const words = text.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return [];
  const single = words.join(" ");
  if (widthOf(ctx, single, size) <= maxWidth) return [single];
  if (words.length === 1) return [single];
  let best: { lines: string[]; score: number } | null = null;
  for (let split = 1; split < words.length; split++) {
    const first = words.slice(0, split).join(" ");
    const second = words.slice(split).join(" ");
    const w1 = widthOf(ctx, first, size);
    const w2 = widthOf(ctx, second, size);
    if (w1 > maxWidth || w2 > maxWidth) continue;
    let score = Math.abs(w1 - w2);
    if (words.length > 2 && (split === 1 || split === words.length - 1)) score += 1e5;
    if (!best || score < best.score) best = { lines: [first, second], score };
  }
  if (best) return best.lines;
  // No balanced two-line split fits at this size; fall back to greedy wrapping.
  const lines: string[] = [];
  let current = "";
  for (const word of words) {
    const candidate = current ? `${current} ${word}` : word;
    if (widthOf(ctx, candidate, size) <= maxWidth || current === "") {
      current = candidate;
    } else {
      lines.push(current);
      current = word;
    }
  }
  if (current) lines.push(current);
  return lines;
}

function chooseLines(
  ctx: CanvasRenderingContext2D,
  text: string,
): { lines: string[]; size: number } {
  for (const size of [60, 56, 52, 48, 44]) {
    const lines = balancedLines(ctx, text, size, CAPTION_MAX_WIDTH);
    if (lines.length <= 2) return { lines, size };
  }
  return { lines: balancedLines(ctx, text, 44, CAPTION_MAX_WIDTH), size: 44 };
}

const FADE_IN_MS = 120;
const FADE_OUT_MS = 150;

/**
 * Opacity of cue i. A caption is fully visible for all of its spoken time after a
 * short fade-in, and fades out only after end_ms, in silence. When the next cue
 * follows directly, the text is swapped without a fade, so it never blinks.
 */
export function captionAlpha(cues: CaptionCue[], i: number, tMs: number): number {
  const cue = cues[i];
  const nextStart = Math.min(
    Number.POSITIVE_INFINITY,
    ...cues.filter((c, j) => j > i && c.start_ms >= cue.start_ms).map((c) => c.start_ms),
  );
  const previousEnd = Math.max(
    Number.NEGATIVE_INFINITY,
    ...cues.filter((_, j) => j < i).map((c) => c.end_ms),
  );
  if (tMs < cue.start_ms || tMs >= nextStart || tMs >= cue.end_ms + FADE_OUT_MS) return 0;
  if (tMs >= cue.end_ms) return 1 - (tMs - cue.end_ms) / FADE_OUT_MS;
  if (cue.start_ms - previousEnd < FADE_OUT_MS) return 1;
  return Math.min(1, (tMs - cue.start_ms) / FADE_IN_MS);
}

export function layoutCaptions(
  ctx: CanvasRenderingContext2D,
  cues: CaptionCue[],
  tMs: number,
  palette: Palette,
  opts: { width?: number } = {},
): CaptionItem[] {
  const width = opts.width ?? 1080;
  const items: CaptionItem[] = [];
  for (let i = 0; i < cues.length; i++) {
    const alpha = captionAlpha(cues, i, tMs);
    const cue = cues[i];
    if (alpha <= 0.005) continue;
    const { lines, size } = chooseLines(ctx, cue.text);
    if (lines.length === 0) continue;
    const lineHeight = size * 1.16;
    const top = CAPTION_BOTTOM - lines.length * lineHeight;
    const centers = lines.map((_, idx) => top + lineHeight * (idx + 0.5));
    ctx.font = fontFor(size);
    const metrics = ctx.measureText("Ag");
    const ascent = metrics.actualBoundingBoxAscent;
    const descent = metrics.actualBoundingBoxDescent;
    let bounds: Rect = { x1: Infinity, y1: Infinity, x2: -Infinity, y2: -Infinity };
    for (let idx = 0; idx < lines.length; idx++) {
      const m = ctx.measureText(lines[idx]);
      bounds = {
        x1: Math.min(bounds.x1, width / 2 - m.width / 2),
        x2: Math.max(bounds.x2, width / 2 + m.width / 2),
        y1: Math.min(bounds.y1, centers[idx] - ascent),
        y2: Math.max(bounds.y2, centers[idx] + descent),
      };
    }
    items.push({
      id: `cue-${i + 1}`,
      text: cue.text,
      lines,
      bounds,
      fontSize: size,
      color: palette.text,
      alpha,
      lineHeight,
      centers,
    });
  }
  return items;
}

/** A soft edge in the background colour from just above the caption lines to the bottom. */
export function fadeBehindCaptions(ctx: CanvasRenderingContext2D, background: string): void {
  const fade = ctx.createLinearGradient(0, 1170, 0, 1290);
  fade.addColorStop(0, `${background}00`);
  fade.addColorStop(1, `${background}f2`);
  ctx.save();
  ctx.globalAlpha = 1;
  ctx.fillStyle = fade;
  ctx.fillRect(0, 1170, 1080, 750);
  ctx.restore();
}

export function drawCaptions(ctx: CanvasRenderingContext2D, items: CaptionItem[]): void {
  for (const item of items) {
    ctx.save();
    ctx.font = fontFor(item.fontSize);
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillStyle = item.color;
    ctx.globalAlpha = item.alpha;
    for (let i = 0; i < item.lines.length; i++) {
      ctx.fillText(item.lines[i], 540, item.centers[i]);
    }
    ctx.restore();
  }
}
