// Word-line overlay layout: reading-order tiles, shrink-before-wrap, smooth gap merging, and whole-unit overlap avoidance.
import { mixHex } from "../shared/colors.js";
import { clamp, clamp01, lerp } from "../shared/math.js";
import type { Palette, Rect, Vec3 } from "../shared/types.js";
import { GONE } from "./drawable.js";
import type { OverlayItem, OverlayRegistry, WordsRecord } from "./overlay.js";
import {
  CARD_AREA,
  CARD_GAP,
  type CardRowLayoutGroup,
  drawPlacedCards,
  type LayoutGroup,
  measureCardGroups,
  type PlacedCard,
  ROW_GAP,
  separateLayoutGroups,
} from "./overlay-cards.js";
import type { Block, ProjectFn } from "./overlay-labels.js";
import { fontString, readableOn } from "./overlay-panels.js";

const MIN_WORD_SIZE = 34;
const MAX_SAFE_WIDTH = CARD_AREA.x2 - CARD_AREA.x1;

export type UnprojectFn = (sx: number, sy: number, baseWorld: Vec3) => Vec3;

interface TileLayout {
  index: number;
  text: string;
  textCenterX: number;
  boxX1: number;
  boxX2: number;
  boxY1: number;
  boxY2: number;
  tileBg: string;
  tileBorder: string;
  tileColor: string;
  rawBg: string;
  alpha: number;
}

interface LineLayout {
  x1: number;
  x2: number;
  y1: number;
  y2: number;
  tiles: TileLayout[];
}

interface WordsMetrics {
  padX: number;
  padY: number;
  ascent: number;
  textH: number;
  spaceW: number;
  stepGap: number;
  widths: number[];
  singleLineW: number;
}

export interface WordsGroupLayout extends LayoutGroup {
  readonly kind: "words";
  readonly record: WordsRecord;
  readonly baseWorld: Vec3;
  readonly size: number;
  readonly padX: number;
  readonly padY: number;
  readonly ascent: number;
  readonly spaceW: number;
  readonly stepGap: number;
  readonly gap: number;
  readonly lines: LineLayout[];
  readonly groupBg: string;
  readonly groupBorder: string;
}

function measureWordsAtSize(
  ctx: CanvasRenderingContext2D,
  tiles: string[],
  font: "mono" | "sans",
  size: number,
  gap: number,
): WordsMetrics {
  const padX = size * 0.5;
  const padY = size * 0.36;
  ctx.font = fontString(font, 600, size);
  const ag = ctx.measureText("Ag");
  const ascent = ag.actualBoundingBoxAscent;
  const textH = ascent + ag.actualBoundingBoxDescent;
  const spaceW = ctx.measureText(" ").width;
  const stepGap = lerp(spaceW, 2 * padX + CARD_GAP, gap);
  const widths = tiles.map((t) => ctx.measureText(t).width);
  const singleLineW =
    widths.length === 0
      ? 0
      : 2 * padX + widths.reduce((sum, w) => sum + w, 0) + Math.max(0, widths.length - 1) * stepGap;
  return { padX, padY, ascent, textH, spaceW, stepGap, widths, singleLineW };
}

function fitWordsMetrics(
  ctx: CanvasRenderingContext2D,
  tiles: string[],
  font: "mono" | "sans",
  baseSize: number,
  gap: number,
  inFrame: boolean,
): { size: number; metrics: WordsMetrics } {
  const base = measureWordsAtSize(ctx, tiles, font, baseSize, gap);
  if (!inFrame || base.singleLineW <= MAX_SAFE_WIDTH) {
    return { size: baseSize, metrics: base };
  }
  const minSize = Math.min(baseSize, MIN_WORD_SIZE);
  const atMin = measureWordsAtSize(ctx, tiles, font, minSize, gap);
  if (atMin.singleLineW > MAX_SAFE_WIDTH) {
    return { size: minSize, metrics: atMin };
  }
  let lo = minSize;
  let hi = baseSize;
  let bestSize = minSize;
  let bestMetrics = atMin;
  for (let i = 0; i < 14; i++) {
    const mid = (lo + hi) / 2;
    const m = measureWordsAtSize(ctx, tiles, font, mid, gap);
    if (m.singleLineW <= MAX_SAFE_WIDTH) {
      bestSize = mid;
      bestMetrics = m;
      lo = mid;
    } else {
      hi = mid;
    }
  }
  return { size: bestSize, metrics: bestMetrics };
}

function breakLines(widths: number[], padX: number, stepGap: number, maxW: number): number[][] {
  if (widths.length === 0) return [];
  const lines: number[][] = [];
  let curLine: number[] = [0];
  let curW = 2 * padX + widths[0];
  for (let i = 1; i < widths.length; i++) {
    const addW = stepGap + widths[i];
    if (curW + addW <= maxW) {
      curLine.push(i);
      curW += addW;
    } else {
      lines.push(curLine);
      curLine = [i];
      curW = 2 * padX + widths[i];
    }
  }
  lines.push(curLine);
  return lines;
}

export function measureWordsGroup(
  ctx: CanvasRenderingContext2D,
  record: WordsRecord,
  project: ProjectFn,
  palette: Palette,
  scale = 1,
): WordsGroupLayout | null {
  if (!record.visible || record.alpha <= GONE || record.tiles.length === 0) return null;
  const baseWorld = typeof record.at === "function" ? record.at() : record.at;
  const centre = project([baseWorld[0], baseWorld[1], baseWorld[2]]);
  if (!Number.isFinite(centre.x) || !Number.isFinite(centre.y)) return null;

  const inFrame = centre.x >= -200 && centre.x <= 1280 && centre.y >= -200 && centre.y <= 1600;
  const g = clamp01(record.gap);
  const { size, metrics } = fitWordsMetrics(
    ctx,
    record.tiles,
    record.font,
    record.size * scale,
    g,
    inFrame,
  );
  const lineIndices = breakLines(metrics.widths, metrics.padX, metrics.stepGap, MAX_SAFE_WIDTH);
  const tileH = metrics.textH + 2 * metrics.padY;
  const lineGap = ROW_GAP * g;
  const totalH = lineIndices.length * tileH + Math.max(0, lineIndices.length - 1) * lineGap;
  const lineTop = inFrame
    ? clamp(centre.y - totalH / 2, CARD_AREA.y1, Math.max(CARD_AREA.y1, CARD_AREA.y2 - totalH))
    : centre.y - totalH / 2;

  const back = palette.resolve("bg");
  const innerPadX = Math.min(metrics.padX, metrics.stepGap / 2);
  const lines: LineLayout[] = [];

  for (let li = 0; li < lineIndices.length; li++) {
    const idxs = lineIndices[li];
    const lineW =
      2 * metrics.padX +
      idxs.reduce((sum, ti) => sum + metrics.widths[ti], 0) +
      Math.max(0, idxs.length - 1) * metrics.stepGap;
    const lineX1 = inFrame
      ? clamp(centre.x - lineW / 2, CARD_AREA.x1, Math.max(CARD_AREA.x1, CARD_AREA.x2 - lineW))
      : centre.x - lineW / 2;
    const lineY1 = lineTop + li * (tileH + lineGap);
    const lineY2 = lineY1 + tileH;
    const lineTiles: TileLayout[] = [];
    let textX = lineX1 + metrics.padX;

    for (let k = 0; k < idxs.length; k++) {
      const ti = idxs[k];
      const tw = metrics.widths[ti];
      const style = record.tileStyles.get(ti);
      const rawBg = style?.bg ?? style?.markBg ?? record.bg;
      const rawColor = style?.color ?? style?.markColor ?? record.color;
      const tileAlpha = clamp01(record.alpha * (style?.alpha ?? 1));
      const tileBg = mixHex(back, rawBg, tileAlpha);
      const tileBorder = mixHex(back, record.border, tileAlpha);
      const tileColor = readableOn(mixHex(back, rawColor, tileAlpha), tileBg, tileAlpha, palette);
      const boxX1 = textX - (k === 0 ? metrics.padX : innerPadX);
      const boxX2 = textX + tw + (k === idxs.length - 1 ? metrics.padX : innerPadX);
      lineTiles.push({
        index: ti,
        text: record.tiles[ti],
        textCenterX: textX + tw / 2,
        boxX1,
        boxX2,
        boxY1: lineY1,
        boxY2: lineY2,
        tileBg,
        tileBorder,
        tileColor,
        rawBg,
        alpha: tileAlpha,
      });
      textX += tw + metrics.stepGap;
    }

    lines.push({ x1: lineX1, x2: lineX1 + lineW, y1: lineY1, y2: lineY2, tiles: lineTiles });
  }

  const computeBounds = (): Rect => ({
    x1: Math.min(...lines.map((l) => l.x1)),
    y1: lines[0].y1,
    x2: Math.max(...lines.map((l) => l.x2)),
    y2: lines[lines.length - 1].y2,
  });

  return {
    kind: "words",
    order: record.order,
    record,
    baseWorld: [baseWorld[0], baseWorld[1], baseWorld[2]],
    size,
    padX: metrics.padX,
    padY: metrics.padY,
    ascent: metrics.ascent,
    spaceW: metrics.spaceW,
    stepGap: metrics.stepGap,
    gap: g,
    lines,
    groupBg: mixHex(back, record.bg, record.alpha),
    groupBorder: mixHex(back, record.border, record.alpha),
    bounds: computeBounds,
    obstacleRects: () => [computeBounds()],
    shiftY(dy: number) {
      for (const line of lines) {
        line.y1 += dy;
        line.y2 += dy;
        for (const tile of line.tiles) {
          tile.boxY1 += dy;
          tile.boxY2 += dy;
        }
      }
    },
  };
}

function syncPlacedWorlds(
  wordsRecords: WordsRecord[],
  groups: WordsGroupLayout[],
  unproject?: UnprojectFn,
): void {
  if (!unproject) return;
  const byId = new Map<string, WordsGroupLayout>();
  for (const g of groups) byId.set(g.record.id, g);
  for (const rec of wordsRecords) {
    const g = byId.get(rec.id);
    if (!g) {
      rec.placedWorld = [];
      continue;
    }
    const placed: Vec3[] = [];
    for (const line of g.lines) {
      for (const tile of line.tiles) {
        placed[tile.index] = unproject(
          (tile.boxX1 + tile.boxX2) / 2,
          (tile.boxY1 + tile.boxY2) / 2,
          g.baseWorld,
        );
      }
    }
    rec.placedWorld = placed;
  }
}

function layoutAllCardsAndWords(
  ctx: CanvasRenderingContext2D,
  registry: OverlayRegistry,
  project: ProjectFn,
  palette: Palette,
  unproject?: UnprojectFn,
): { wordGroups: WordsGroupLayout[]; placedCards: PlacedCard[] } {
  const scale = registry.cardScale;
  const measureWords = (): WordsGroupLayout[] => {
    const out: WordsGroupLayout[] = [];
    for (const rec of registry.words) {
      const g = measureWordsGroup(ctx, rec, project, palette, scale);
      if (g) out.push(g);
    }
    return out;
  };

  let wordGroups = measureWords();
  syncPlacedWorlds(registry.words, wordGroups, unproject);

  const snapshotCardScreen = (): Map<string, { x: number; y: number }> => {
    const out = new Map<string, { x: number; y: number }>();
    for (const rec of registry.cards) {
      if (!rec.visible || rec.alpha <= GONE || typeof rec.at !== "function") continue;
      const p = project(rec.at());
      out.set(rec.id, p);
    }
    return out;
  };

  const beforeCardPts = snapshotCardScreen();
  let { cardGroups, outFrameCards } = measureCardGroups(
    ctx,
    registry.cards,
    project,
    palette,
    scale,
  );
  const allGroups: Array<WordsGroupLayout | CardRowLayoutGroup> = [...wordGroups, ...cardGroups];
  separateLayoutGroups(allGroups);
  syncPlacedWorlds(registry.words, wordGroups, unproject);

  // If a card's function anchor followed a words line that was shifted, re-place once so it stays clear.
  const afterCardPts = snapshotCardScreen();
  let drifted = false;
  for (const [id, pAfter] of afterCardPts) {
    const pBefore = beforeCardPts.get(id);
    if (pBefore && Math.hypot(pAfter.x - pBefore.x, pAfter.y - pBefore.y) > 0.5) {
      drifted = true;
      break;
    }
  }
  if (drifted) {
    wordGroups = measureWords();
    ({ cardGroups, outFrameCards } = measureCardGroups(
      ctx,
      registry.cards,
      project,
      palette,
      scale,
    ));
    separateLayoutGroups([...wordGroups, ...cardGroups]);
    syncPlacedWorlds(registry.words, wordGroups, unproject);
  }

  const placedCards = [...cardGroups.flatMap((g) => g.items), ...outFrameCards];
  return { wordGroups, placedCards };
}

export function syncWordsLayout(
  ctx: CanvasRenderingContext2D,
  registry: OverlayRegistry,
  project: ProjectFn,
  unproject: UnprojectFn,
  palette: Palette,
): void {
  if (registry.words.length === 0) return;
  layoutAllCardsAndWords(ctx, registry, project, palette, unproject);
}

function drawWordsGroup(
  ctx: CanvasRenderingContext2D,
  group: WordsGroupLayout,
): { items: OverlayItem[]; plate: Block } {
  const { record, size, padY, ascent, spaceW, stepGap, lines, groupBg, groupBorder } = group;
  const gb = group.bounds();
  const radius = size * 0.2;
  const separateTiles = stepGap > 2 * group.padX + 0.5;
  const items: OverlayItem[] = [];

  ctx.save();
  if (separateTiles) {
    for (const line of lines) {
      for (const tile of line.tiles) {
        if (tile.alpha <= GONE || tile.text.length === 0) continue;
        const w = tile.boxX2 - tile.boxX1;
        const h = tile.boxY2 - tile.boxY1;
        ctx.fillStyle = tile.tileBg;
        ctx.strokeStyle = tile.tileBorder;
        ctx.lineWidth = 4;
        ctx.beginPath();
        ctx.roundRect(tile.boxX1, tile.boxY1, w, h, radius);
        ctx.fill();
        ctx.stroke();
      }
    }
  } else {
    const seamAlpha = clamp01((stepGap - spaceW) / Math.max(1, 2 * group.padX - spaceW));
    if (lines.length === 1 || seamAlpha <= 0.02) {
      ctx.fillStyle = groupBg;
      ctx.strokeStyle = groupBorder;
      ctx.lineWidth = 4;
      ctx.beginPath();
      ctx.roundRect(gb.x1, gb.y1, gb.x2 - gb.x1, gb.y2 - gb.y1, radius);
      ctx.fill();
      ctx.stroke();
    } else {
      for (const line of lines) {
        const px1 = lerp(gb.x1, line.x1, seamAlpha);
        const px2 = lerp(gb.x2, line.x2, seamAlpha);
        ctx.fillStyle = groupBg;
        ctx.strokeStyle = groupBorder;
        ctx.lineWidth = 4;
        ctx.beginPath();
        ctx.roundRect(px1, line.y1, px2 - px1, line.y2 - line.y1, radius);
        ctx.fill();
        ctx.stroke();
      }
    }

    for (const line of lines) {
      for (const tile of line.tiles) {
        if (tile.alpha <= GONE || tile.text.length === 0) continue;
        if (tile.rawBg !== record.bg || Math.abs(tile.alpha - record.alpha) > 0.01) {
          ctx.fillStyle = tile.tileBg;
          ctx.beginPath();
          ctx.roundRect(
            tile.boxX1 + 2,
            tile.boxY1 + 2,
            Math.max(0, tile.boxX2 - tile.boxX1 - 4),
            Math.max(0, tile.boxY2 - tile.boxY1 - 4),
            Math.min(radius, 6),
          );
          ctx.fill();
        }
      }
    }

    if (seamAlpha > 0.02) {
      ctx.save();
      ctx.globalAlpha = seamAlpha;
      ctx.strokeStyle = groupBorder;
      ctx.lineWidth = 3;
      for (const line of lines) {
        for (let k = 0; k < line.tiles.length - 1; k++) {
          const left = line.tiles[k];
          const right = line.tiles[k + 1];
          if (left.alpha <= GONE && right.alpha <= GONE) continue;
          const sx = left.boxX2;
          ctx.beginPath();
          ctx.moveTo(sx, line.y1 + 2);
          ctx.lineTo(sx, line.y2 - 2);
          ctx.stroke();
        }
      }
      ctx.restore();
    }
  }

  ctx.font = fontString(record.font, 600, size);
  ctx.textAlign = "center";
  ctx.textBaseline = "alphabetic";
  for (const line of lines) {
    for (const tile of line.tiles) {
      if (tile.alpha <= GONE || tile.text.length === 0) continue;
      ctx.fillStyle = tile.tileColor;
      ctx.fillText(tile.text, tile.textCenterX, tile.boxY1 + padY + ascent);
      items.push({
        id: `${record.id}-${tile.index}`,
        kind: "words",
        text: tile.text,
        bounds: { x1: tile.boxX1, y1: tile.boxY1, x2: tile.boxX2, y2: tile.boxY2 },
        fontSize: size,
        color: tile.tileColor,
        alpha: tile.alpha,
        bgColor: tile.tileBg,
        groupId: record.id,
      });
    }
  }
  ctx.restore();

  return { items, plate: { id: record.id, rect: gb } };
}

export function drawCardsAndWords(
  ctx: CanvasRenderingContext2D,
  registry: OverlayRegistry,
  project: ProjectFn,
  palette: Palette,
  unproject?: UnprojectFn,
): { items: OverlayItem[]; plates: Block[] } {
  const { wordGroups, placedCards } = layoutAllCardsAndWords(
    ctx,
    registry,
    project,
    palette,
    unproject,
  );
  const cardRes = drawPlacedCards(ctx, placedCards);
  const items: OverlayItem[] = [...cardRes.items];
  const plates: Block[] = [...cardRes.plates];
  const orderedWords = [...wordGroups].sort((a, b) => a.order - b.order);
  for (const wg of orderedWords) {
    const res = drawWordsGroup(ctx, wg);
    items.push(...res.items);
    plates.push(res.plate);
  }
  return { items, plates };
}

/** Approximate screen-space half-size for `k.shots` framing without a 2D canvas. */
export function estimateWordsSize(record: WordsRecord): { halfW: number; halfH: number } {
  const g = clamp01(record.gap);
  const metricsAt = (sz: number) => {
    const padX = sz * 0.5;
    const padY = sz * 0.36;
    const spaceW = sz * 0.25;
    const stepGap = lerp(spaceW, 2 * padX + CARD_GAP, g);
    const widths = record.tiles.map((t) => t.length * sz * 0.58);
    const singleW =
      widths.length === 0
        ? 0
        : 2 * padX +
          widths.reduce((sum, w) => sum + w, 0) +
          Math.max(0, widths.length - 1) * stepGap;
    return { padX, padY, stepGap, widths, singleW };
  };
  let size = record.size;
  let m = metricsAt(size);
  if (m.singleW > MAX_SAFE_WIDTH) {
    const minSize = Math.min(size, MIN_WORD_SIZE);
    const atMin = metricsAt(minSize);
    if (atMin.singleW <= MAX_SAFE_WIDTH) {
      size = Math.max(minSize, size * (MAX_SAFE_WIDTH / m.singleW));
      m = metricsAt(size);
    } else {
      size = minSize;
      m = atMin;
    }
  }
  const lines = breakLines(m.widths, m.padX, m.stepGap, MAX_SAFE_WIDTH);
  const maxLineW =
    lines.length === 0
      ? size
      : Math.max(
          ...lines.map(
            (l) =>
              2 * m.padX +
              l.reduce((s, ti) => s + m.widths[ti], 0) +
              Math.max(0, l.length - 1) * m.stepGap,
          ),
        );
  const lineH = size * 1.22 + 2 * m.padY * 0.6;
  const totalH = Math.max(1, lines.length) * lineH + Math.max(0, lines.length - 1) * ROW_GAP * g;
  return { halfW: maxLineW / 2, halfH: totalH / 2 };
}
