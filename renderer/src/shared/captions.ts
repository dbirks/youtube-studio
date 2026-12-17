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

function wrapWords(
  ctx: CanvasRenderingContext2D,
  text: string,
  size: number,
  maxWidth: number,
): string[] {
  ctx.font = fontFor(size);
  const words = text.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return [];
  const lines: string[] = [];
  let current = "";
  for (const word of words) {
    const candidate = current ? `${current} ${word}` : word;
    if (ctx.measureText(candidate).width <= maxWidth || current === "") {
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
    const lines = wrapWords(ctx, text, size, CAPTION_MAX_WIDTH);
    if (lines.length <= 2) return { lines, size };
  }
  return { lines: wrapWords(ctx, text, 44, CAPTION_MAX_WIDTH), size: 44 };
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
    const cue = cues[i];
    if (tMs < cue.start_ms || tMs >= cue.end_ms) continue;
    const fadeIn = Math.min(1, Math.max(0, (tMs - cue.start_ms) / 320));
    const fadeOut = Math.min(1, Math.max(0, (cue.end_ms - tMs) / 250));
    const alpha = Math.min(fadeIn, fadeOut);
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
