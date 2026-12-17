// Registry and handles for overlay-drawn text: labels, plain text and code panels.
import type { ColorInput, Palette, Rect, Vec3 } from "../shared/types.js";
import type {
  CardHandle,
  CardOptions,
  LabelHandle,
  LabelOptions,
  PanelHandle,
  PanelOptions,
  TextHandle,
  TextOptions,
} from "./types.js";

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

export interface OverlayItem {
  id: string;
  kind: "label" | "text" | "code" | "card";
  text: string;
  bounds: Rect;
  fontSize: number;
  color: string;
  alpha: number;
  bgColor?: string;
  anchor?: { x: number; y: number };
}

function cloneAnchor(at: LabelOptions["at"]): LabelOptions["at"] {
  return typeof at === "function" ? at : [...at];
}

export class OverlayRegistry {
  readonly labels: LabelRecord[] = [];
  readonly texts: TextRecord[] = [];
  readonly panels: PanelRecord[] = [];
  readonly cards: CardRecord[] = [];
  /** Cards are things in the scene: a closer camera shows them larger. */
  cardScale = 1;
  /** Fixed side per stack across shots, so stack labels never flip left/right. */
  stackSides: Record<string, "left" | "right"> = {};
  private readonly cardOf = new WeakMap<object, CardRecord>();

  cardRecord(handle: object): CardRecord | undefined {
    return this.cardOf.get(handle);
  }

  constructor(
    private readonly palette: Palette,
    private readonly idGen: (prefix: string) => string,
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
    const handle: LabelHandle = {
      setText(text: string) {
        record.text = text;
        return handle;
      },
      setAt(at) {
        record.at = cloneAnchor(at);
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
    };
    return handle;
  }

  addCard(options: CardOptions): CardHandle {
    const palette = this.palette;
    const record: CardRecord = {
      id: this.idGen("card"),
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
    const handle: CardHandle = {
      setText(text: string) {
        record.text = text;
        return handle;
      },
      setPosition(x: number | Vec3, y?: number, z?: number) {
        record.at = typeof x === "number" ? [x, y ?? 0, z ?? 0] : [...x];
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
    };
    this.cardOf.set(handle, record);
    return handle;
  }

  addText(options: TextOptions): TextHandle {
    const record: TextRecord = {
      id: this.idGen("text"),
      at: [...options.at],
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
    };
    return handle;
  }

  addPanel(options: PanelOptions): PanelHandle {
    const record: PanelRecord = {
      id: this.idGen("panel"),
      at: [...options.at],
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
    };
    return handle;
  }
}
