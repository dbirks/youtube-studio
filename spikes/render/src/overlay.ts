// Screen-space 2D overlay: labels and calm phrase captions, drawn deterministically from t.

export interface Rect { x1: number; y1: number; x2: number; y2: number; }
export interface BoxRect { column: number; layer: number; rect: Rect; }
export interface TextItem { id: string; text: string; bounds: Rect; fontSize: number; lines: number; }
export interface LayoutReport {
  labels: TextItem[];
  captions: TextItem[];
  fixture: TextItem;
  boxes: BoxRect[];
  bracket: Rect;
}

interface Projector { camera: any; width: number; height: number; }

export interface OverlayColumn {
  column: number;
  arrived: boolean;
  topY: number;
  topProgress: number;
  solid: boolean;
}

export interface OverlayInput {
  width: number;
  height: number;
  t: number;
  camera: any;
  columns: OverlayColumn[];
  boxes: BoxRect[];
  activeColumn: number;
  arrivalS: number[];
  captions: { id: string; startS: number; endS: number; lines: string[] }[];
  colors: { text: string; muted: string; lavender: string; ink: string; bg: string; orange: string };
  layersLabel: { column: number; count: number; appearS: number };
  fixtureText: string;
  labelFont: {
    sansFamily: string; sansWeight: number; sansPx: number;
    monoFamily: string; monoWeight: number; monoPx: number; fixturePx: number;
  };
}

function project(proj: Projector, x: number, y: number, z: number): { x: number; y: number } {
  const v = { x, y, z };
  const cam = proj.camera;
  // Vector3-like projection without importing THREE in overlay: use camera matrices.
  const v4 = { x, y, z, w: 1 } as any;
  // THREE Vector3 has .project(camera); pass a real Vector3? caller passes camera and helper builds literals.
  // Use matrix math directly for determinism and zero allocations of THREE objects.
  const m = cam.projectionMatrix.elements;
  const mv = cam.matrixWorldInverse.elements;
  const cx = mv[0] * v4.x + mv[4] * v4.y + mv[8] * v4.z + mv[12];
  const cy = mv[1] * v4.x + mv[5] * v4.y + mv[9] * v4.z + mv[13];
  const cz = mv[2] * v4.x + mv[6] * v4.y + mv[10] * v4.z + mv[14];
  const cw = mv[3] * v4.x + mv[7] * v4.y + mv[11] * v4.z + mv[15];
  const px = m[0] * cx + m[4] * cy + m[8] * cz + m[12] * cw;
  const py = m[1] * cx + m[5] * cy + m[9] * cz + m[13] * cw;
  const pw = m[3] * cx + m[7] * cy + m[11] * cz + m[15] * cw;
  const ndcX = px / pw;
  const ndcY = py / pw;
  void v;
  return { x: ((ndcX + 1) / 2) * proj.width, y: ((1 - ndcY) / 2) * proj.height };
}

function rectFrom(px: number, py: number, w: number, h: number): Rect {
  return { x1: px, y1: py, x2: px + w, y2: py + h };
}

export function drawOverlay(ctx: CanvasRenderingContext2D, input: OverlayInput): LayoutReport {
  const { width, height, t, camera } = input;
  const proj: Projector = { camera, width, height };
  ctx.clearRect(0, 0, width, height);
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.lineJoin = 'round';
  ctx.lineCap = 'round';

  const labels: TextItem[] = [];
  const captions: TextItem[] = [];
  const monoFont = `${input.labelFont.monoWeight} ${input.labelFont.monoPx}px ${input.labelFont.monoFamily}`;
  const sansFont = `${input.labelFont.sansWeight} ${input.labelFont.sansPx}px ${input.labelFont.sansFamily}`;
  const fixtureFont = `500 ${input.labelFont.fixturePx}px ${input.labelFont.monoFamily}`;

  // ---- Fixture corner tag ----
  ctx.font = fixtureFont;
  ctx.textAlign = 'left';
  ctx.textBaseline = 'top';
  ctx.fillStyle = input.colors.muted;
  const fixtureX = 48;
  const fixtureY = 52;
  ctx.fillText(input.fixtureText, fixtureX, fixtureY);
  const fm = ctx.measureText(input.fixtureText);
  const fixture: TextItem = {
    id: 'fixture',
    text: input.fixtureText,
    bounds: { x1: fixtureX, y1: fixtureY, x2: fixtureX + fm.width, y2: fixtureY + fm.actualBoundingBoxAscent + fm.actualBoundingBoxDescent },
    fontSize: input.labelFont.fixturePx,
    lines: 1,
  };

  // ---- Token label above the newest column's top face ----
  const active = input.activeColumn;
  if (active >= 0) {
    const col = input.columns[active];
    const arrival = input.arrivalS[active];
    const alpha = Math.min(1, Math.max(0, (t - arrival) / 0.16));
    if (alpha > 0) {
      // Anchor at the top-most corner shared with the previous column, shifted right
      // so the label never lies over an older column's top face.
      const corner = project(proj, active, col.topY, 0);
      ctx.font = monoFont;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'alphabetic';
      const tm = ctx.measureText(`token ${active + 1}`);
      const labelX = corner.x + 10;
      const baselineY = corner.y - 14 - tm.actualBoundingBoxDescent;
      ctx.globalAlpha = alpha;
      ctx.fillStyle = input.colors.text;
      ctx.fillText(`token ${active + 1}`, labelX, baselineY);
      ctx.globalAlpha = 1;
      labels.push({
        id: `token-${active + 1}`,
        text: `token ${active + 1}`,
        bounds: {
          x1: labelX,
          y1: baselineY - tm.actualBoundingBoxAscent,
          x2: labelX + tm.width,
          y2: corner.y - 14,
        },
        fontSize: input.labelFont.monoPx,
        lines: 1,
      });
    }
  }

  // ---- "4 layers" bracket beside column 0 ----
  const bracketCol = input.columns[input.layersLabel.column];
  let bracket: Rect = { x1: 0, y1: 0, x2: 0, y2: 0 };
  if (bracketCol && bracketCol.arrived) {
    const alpha = Math.min(1, Math.max(0, (t - input.layersLabel.appearS) / 0.32));
    if (alpha > 0.01) {
      const topY = bracketCol.topY;
      const pTop = project(proj, 0, topY, 1);
      const pBottom = project(proj, 0, 0.02, 1);
      const leftX = Math.min(pTop.x, pBottom.x);
      const topScreen = Math.min(pTop.y, pBottom.y);
      const bottomScreen = Math.max(pTop.y, pBottom.y);
      const bx = Math.max(72, leftX - 18);
      ctx.globalAlpha = alpha;
      ctx.strokeStyle = input.colors.muted;
      ctx.lineWidth = 2.4;
      ctx.beginPath();
      ctx.moveTo(bx, topScreen);
      ctx.lineTo(bx, bottomScreen);
      for (const i of [0, 1, 2, 3, 4]) {
        const worldY = i === 0 ? 0.02 : i === 4 ? topY : 0.02 + i * 0.38 - 0.04;
        const y = i === 4 ? topScreen : i === 0 ? bottomScreen : project(proj, 0, worldY, 1).y;
        ctx.moveTo(bx, y);
        ctx.lineTo(bx + 10, y);
      }
      ctx.stroke();
      bracket = { x1: bx - 2, y1: topScreen, x2: bx + 12, y2: bottomScreen };

      // Lower-left label sits in the clear staircase below column 0 / column 1.
      ctx.font = monoFont;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      const labelText = `${input.layersLabel.count} layers`;
      const lm = ctx.measureText(labelText);
      const textH = lm.actualBoundingBoxAscent + lm.actualBoundingBoxDescent;
      const tx = 90;
      const col0Layer0 = input.boxes.find((b) => b.column === 0 && b.layer === 0);
      const col1Layer0 = input.boxes.find((b) => b.column === 1 && b.layer === 0);
      const ty = Math.max(col0Layer0 ? col0Layer0.rect.y2 : bottomScreen, col1Layer0 ? col1Layer0.rect.y2 : 0) + 12;
      ctx.fillStyle = input.colors.text;
      ctx.fillText(labelText, tx, ty);
      ctx.globalAlpha = 1;
      labels.push({
        id: 'layers',
        text: labelText,
        bounds: { x1: tx, y1: ty, x2: tx + lm.width, y2: ty + textH },
        fontSize: input.labelFont.monoPx,
        lines: 1,
      });
    }
  }

  // ---- Calm phrase captions ----
  ctx.font = sansFont;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  const lineHeight = input.labelFont.sansPx * 1.16;
  const blockCenterY = 1400;
  const sampleMetrics = ctx.measureText('Ag');
  const capH = sampleMetrics.actualBoundingBoxAscent + sampleMetrics.actualBoundingBoxDescent;
  for (const cap of input.captions) {
    if (t < cap.startS || t >= cap.endS) continue;
    const fadeIn = Math.min(1, Math.max(0, (t - cap.startS) / 0.38));
    const fadeOut = Math.min(1, Math.max(0, (cap.endS - t) / 0.25));
    const alpha = Math.min(fadeIn, fadeOut);
    if (alpha <= 0.005) continue;
    ctx.globalAlpha = alpha;
    ctx.fillStyle = input.colors.text;
    const lines = cap.lines;
    const y0 = blockCenterY - lineHeight / 2;
    const y1 = blockCenterY + lineHeight / 2;
    const centers = lines.length === 1 ? [blockCenterY] : [y0, y1];
    let maxWidth = 0;
    let bounds: Rect = { x1: Infinity, y1: Infinity, x2: -Infinity, y2: -Infinity };
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i];
      const m = ctx.measureText(line);
      maxWidth = Math.max(maxWidth, m.width);
      ctx.fillText(line, width / 2, centers[i]);
      const h = m.actualBoundingBoxAscent + m.actualBoundingBoxDescent;
      bounds = {
        x1: Math.min(bounds.x1, width / 2 - m.width / 2),
        x2: Math.max(bounds.x2, width / 2 + m.width / 2),
        y1: Math.min(bounds.y1, centers[i] - m.actualBoundingBoxAscent),
        y2: Math.max(bounds.y2, centers[i] + m.actualBoundingBoxDescent),
      };
    }
    void capH;
    ctx.globalAlpha = 1;
    captions.push({
      id: cap.id,
      text: lines.join(' '),
      bounds,
      fontSize: input.labelFont.sansPx,
      lines: lines.length,
    });
  }

  return { labels, captions, fixture, boxes: input.boxes, bracket };
}
