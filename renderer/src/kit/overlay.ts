// Registry and handles for overlay-drawn text: labels, plain text, cards, word lines, and code panels.
import { clamp01 } from "../shared/math.js";
import type { ColorInput, Palette, Rect, Vec3 } from "../shared/types.js";
import { resolveAnchor, resolvePosition } from "./drawable.js";
import { estimateWordsSize } from "./overlay-words.js";
import type {
  Anchor,
  BoxEdge,
  CardHandle,
  CardOptions,
  LabelHandle,
  LabelOptions,
  PanelHandle,
  PanelOptions,
  TextHandle,
  TextOptions,
  WordsHandle,
  WordsMarkOptions,
  WordsOptions,
  WordTileHandle,
} from "./types.js";

/**
 * The camera's screen axes and zoom, so a plate's pixel size can become world units for the
 * center()/edge() anchors of cards, word lines and labels.
 */
export interface ScreenBasis {
  right: [number, number, number];
  up: [number, number, number];
  /** Screen pixels per world unit at the current zoom. */
  pxPerWorld: number;
}

/** The plate a card is drawn as, in pixels at size 1 (same estimate the shot planner uses). */
export function cardPlateHalfPx(record: CardRecord): { halfW: number; halfH: number } {
  const lines = (record.text || "0000000000").split("\n");
  const longest = Math.max(...lines.map((line) => line.length));
  return {
    halfW: (record.size * (longest * 0.58 + 1)) / 2,
    halfH: (record.size * (lines.length * 1.22 + 0.5)) / 2,
  };
}

/** The text block a label is drawn as, in pixels (same estimate the shot planner uses). */
export function labelPlateHalfPx(record: LabelRecord): { halfW: number; halfH: number } {
  return { halfW: (record.text.length * record.size * 0.61) / 2, halfH: (record.size * 0.9) / 2 };
}

/**
 * center()/edge() for a thing drawn as a screen-facing plate at a world point: the point it
 * stands at, and points on the plate's boundary. The plate's pixel size becomes world units
 * through the camera's basis; without a camera the point itself is returned.
 */
function plateAnchors(
  at: () => Vec3,
  halfSize: () => { halfW: number; halfH: number },
  basis: () => ScreenBasis | null,
  zoom: () => number,
): { center(): Vec3; edge(side: BoxEdge): Vec3 } {
  return {
    center() {
      return at();
    },
    edge(side: BoxEdge): Vec3 {
      const centre = at();
      const b = basis();
      if (!b || !(b.pxPerWorld > 0)) return centre;
      const { halfW, halfH } = halfSize();
      const s = zoom();
      const hw = (halfW * s) / b.pxPerWorld;
      const hh = (halfH * s) / b.pxPerWorld;
      if (side === "left")
        return [
          centre[0] - b.right[0] * hw,
          centre[1] - b.right[1] * hw,
          centre[2] - b.right[2] * hw,
        ];
      if (side === "right")
        return [
          centre[0] + b.right[0] * hw,
          centre[1] + b.right[1] * hw,
          centre[2] + b.right[2] * hw,
        ];
      if (side === "bottom")
        return [centre[0] - b.up[0] * hh, centre[1] - b.up[1] * hh, centre[2] - b.up[2] * hh];
      return centre; // "front": a flat plate facing the camera has no front face
    },
  };
}

export interface LabelRecord {
  id: string;
  at: LabelOptions["at"];
  text: string;
  size: number;
  color: string;
  font: "mono" | "sans";
  weight: 500 | 600;
  offset: [number, number] | null;
  prefer: "auto" | "above" | "below" | "left" | "right";
  leader: boolean;
  locked: boolean;
  alpha: number;
  visible: boolean;
}

export interface TextRecord {
  id: string;
  at: [number, number];
  text: string;
  size: number;
  color: string;
  font: "mono" | "sans";
  weight: 500 | 600;
  align: "left" | "center" | "right";
  alpha: number;
  visible: boolean;
}

export interface PanelRecord {
  id: string;
  at: [number, number];
  width: number;
  lines: string[];
  title: string | undefined;
  size: number;
  color: string;
  bg: string;
  border: string;
  padding: number;
  lineNumbers: boolean;
  highlightLine: number | undefined;
  alpha: number;
  visible: boolean;
}

export interface CardRecord {
  id: string;
  order: number;
  at: CardOptions["at"];
  text: string;
  size: number;
  color: string;
  bg: string;
  border: string;
  font: "mono" | "sans";
  alpha: number;
  visible: boolean;
}

export interface WordsTileStyle {
  bg?: string;
  color?: string;
  markBg?: string;
  markColor?: string;
  alpha?: number;
}

export interface WordsRecord {
  id: string;
  order: number;
  at: WordsOptions["at"];
  tiles: string[];
  size: number;
  color: string;
  bg: string;
  border: string;
  font: "mono" | "sans";
  alpha: number;
  visible: boolean;
  gap: number;
  tileStyles: Map<number, WordsTileStyle>;
  placedWorld: Vec3[];
}

export interface OverlayItem {
  id: string;
  kind: "label" | "text" | "code" | "card" | "words";
  text: string;
  bounds: Rect;
  fontSize: number;
  color: string;
  alpha: number;
  bgColor?: string;
  anchor?: { x: number; y: number };
  groupId?: string;
}

function cloneAnchor(at: LabelOptions["at"]): LabelOptions["at"] {
  return typeof at === "function" ? at : [...at];
}

/** Screen position from an option that accepts [x, y] or [x, y, z] (z ignored). */
function screenAt(at: [number, number] | Vec3): [number, number] {
  return [at[0], at[1]];
}

function splitWordsText(text: string | string[]): string[] {
  if (Array.isArray(text)) {
    if (!text.every((item) => typeof item === "string")) {
      throw new Error(
        `k.words text array must contain strings; write: k.words({ at: [0, 2, 0], text: ["call", "number"] })`,
      );
    }
    return [...text];
  }
  if (typeof text === "string") {
    const trimmed = text.trim();
    return trimmed.length === 0 ? [] : trimmed.split(/\s+/);
  }
  throw new Error(
    `k.words expects text as a string or string[]; write: k.words({ at: [0, 2, 0], text: "library catalog card" })`,
  );
}

function validateAnchor(at: Anchor, caller: string): Anchor {
  if (typeof at === "function") return at;
  if (
    Array.isArray(at) &&
    (at.length === 2 || at.length === 3) &&
    at.every((v) => typeof v === "number" && Number.isFinite(v))
  ) {
    return at.length === 3 ? [at[0], at[1], at[2]] : [at[0], at[1]];
  }
  throw new Error(
    `${caller} expects at as [x, y, z], [x, y] or a function of one; write: ${caller}({ at: [0, 2, 0], text: "..." })`,
  );
}

export class OverlayRegistry {
  readonly labels: LabelRecord[] = [];
  readonly texts: TextRecord[] = [];
  readonly panels: PanelRecord[] = [];
  readonly cards: CardRecord[] = [];
  readonly words: WordsRecord[] = [];
  /** Cards and word lines are things in the scene: a closer camera shows them larger. */
  cardScale = 1;
  /** Fixed side per stack across shots, so stack labels never flip left/right. */
  stackSides: Record<string, "left" | "right"> = {};
  private orderCounter = 0;
  private readonly cardOf = new WeakMap<object, CardRecord>();
  private readonly wordsOf = new WeakMap<object, WordsRecord>();
  private readonly labelOf = new WeakMap<object, LabelRecord>();
  private readonly textOf = new WeakMap<object, TextRecord>();
  private readonly panelOf = new WeakMap<object, PanelRecord>();

  cardRecord(handle: object): CardRecord | undefined {
    return this.cardOf.get(handle);
  }

  wordsRecord(handle: object): WordsRecord | undefined {
    return this.wordsOf.get(handle);
  }

  labelRecord(handle: object): LabelRecord | undefined {
    return this.labelOf.get(handle);
  }

  textRecord(handle: object): TextRecord | undefined {
    return this.textOf.get(handle);
  }

  panelRecord(handle: object): PanelRecord | undefined {
    return this.panelOf.get(handle);
  }

  constructor(
    private readonly palette: Palette,
    private readonly idGen: (prefix: string) => string,
    private readonly basis: () => ScreenBasis | null = () => null,
  ) {}

  addLabel(options: LabelOptions): LabelHandle {
    const record: LabelRecord = {
      id: options.id ?? this.idGen("label"),
      at: cloneAnchor(options.at),
      text: options.text,
      size: options.size ?? 36,
      color: options.color ?? "text",
      font: options.font ?? "mono",
      weight: options.weight ?? 500,
      offset: options.offset ?? null,
      prefer: options.prefer ?? "auto",
      leader: options.leader ?? true,
      locked: options.locked ?? false,
      alpha: options.alpha ?? options.opacity ?? 1,
      visible: options.visible ?? true,
    };
    this.labels.push(record);
    const resolveColor = (c: ColorInput) => this.palette.resolve(c);
    const anchors = plateAnchors(
      () => resolveAnchor(record.at),
      () => labelPlateHalfPx(record),
      () => this.basis(),
      () => 1,
    );
    const handle: LabelHandle = {
      setText(text: string) {
        record.text = text;
        return handle;
      },
      setAt(at) {
        record.at = cloneAnchor(at);
        return handle;
      },
      setPosition(a: number | Vec3, b?: number, c?: number) {
        record.at = resolvePosition(a, b, c);
        return handle;
      },
      setVisible(visible: boolean) {
        record.visible = visible;
        return handle;
      },
      setAlpha(alpha: number) {
        record.alpha = alpha;
        return handle;
      },
      setOpacity(alpha: number) {
        record.alpha = alpha;
        return handle;
      },
      setColor(color: ColorInput) {
        record.color = resolveColor(color);
        return handle;
      },
      setOffset(offset) {
        record.offset = [...offset];
        return handle;
      },
      isVisible() {
        return record.visible;
      },
      center: anchors.center,
      edge: anchors.edge,
    };
    this.labelOf.set(handle, record);
    return handle;
  }

  addCard(options: CardOptions): CardHandle {
    const palette = this.palette;
    const record: CardRecord = {
      id: this.idGen("card"),
      order: ++this.orderCounter,
      at: cloneAnchor(options.at),
      text: options.text,
      size: options.size ?? 52,
      color: palette.resolve(options.color ?? "ink"),
      bg: palette.resolve(options.bg ?? "lavender"),
      border: palette.resolve(options.border ?? "ink"),
      font: options.font ?? "sans",
      alpha: options.alpha ?? options.opacity ?? 1,
      visible: options.visible ?? true,
    };
    this.cards.push(record);
    const anchors = plateAnchors(
      () => resolveAnchor(record.at),
      () => cardPlateHalfPx(record),
      () => this.basis(),
      () => this.cardScale,
    );
    const handle: CardHandle = {
      setText(text: string) {
        record.text = text;
        return handle;
      },
      setPosition(x: number | Vec3, y?: number, z?: number) {
        record.at = resolvePosition(x, y, z);
        return handle;
      },
      setVisible(visible: boolean) {
        record.visible = visible;
        return handle;
      },
      setAlpha(alpha: number) {
        record.alpha = alpha;
        return handle;
      },
      setOpacity(alpha: number) {
        record.alpha = alpha;
        return handle;
      },
      setColor(color: ColorInput) {
        record.color = palette.resolve(color);
        return handle;
      },
      setBg(color: ColorInput) {
        record.bg = palette.resolve(color);
        return handle;
      },
      isVisible() {
        return record.visible;
      },
      center: anchors.center,
      edge: anchors.edge,
    };
    this.cardOf.set(handle, record);
    return handle;
  }

  addWords(options: WordsOptions): WordsHandle {
    const palette = this.palette;
    const size = options.size ?? 52;
    if (typeof size !== "number" || !Number.isFinite(size) || size <= 0) {
      throw new Error(
        `k.words size must be a positive number; write: k.words({ at: [0, 2, 0], text: "catalog", size: 48 })`,
      );
    }
    const gap = options.gap ?? 1;
    if (typeof gap !== "number" || !Number.isFinite(gap)) {
      throw new Error(
        `k.words gap must be a finite number in 0..1; write: k.words({ at: [0, 2, 0], text: "catalog", gap: 1 })`,
      );
    }
    const record: WordsRecord = {
      id: this.idGen("words"),
      order: ++this.orderCounter,
      at: validateAnchor(options.at, "k.words"),
      tiles: splitWordsText(options.text),
      size,
      color: palette.resolve(options.color ?? "ink"),
      bg: palette.resolve(options.bg ?? "lavender"),
      border: palette.resolve(options.border ?? "ink"),
      font: options.font ?? "sans",
      alpha: clamp01(options.alpha ?? options.opacity ?? 1),
      visible: options.visible ?? true,
      gap: clamp01(gap),
      tileStyles: new Map(),
      placedWorld: [],
    };
    this.words.push(record);
    const ensureStyle = (idx: number): WordsTileStyle => {
      let style = record.tileStyles.get(idx);
      if (!style) {
        style = {};
        record.tileStyles.set(idx, style);
      }
      return style;
    };
    const anchors = plateAnchors(
      () => resolveAnchor(record.at),
      () => estimateWordsSize(record),
      () => this.basis(),
      () => this.cardScale,
    );
    const handle: WordsHandle = {
      setText(text: string | string[]) {
        record.tiles = splitWordsText(text);
        return handle;
      },
      setPosition(x: number | Vec3, y?: number, z?: number) {
        record.at = resolvePosition(x, y, z);
        return handle;
      },
      setVisible(visible: boolean) {
        record.visible = visible;
        return handle;
      },
      setAlpha(alpha: number) {
        record.alpha = clamp01(alpha);
        return handle;
      },
      setOpacity(alpha: number) {
        record.alpha = clamp01(alpha);
        return handle;
      },
      setColor(color: ColorInput) {
        record.color = palette.resolve(color);
        return handle;
      },
      setBg(color: ColorInput) {
        record.bg = palette.resolve(color);
        return handle;
      },
      word(index: number): WordTileHandle {
        if (!Number.isInteger(index) || index < 0) {
          throw new Error(
            `words.word(index) expects a non-negative integer; write: words.word(0).setBg("accent")`,
          );
        }
        const tileHandle: WordTileHandle = {
          setBg(color: ColorInput) {
            const style = ensureStyle(index);
            style.bg = palette.resolve(color);
            style.markBg = undefined;
            return tileHandle;
          },
          setColor(color: ColorInput) {
            const style = ensureStyle(index);
            style.color = palette.resolve(color);
            style.markColor = undefined;
            return tileHandle;
          },
          setAlpha(alpha: number) {
            ensureStyle(index).alpha = clamp01(alpha);
            return tileHandle;
          },
          setOpacity(alpha: number) {
            ensureStyle(index).alpha = clamp01(alpha);
            return tileHandle;
          },
        };
        return tileHandle;
      },
      mark(from?: number, to?: number, markOptions?: WordsMarkOptions) {
        if (from === undefined && to === undefined && markOptions === undefined) {
          for (const style of record.tileStyles.values()) {
            style.markBg = undefined;
            style.markColor = undefined;
          }
          return handle;
        }
        if (
          typeof from !== "number" ||
          typeof to !== "number" ||
          !Number.isInteger(from) ||
          !Number.isInteger(to)
        ) {
          throw new Error(
            `words.mark(from, to, options) expects integer indices; write: words.mark(0, 2, { bg: "accent" })`,
          );
        }
        const lo = Math.max(0, Math.min(from, to));
        const hi = Math.max(from, to);
        const clear =
          markOptions === undefined ||
          (markOptions.bg === undefined && markOptions.color === undefined);
        if (clear) {
          for (let i = lo; i <= hi; i++) {
            const style = record.tileStyles.get(i);
            if (style) {
              style.markBg = undefined;
              style.markColor = undefined;
            }
          }
          return handle;
        }
        // Words on a plate must stay readable, so a colour alone highlights the plate.
        const plate = markOptions.bg ?? markOptions.color;
        const resolvedBg = plate !== undefined ? palette.resolve(plate) : undefined;
        const resolvedColor =
          markOptions.bg !== undefined && markOptions.color !== undefined
            ? palette.resolve(markOptions.color)
            : undefined;
        for (let i = lo; i <= hi; i++) {
          const style = ensureStyle(i);
          if (resolvedBg !== undefined) {
            style.markBg = resolvedBg;
            style.bg = undefined;
          }
          if (resolvedColor !== undefined) {
            style.markColor = resolvedColor;
            style.color = undefined;
          }
        }
        return handle;
      },
      setGap(nextGap: number) {
        if (typeof nextGap !== "number" || !Number.isFinite(nextGap)) {
          throw new Error(
            `words.setGap(g) expects a finite number in 0..1; write: words.setGap(0)`,
          );
        }
        record.gap = clamp01(nextGap);
        return handle;
      },
      wordAt(index: number): () => Vec3 {
        if (!Number.isInteger(index) || index < 0) {
          throw new Error(
            `words.wordAt(index) expects a non-negative integer; write: words.wordAt(0)`,
          );
        }
        return () => {
          const placed = record.placedWorld[index];
          if (placed && record.visible && record.alpha > 0.06 && index < record.tiles.length) {
            return [placed[0], placed[1], placed[2]];
          }
          const base = resolveAnchor(record.at);
          return [base[0], base[1], base[2]];
        };
      },
      isVisible() {
        return record.visible;
      },
      center: anchors.center,
      edge: anchors.edge,
    };
    this.wordsOf.set(handle, record);
    return handle;
  }

  addText(options: TextOptions): TextHandle {
    const record: TextRecord = {
      id: this.idGen("text"),
      at: screenAt(options.at),
      text: options.text,
      size: options.size ?? 36,
      color: options.color ?? "text",
      font: options.font ?? "mono",
      weight: options.weight ?? 500,
      align: options.align ?? "left",
      alpha: options.alpha ?? options.opacity ?? 1,
      visible: options.visible ?? true,
    };
    this.texts.push(record);
    const palette = this.palette;
    const handle: TextHandle = {
      setText(text: string) {
        record.text = text;
        return handle;
      },
      setPosition(a: number | [number, number] | Vec3, b?: number) {
        record.at = typeof a === "number" ? [a, b ?? 0] : [a[0], a[1]];
        return handle;
      },
      setVisible(visible: boolean) {
        record.visible = visible;
        return handle;
      },
      setAlpha(alpha: number) {
        record.alpha = alpha;
        return handle;
      },
      setOpacity(alpha: number) {
        record.alpha = alpha;
        return handle;
      },
      setColor(color: ColorInput) {
        record.color = palette.resolve(color);
        return handle;
      },
      isVisible() {
        return record.visible;
      },
    };
    this.textOf.set(handle, record);
    return handle;
  }

  addPanel(options: PanelOptions): PanelHandle {
    const record: PanelRecord = {
      id: this.idGen("panel"),
      at: screenAt(options.at),
      width: options.width,
      lines: [...options.lines],
      title: options.title,
      size: options.fontSize ?? 36,
      color: this.palette.resolve(options.color ?? "text"),
      bg: this.palette.resolve(options.bg ?? "ink"),
      border: this.palette.resolve(options.border ?? "muted"),
      padding: options.padding ?? 14,
      lineNumbers: options.lineNumbers ?? false,
      highlightLine: options.highlightLine,
      alpha: options.alpha ?? options.opacity ?? 1,
      visible: options.visible ?? true,
    };
    this.panels.push(record);
    const palette = this.palette;
    const handle: PanelHandle = {
      setLines(lines: string[]) {
        record.lines = [...lines];
        return handle;
      },
      setTitle(title: string | undefined) {
        record.title = title;
        return handle;
      },
      setHighlightLine(index: number | undefined) {
        record.highlightLine = index;
        return handle;
      },
      setAlpha(alpha: number) {
        record.alpha = alpha;
        return handle;
      },
      setOpacity(alpha: number) {
        record.alpha = alpha;
        return handle;
      },
      setVisible(visible: boolean) {
        record.visible = visible;
        return handle;
      },
      setColor(color: ColorInput) {
        record.color = palette.resolve(color);
        return handle;
      },
      isVisible() {
        return record.visible;
      },
    };
    this.panelOf.set(handle, record);
    return handle;
  }
}
