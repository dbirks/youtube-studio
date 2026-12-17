// Shared geometric and reporting types for the renderer and scene toolkit.

export type Vec3 = [number, number, number];

export interface Rect {
  x1: number;
  y1: number;
  x2: number;
  y2: number;
}

export interface Palette {
  bg: string;
  lavender: string;
  text: string;
  muted: string;
  ink: string;
  accent: string;
  resolve(color: string): string;
}

export type ColorToken = "bg" | "lavender" | "text" | "muted" | "ink" | "accent";
export type ColorInput = ColorToken | string;

export interface PaletteInput {
  bg?: string;
  lavender?: string;
  text?: string;
  muted?: string;
  ink?: string;
  accent?: string;
}

export const SAFE_AREA = { x1: 90, y1: 120, x2: 990, y2: 1540 } as const;
export const CAPTION_BOTTOM = 1470;
