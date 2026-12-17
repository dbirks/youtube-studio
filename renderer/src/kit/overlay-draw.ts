// Draws scene-owned overlay content (panels, plain text, anchored labels) into a 2D canvas.
import type { Palette, Rect } from "../shared/types.js";
import type { OverlayItem, OverlayRegistry } from "./overlay.js";
import {
  type ArrowObstacle,
  drawLabels,
  type GeometryBlock,
  type ProjectFn,
} from "./overlay-labels.js";
import { drawPanels, drawTexts } from "./overlay-panels.js";
import { drawCardsAndWords, type UnprojectFn } from "./overlay-words.js";

export interface OverlayDrawResult {
  items: OverlayItem[];
}

export function drawOverlay(
  ctx: CanvasRenderingContext2D,
  registry: OverlayRegistry,
  geometryBlocks: GeometryBlock[],
  arrowObstacles: ArrowObstacle[],
  captionBounds: Rect[],
  project: ProjectFn,
  palette: Palette,
  ownerIds?: Map<string, string>,
  unproject?: UnprojectFn,
): OverlayDrawResult {
  ctx.save();
  ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
  ctx.lineJoin = "round";
  ctx.lineCap = "round";

  const panelItems = drawPanels(ctx, registry.panels);
  const textItems = drawTexts(ctx, registry.texts, palette);
  const cardsAndWords = drawCardsAndWords(ctx, registry, project, palette, unproject);
  const fixedBlocks = [...panelItems, ...textItems].map((it) => ({ id: it.id, rect: it.bounds }));
  fixedBlocks.push(...cardsAndWords.plates);
  const captionBlocks = captionBounds.map((rect, idx) => ({ id: `cue-block-${idx}`, rect }));
  const labelResult = drawLabels(
    ctx,
    registry.labels,
    fixedBlocks,
    geometryBlocks,
    arrowObstacles,
    captionBlocks,
    project,
    palette,
    { ownerIds, stackSides: registry.stackSides },
  );
  ctx.restore();
  return { items: [...panelItems, ...textItems, ...cardsAndWords.items, ...labelResult.items] };
}
