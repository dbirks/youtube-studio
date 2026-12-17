// Overlay drawing for code panels and plain 2D text.
import { contrastRatio, hexToRgb, mixHex } from "../shared/colors.js";
import type { Palette, Rect } from "../shared/types.js";
import { GONE } from "./drawable.js";
import type { CardRecord, OverlayItem, PanelRecord, TextRecord } from "./overlay.js";
import type { Block, ProjectFn } from "./overlay-labels.js";

export function fontString(font: "mono" | "sans", weight: number, size: number): string {
  const family = font === "sans" ? "'IBM Plex Sans'" : "'IBM Plex Mono'";
  return `${weight} ${size}px ${family}`;
}

function measureBlock(
  ctx: CanvasRenderingContext2D,
  text: string,
  font: "mono" | "sans",
  weight: number,
  size: number,
): {
  width: number;
  height: number;
  ascent: number;
  descent: number;
  lineHeight: number;
  lines: string[];
} {
  ctx.font = fontString(font, weight, size);
  const lines = text.split("\n");
  const lineHeight = size * 1.22;
  const metrics = ctx.measureText("Ag");
  const ascent = metrics.actualBoundingBoxAscent;
  const descent = metrics.actualBoundingBoxDescent;
  let width = 0;
  for (const line of lines) width = Math.max(width, ctx.measureText(line).width);
  const height = ascent + descent + (lines.length - 1) * lineHeight;
  return { width, height, ascent, descent, lineHeight, lines };
}

function alignedX(align: "left" | "center" | "right", atX: number, width: number): number {
  if (align === "center") return atX - width / 2;
  if (align === "right") return atX - width;
  return atX;
}

export function drawTexts(
  ctx: CanvasRenderingContext2D,
  texts: TextRecord[],
  palette: Palette,
): OverlayItem[] {
  const items: OverlayItem[] = [];
  for (const record of texts) {
    if (!record.visible || record.alpha <= 0.005 || record.text.length === 0) continue;
    const m = measureBlock(ctx, record.text, record.font, record.weight, record.size);
    const x1 = alignedX(record.align, record.at[0], m.width);
    const y1 = record.at[1];
    const bounds: Rect = { x1, y1, x2: x1 + m.width, y2: y1 + m.height };
    const color = palette.resolve(record.color);
    ctx.save();
    ctx.font = fontString(record.font, record.weight, record.size);
    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    ctx.fillStyle = color;
    ctx.globalAlpha = record.alpha;
    for (let i = 0; i < m.lines.length; i++) {
      ctx.fillText(m.lines[i], x1, y1 + m.ascent + i * m.lineHeight);
    }
    ctx.restore();
    items.push({
      id: record.id,
      kind: "text",
      text: record.text,
      bounds,
      fontSize: record.size,
      color,
      alpha: record.alpha,
    });
  }
  return items;
}

/** Cards: a plate with text, centred on a projected world point, drawn over the 3D scene. */

/** The wanted text colour, or the palette's ink or text colour when that could not be read. */
export function readableOn(color: string, bg: string, alpha: number, palette: Palette): string {
  const on = (c: string) => contrastRatio(hexToRgb(c), hexToRgb(bg));
  if (alpha < 0.5 || on(color) >= 4.5) return color;
  const ink = palette.resolve("ink");
  const text = palette.resolve("text");
  return on(ink) > on(text) ? ink : text;
}

/** Where words may stand: inside the safe area and above the captions. */
const CARD_AREA = { x1: 94, y1: 124, x2: 986, y2: 1290 };

/**
 * A card keeps to its place in the world as long as it can be read there. One that would be cut
 * off moves inside; one that would cover an earlier card moves up or down beside it. The shift
 * grows with the overlap, so a travelling card slides past instead of jumping.
 */
function placeCard(
  cx: number,
  cy: number,
  w: number,
  h: number,
  placed: Block[],
): { x: number; y: number } {
  // Far outside the picture means: not part of this shot.
  if (cx < -200 || cx > 1280 || cy < -200 || cy > 1600) return { x: cx, y: cy };
  const inside = (v: number, half: number, low: number, high: number) =>
    half * 2 > high - low ? (low + high) / 2 : Math.min(high - half, Math.max(low + half, v));
  const x = inside(cx, w / 2, CARD_AREA.x1, CARD_AREA.x2);
  let y = inside(cy, h / 2, CARD_AREA.y1, CARD_AREA.y2);
  for (let round = 0; round < 4; round++) {
    let moved = false;
    for (const other of placed) {
      const r = other.rect;
      const overX = Math.min(x + w / 2, r.x2) - Math.max(x - w / 2, r.x1);
      const overY = Math.min(y + h / 2, r.y2) - Math.max(y - h / 2, r.y1) + 8;
      if (overX <= 0 || overY <= 8) continue;
      const down = y >= (r.y1 + r.y2) / 2 - 2;
      const step = overY * Math.min(1, overX / 60);
      const target = y + (down ? step : -step);
      const kept = inside(target, h / 2, CARD_AREA.y1, CARD_AREA.y2);
      // At the edge there is no room on this side: use the other one.
      y = kept === target ? target : down ? r.y1 - h / 2 - 8 : r.y2 + h / 2 + 8;
      moved = true;
    }
    if (!moved) break;
  }
  return { x, y };
}

export function drawCards(
  ctx: CanvasRenderingContext2D,
  cards: CardRecord[],
  project: ProjectFn,
  palette: Palette,
  scale = 1,
): { items: OverlayItem[]; plates: Block[] } {
  const items: OverlayItem[] = [];
  const plates: Block[] = [];
  for (const record of cards) {
    if (!record.visible || record.alpha <= GONE || record.text.length === 0) continue;
    const at = typeof record.at === "function" ? record.at() : record.at;
    const centre = project(at);
    if (!Number.isFinite(centre.x) || !Number.isFinite(centre.y)) continue;
    // Solid like everything else in the scene: a fading card gets darker, never see-through,
    // and its words can always be read against the plate.
    const back = palette.resolve("bg");
    const bg = mixHex(back, record.bg, record.alpha);
    const color = readableOn(mixHex(back, record.color, record.alpha), bg, record.alpha, palette);
    const size = record.size * scale;
    const m = measureBlock(ctx, record.text, record.font, 600, size);
    const padX = size * 0.5;
    const padY = size * 0.36;
    const w = m.width + padX * 2;
    const h = m.height + padY * 2;
    const spot = placeCard(centre.x, centre.y, w, h, plates);
    const x = spot.x - w / 2;
    const y = spot.y - h / 2;
    ctx.save();
    ctx.fillStyle = bg;
    ctx.strokeStyle = mixHex(back, record.border, record.alpha);
    ctx.lineWidth = 4;
    ctx.beginPath();
    ctx.roundRect(x, y, w, h, size * 0.2);
    ctx.fill();
    ctx.stroke();
    ctx.font = fontString(record.font, 600, size);
    ctx.textAlign = "center";
    ctx.textBaseline = "alphabetic";
    ctx.fillStyle = color;
    for (let i = 0; i < m.lines.length; i++) {
      ctx.fillText(m.lines[i], spot.x, y + padY + m.ascent + i * m.lineHeight);
    }
    ctx.restore();
    const plate: Rect = { x1: x, y1: y, x2: x + w, y2: y + h };
    plates.push({ id: record.id, rect: plate });
    items.push({
      id: record.id,
      kind: "card",
      text: record.text,
      bounds: plate,
      fontSize: size,
      color,
      alpha: 1,
      bgColor: bg,
    });
  }
  return { items, plates };
}

export function panelGeometry(
  ctx: CanvasRenderingContext2D,
  record: PanelRecord,
): {
  height: number;
  textX: number;
  titleHeight: number;
  lineHeight: number;
  ascent: number;
  lineNumWidth: number;
} {
  ctx.font = fontString("mono", 500, record.size);
  const metrics = ctx.measureText("Ag");
  const ascent = metrics.actualBoundingBoxAscent;
  const titleHeight = record.title ? record.size * 1.44 : 0;
  const lineHeight = record.size * 1.25;
  const lineNumWidth = record.lineNumbers
    ? ctx.measureText(`${record.lines.length} `).width + 14
    : 0;
  const height = record.padding * 2 + titleHeight + record.lines.length * lineHeight;
  return {
    height,
    textX: record.at[0] + record.padding + lineNumWidth,
    titleHeight,
    lineHeight,
    ascent,
    lineNumWidth,
  };
}

export function drawPanels(ctx: CanvasRenderingContext2D, panels: PanelRecord[]): OverlayItem[] {
  const items: OverlayItem[] = [];
  for (const record of panels) {
    if (!record.visible || record.alpha <= 0.005 || record.lines.length === 0) continue;
    const geom = panelGeometry(ctx, record);
    const panelW = record.width;
    const panelH = geom.height;
    const [px, py] = record.at;
    ctx.save();
    ctx.globalAlpha = record.alpha;
    ctx.fillStyle = record.bg;
    ctx.strokeStyle = record.border;
    ctx.lineWidth = 2;
    ctx.beginPath();
    if (typeof ctx.roundRect === "function") ctx.roundRect(px, py, panelW, panelH, 10);
    else ctx.rect(px, py, panelW, panelH);
    ctx.fill();
    ctx.stroke();

    let y = py + record.padding;
    if (record.title) {
      const titleSize = record.size;
      ctx.font = fontString("sans", 600, titleSize);
      ctx.textAlign = "left";
      ctx.textBaseline = "alphabetic";
      ctx.fillStyle = record.color;
      ctx.fillText(record.title, px + record.padding, y + geom.ascent);
      y += geom.titleHeight;
    }
    ctx.font = fontString("mono", 500, record.size);
    ctx.textAlign = "left";
    ctx.textBaseline = "alphabetic";
    const hl = record.highlightLine;
    if (hl !== undefined && hl >= 0 && hl < record.lines.length) {
      const hlY = y + hl * geom.lineHeight - record.padding * 0.25;
      ctx.globalAlpha = record.alpha * 0.22;
      ctx.fillStyle = "#ff9f45";
      ctx.fillRect(px + 4, hlY, panelW - 8, geom.lineHeight);
      ctx.globalAlpha = record.alpha;
    }
    for (let i = 0; i < record.lines.length; i++) {
      if (record.lineNumbers) {
        ctx.fillStyle = record.border;
        ctx.fillText(
          String(i + 1).padStart(String(record.lines.length).length, " "),
          px + record.padding,
          y + i * geom.lineHeight + geom.ascent,
        );
      }
      ctx.fillStyle = record.color;
      ctx.fillText(
        record.lines[i],
        px + record.padding + geom.lineNumWidth,
        y + i * geom.lineHeight + geom.ascent,
      );
    }
    ctx.restore();

    ctx.font = fontString("mono", 500, record.size);
    const textW = Math.max(
      ...record.lines.map((l) => ctx.measureText(l).width),
      record.title ? record.size * 0 : 0,
    );
    const textX1 = px + record.padding + geom.lineNumWidth;
    const textX2 = Math.max(textX1 + textW, px + record.padding + record.size * 0.6);
    const textY1 = py + record.padding;
    const textY2 =
      py +
      record.padding +
      geom.titleHeight +
      (record.lines.length - 1) * geom.lineHeight +
      geom.ascent +
      6;
    const bounds: Rect = { x1: textX1, y1: textY1, x2: textX2, y2: textY2 };
    items.push({
      id: record.id,
      kind: "code",
      text: [record.title ?? "", ...record.lines].filter(Boolean).join("\n"),
      bounds,
      fontSize: record.size,
      color: record.color,
      alpha: record.alpha,
      bgColor: record.bg,
    });
  }
  return items;
}
