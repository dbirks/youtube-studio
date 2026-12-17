// Draws scene-owned overlay content (panels, plain text, anchored labels) into a 2D canvas.
import type { Palette, Rect } from "../shared/types.js";
import type { OverlayItem, OverlayRegistry } from "./overlay.js";
import {
  type ArrowObstacle,
  drawLabels,
  type GeometryBlock,
  type ProjectFn,
} from "./overlay-labels.js";
import { drawCards, drawPanels, drawTexts } from "./overlay-panels.js";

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
): OverlayDrawResult {
  ctx.save();
  ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
  ctx.lineJoin = "round";
  ctx.lineCap = "round";

  const panelItems = drawPanels(ctx, registry.panels);
  const textItems = drawTexts(ctx, registry.texts, palette);
  const cards = drawCards(ctx, registry.cards, project, palette, registry.cardScale);
  const fixedBlocks = [...panelItems, ...textItems].map((it) => ({ id: it.id, rect: it.bounds }));
  fixedBlocks.push(...cards.plates);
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
  return { items: [...panelItems, ...textItems, ...cards.items, ...labelResult.items] };
}
