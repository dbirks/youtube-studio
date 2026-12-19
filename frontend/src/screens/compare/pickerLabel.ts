/**
 * The candidate picker's fitted labels (handoff 03, ui-walk item 10): a
 * select whose value is wider than the control is clipped mid-token by the
 * browser ("Why a Lookup Beats a Calculation · r"), so the title part gives
 * way to an ellipsis while " · rev N" always stays whole; the full label of
 * the selected option rides on the control's title attribute.
 */

const PICKER_FONT_PX = 14;

let pickerMeasureCtx: CanvasRenderingContext2D | null | undefined;

function pickerTextPx(text: string): number {
  if (pickerMeasureCtx === undefined) {
    try {
      pickerMeasureCtx =
        typeof document !== 'undefined'
          ? (document.createElement('canvas').getContext('2d') as CanvasRenderingContext2D | null)
          : null;
    } catch {
      pickerMeasureCtx = null;
    }
  }
  /* Fallback per-character width when canvas is unavailable (unit tests). */
  let textPx = text.length * 8.4;
  if (pickerMeasureCtx !== null) {
    pickerMeasureCtx.font = `${String(PICKER_FONT_PX)}px "IBM Plex Sans", system-ui, sans-serif`;
    textPx = Math.max(pickerMeasureCtx.measureText(text).width, text.length * 6);
  }
  return textPx;
}

/** "title · rev N" shrunk to the control's available width: the title is
 * ellipsized first, the revision label is never touched. */
export function fitPickerLabel(title: string, rev: string, availablePx: number | null): string {
  const full = `${title} · ${rev}`;
  if (availablePx === null || pickerTextPx(full) <= availablePx) return full;
  const suffix = ` · ${rev}`;
  let kept = title;
  while (kept.length > 1 && pickerTextPx(`${kept}…${suffix}`) > availablePx) {
    kept = kept.slice(0, -1);
  }
  return `${kept.trimEnd()}…${suffix}`;
}
