// Row-aware word card placement so wide cards stay in rows and separate as whole rows.
import { mixHex } from "../shared/colors.js";
import { clamp } from "../shared/math.js";
import type { Palette, Rect } from "../shared/types.js";
import { GONE } from "./drawable.js";
import type { CardRecord, OverlayItem } from "./overlay.js";
import type { Block, ProjectFn } from "./overlay-labels.js";
import { fontString, measureBlock, readableOn } from "./overlay-panels.js";

/** Where words may stand: inside the safe area and above the captions. */
export const CARD_AREA = { x1: 94, y1: 124, x2: 986, y2: 1290 };
export const CARD_GAP = 10;
export const ROW_GAP = 12;
/** Text is never made smaller than this to fit. */
const MIN_TEXT = 30;

export interface LayoutGroup {
  order: number;
  bounds(): Rect;
  obstacleRects(): Rect[];
  shiftY(dy: number): void;
}

interface MeasuredCard {
  index: number;
  record: CardRecord;
  /** Where the scene put it, in scene units. */
  world: [x: number, y: number, z: number];
  cx: number;
  cy: number;
  w: number;
  h: number;
  padY: number;
  size: number;
  bg: string;
  border: string;
  color: string;
  metrics: ReturnType<typeof measureBlock>;
  inFrame: boolean;
}

export interface PlacedCard {
  card: MeasuredCard;
  x: number; // centre x
  y: number; // centre y
}

function inside(v: number, half: number, low: number, high: number): number {
  return half * 2 > high - low ? (low + high) / 2 : Math.min(high - half, Math.max(low + half, v));
}

/** How much a step from one card to the next looks like leaving the row: rows keep their height. */
function offLine(a: MeasuredCard, b: MeasuredCard): number {
  const height = Math.abs(b.world[1] - a.world[1]);
  const sideways = [b.world[0] - a.world[0], b.world[2] - a.world[2]].filter(
    (d) => Math.abs(d) > 0.05,
  );
  return Math.min(1, height) * 600 + (sideways.length > 1 ? 120 : 0);
}

/**
 * Which cards form one row of words. Cards are read in the order the scene made them: a card continues
 * the row whose last card stands to its left at about the same height. A card that starts again at
 * the left begins a new row, so two sentences standing close together stay two sentences.
 */
function clusterRows(cards: MeasuredCard[]): MeasuredCard[][] {
  const rows: MeasuredCard[][] = [];
  let previous: MeasuredCard[] | null = null;
  for (const card of [...cards].sort((a, b) => a.index - b.index)) {
    let best: MeasuredCard[] | null = null;
    let bestScore = Number.POSITIVE_INFINITY;
    for (const row of rows) {
      const last = row[row.length - 1];
      const dx = card.cx - last.cx;
      const dy = Math.abs(card.cy - last.cy);
      if (dx < 20 || dx > Math.max(last.w, card.w) * 2.5 + 80) continue;
      if (dy > Math.max(last.h, card.h) * 0.65) continue;
      const score = dx + dy * 3 + offLine(last, card) - (row === previous ? 60 : 0);
      if (score < bestScore) {
        best = row;
        bestScore = score;
      }
    }
    if (best) best.push(card);
    else {
      best = [card];
      rows.push(best);
    }
    previous = best;
  }
  return rows;
}

function layoutRowGroup(cluster: MeasuredCard[]): PlacedCard[] {
  if (cluster.length === 1) {
    const c = cluster[0];
    return [
      {
        card: c,
        x: inside(c.cx, c.w / 2, CARD_AREA.x1, CARD_AREA.x2),
        y: inside(c.cy, c.h / 2, CARD_AREA.y1, CARD_AREA.y2),
      },
    ];
  }
  const natural: PlacedCard[] = cluster.map((c) => ({
    card: c,
    x: inside(c.cx, c.w / 2, CARD_AREA.x1, CARD_AREA.x2),
    y: inside(c.cy, c.h / 2, CARD_AREA.y1, CARD_AREA.y2),
  }));
  let hasOverlap = false;
  for (let i = 0; i < natural.length && !hasOverlap; i++) {
    for (let j = i + 1; j < natural.length; j++) {
      const a = natural[i];
      const b = natural[j];
      const ox =
        Math.min(a.x + a.card.w / 2, b.x + b.card.w / 2) -
        Math.max(a.x - a.card.w / 2, b.x - b.card.w / 2);
      const oy =
        Math.min(a.y + a.card.h / 2, b.y + b.card.h / 2) -
        Math.max(a.y - a.card.h / 2, b.y - b.card.h / 2);
      if (ox > -6 && oy > -6) {
        hasOverlap = true;
        break;
      }
    }
  }
  if (!hasOverlap) return natural;

  const availW = CARD_AREA.x2 - CARD_AREA.x1;
  const lines: MeasuredCard[][] = [];
  let curLine: MeasuredCard[] = [];
  let curW = 0;
  for (const c of cluster) {
    const addW = curLine.length === 0 ? c.w : CARD_GAP + c.w;
    if (curLine.length > 0 && curW + addW > availW) {
      lines.push(curLine);
      curLine = [c];
      curW = c.w;
    } else {
      curLine.push(c);
      curW += addW;
    }
  }
  if (curLine.length > 0) lines.push(curLine);

  const rowCx = (Math.min(...cluster.map((c) => c.cx)) + Math.max(...cluster.map((c) => c.cx))) / 2;
  const rowCy = cluster.reduce((s, c) => s + c.cy, 0) / cluster.length;
  const lineHeights = lines.map((l) => Math.max(...l.map((c) => c.h)));
  const totalH = lineHeights.reduce((s, h) => s + h, 0) + (lines.length - 1) * ROW_GAP;
  let lineTop = clamp(
    rowCy - totalH / 2,
    CARD_AREA.y1,
    Math.max(CARD_AREA.y1, CARD_AREA.y2 - totalH),
  );

  const placed: PlacedCard[] = [];
  for (let li = 0; li < lines.length; li++) {
    const line = lines[li];
    const lineW = line.reduce((s, c) => s + c.w, 0) + (line.length - 1) * CARD_GAP;
    let x = clamp(rowCx - lineW / 2, CARD_AREA.x1, Math.max(CARD_AREA.x1, CARD_AREA.x2 - lineW));
    const y = lineTop + lineHeights[li] / 2;
    for (const c of line) {
      placed.push({ card: c, x: x + c.w / 2, y });
      x += c.w + CARD_GAP;
    }
    lineTop += lineHeights[li] + ROW_GAP;
  }
  return placed;
}

function groupBounds(items: PlacedCard[]): Rect {
  return {
    x1: Math.min(...items.map((p) => p.x - p.card.w / 2)),
    y1: Math.min(...items.map((p) => p.y - p.card.h / 2)),
    x2: Math.max(...items.map((p) => p.x + p.card.w / 2)),
    y2: Math.max(...items.map((p) => p.y + p.card.h / 2)),
  };
}

function groupsOverlap(groups: LayoutGroup[]): boolean {
  for (let i = 0; i < groups.length; i++) {
    const raList = groups[i].obstacleRects();
    for (let j = i + 1; j < groups.length; j++) {
      const rbList = groups[j].obstacleRects();
      for (const ra of raList) {
        for (const rb of rbList) {
          if (
            Math.min(ra.x2, rb.x2) - Math.max(ra.x1, rb.x1) > 2 &&
            Math.min(ra.y2, rb.y2) - Math.max(ra.y1, rb.y1) > 2
          ) {
            return true;
          }
        }
      }
    }
  }
  return false;
}

/** Last resort when moving groups apart one by one was not enough: one group below the other, in order. */
function stackLayoutGroups(groups: LayoutGroup[]): void {
  const ordered = [...groups].sort((a, b) => {
    const ba = a.bounds();
    const bb = b.bounds();
    return ba.y1 + ba.y2 - bb.y1 - bb.y2 || a.order - b.order;
  });
  let bottom = Number.NEGATIVE_INFINITY;
  for (const group of ordered) {
    const bounds = group.bounds();
    const dy = Math.max(0, bottom + 8 - bounds.y1);
    if (Math.abs(dy) > 0) group.shiftY(dy);
    bottom = bounds.y2 + dy;
  }
  if (ordered.length === 0) return;
  let allY1 = Number.POSITIVE_INFINITY;
  let allY2 = Number.NEGATIVE_INFINITY;
  for (const g of ordered) {
    const b = g.bounds();
    allY1 = Math.min(allY1, b.y1);
    allY2 = Math.max(allY2, b.y2);
  }
  const up = Math.min(Math.max(0, allY2 - CARD_AREA.y2), Math.max(0, allY1 - CARD_AREA.y1));
  if (up > 0) for (const g of ordered) g.shiftY(-up);
}

export function separateLayoutGroups<T extends LayoutGroup>(groups: T[]): T[] {
  const ordered = [...groups].sort((a, b) => {
    const ba = a.bounds();
    const bb = b.bounds();
    return (ba.y1 + ba.y2) / 2 - (bb.y1 + bb.y2) / 2 || a.order - b.order;
  });
  const placedGroups: T[] = [];
  for (const group of ordered) {
    for (let round = 0; round < 6; round++) {
      let moved = false;
      for (const other of placedGroups) {
        const gb = group.bounds();
        const ob = other.bounds();
        let maxShift = 0;
        for (const ra of group.obstacleRects()) {
          for (const rb of other.obstacleRects()) {
            const ox = Math.min(ra.x2, rb.x2) - Math.max(ra.x1, rb.x1);
            const oy = Math.min(ra.y2, rb.y2) - Math.max(ra.y1, rb.y1) + 8;
            if (ox > 0 && oy > 8) maxShift = Math.max(maxShift, oy);
          }
        }
        if (maxShift <= 0) continue;
        const gMid = (gb.y1 + gb.y2) / 2;
        const oMid = (ob.y1 + ob.y2) / 2;
        const down = gMid >= oMid - 2;
        let dy = down ? maxShift : -maxShift;
        if (down && gb.y2 + dy > CARD_AREA.y2) {
          dy = ob.y1 - 8 - gb.y2;
        } else if (!down && gb.y1 + dy < CARD_AREA.y1) {
          dy = ob.y2 + 8 - gb.y1;
        }
        const minDy = CARD_AREA.y1 - gb.y1;
        const maxDy = CARD_AREA.y2 - gb.y2;
        dy = minDy <= maxDy ? clamp(dy, minDy, maxDy) : (minDy + maxDy) / 2;
        if (Math.abs(dy) > 0.1) {
          group.shiftY(dy);
          moved = true;
        }
      }
      if (!moved) break;
    }
    placedGroups.push(group);
  }
  if (groupsOverlap(placedGroups)) stackLayoutGroups(placedGroups);
  return placedGroups;
}

export interface CardRowLayoutGroup extends LayoutGroup {
  readonly kind: "cards";
  readonly items: PlacedCard[];
}

export function measureCardGroups(
  ctx: CanvasRenderingContext2D,
  cards: CardRecord[],
  project: ProjectFn,
  palette: Palette,
  scale = 1,
): { cardGroups: CardRowLayoutGroup[]; outFrameCards: PlacedCard[] } {
  const measured: MeasuredCard[] = [];
  const back = palette.resolve("bg");
  for (let i = 0; i < cards.length; i++) {
    const record = cards[i];
    if (!record.visible || record.alpha <= GONE || record.text.length === 0) continue;
    const at = typeof record.at === "function" ? record.at() : record.at;
    const centre = project(at);
    if (!Number.isFinite(centre.x) || !Number.isFinite(centre.y)) continue;
    const bg = mixHex(back, record.bg, record.alpha);
    const color = readableOn(mixHex(back, record.color, record.alpha), bg, record.alpha, palette);
    const inFrame = centre.x >= -200 && centre.x <= 1280 && centre.y >= -200 && centre.y <= 1600;
    let size = record.size * scale;
    let metrics = measureBlock(ctx, record.text, record.font, 600, size);
    const tooWide = (metrics.width + size) / (CARD_AREA.x2 - CARD_AREA.x1);
    if (inFrame && tooWide > 1) {
      // A long text in a close shot: smaller, rather than out of the picture on both sides.
      size = Math.max(Math.min(size, MIN_TEXT), size / tooWide);
      metrics = measureBlock(ctx, record.text, record.font, 600, size);
    }
    const padX = size * 0.5;
    const padY = size * 0.36;
    const w = metrics.width + padX * 2;
    const h = metrics.height + padY * 2;
    measured.push({
      index: i,
      record,
      world: [at[0], at[1], at[2]],
      cx: centre.x,
      cy: centre.y,
      w,
      h,
      padY,
      size,
      bg,
      border: mixHex(back, record.border, record.alpha),
      color,
      metrics,
      inFrame,
    });
  }
  const inFrameCards = measured.filter((m) => m.inFrame);
  const outFrameCards = measured
    .filter((m) => !m.inFrame)
    .map((m) => ({ card: m, x: m.cx, y: m.cy }));
  const cardGroups: CardRowLayoutGroup[] = clusterRows(inFrameCards)
    .map(layoutRowGroup)
    .map((items) => ({
      kind: "cards" as const,
      order: items[0].card.record.order,
      items,
      bounds: () => groupBounds(items),
      obstacleRects: () =>
        items.map((p) => ({
          x1: p.x - p.card.w / 2,
          y1: p.y - p.card.h / 2,
          x2: p.x + p.card.w / 2,
          y2: p.y + p.card.h / 2,
        })),
      shiftY(dy: number) {
        for (const p of items) p.y += dy;
      },
    }));
  return { cardGroups, outFrameCards };
}

export function drawPlacedCards(
  ctx: CanvasRenderingContext2D,
  placed: PlacedCard[],
): { items: OverlayItem[]; plates: Block[] } {
  const ordered = [...placed].sort((a, b) => a.card.index - b.card.index);
  const items: OverlayItem[] = [];
  const plates: Block[] = [];
  for (const spot of ordered) {
    const { card } = spot;
    const { record, w, h, padY, size, bg, border, color, metrics } = card;
    const x = spot.x - w / 2;
    const y = spot.y - h / 2;
    ctx.save();
    ctx.fillStyle = bg;
    ctx.strokeStyle = border;
    ctx.lineWidth = 4;
    ctx.beginPath();
    ctx.roundRect(x, y, w, h, size * 0.2);
    ctx.fill();
    ctx.stroke();
    ctx.font = fontString(record.font, 600, size);
    ctx.textAlign = "center";
    ctx.textBaseline = "alphabetic";
    ctx.fillStyle = color;
    for (let i = 0; i < metrics.lines.length; i++) {
      ctx.fillText(metrics.lines[i], spot.x, y + padY + metrics.ascent + i * metrics.lineHeight);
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

export function drawCardsImpl(
  ctx: CanvasRenderingContext2D,
  cards: CardRecord[],
  project: ProjectFn,
  palette: Palette,
  scale = 1,
): { items: OverlayItem[]; plates: Block[] } {
  const { cardGroups, outFrameCards } = measureCardGroups(ctx, cards, project, palette, scale);
  const separated = separateLayoutGroups(cardGroups);
  return drawPlacedCards(ctx, [...separated.flatMap((g) => g.items), ...outFrameCards]);
}
