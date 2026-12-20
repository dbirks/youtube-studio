/** Accessible/title copy for the single phone video picker. */
export function candidatePickerLabel(title: string, index: number, total: number): string {
  return `${title} · ${String(index + 1)} of ${String(total)}`;
}
