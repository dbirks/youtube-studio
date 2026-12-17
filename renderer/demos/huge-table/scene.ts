// Demo: a huge instanced table, with one tiny row read left to right.
import { defineScene } from "@studio/kit";

export default defineScene((k) => {
  k.text({
    at: [90, 120],
    text: "demo - huge table, one tiny row read",
    size: 36,
    font: "sans",
    weight: 600,
    color: "text",
  });
  k.text({
    at: [90, 172],
    text: "2,016 cells | 72 rows x 28 cols | one read",
    size: 34,
    font: "mono",
    color: "muted",
  });
  k.dottedGround({ center: [14, 36], radius: 20, near: 8, far: 26, size: 6, opacity: 0.6 });

  const ROWS = 72;
  const COLS = 28;
  const READ_ROW = 59;
  const BASE_A = "#4d4167";
  const BASE_B = "#594d75";
  const ROW_BASE = "#7b6ca4";
  const cells = k.cells({
    at: [0, 0, 0],
    rows: ROWS,
    cols: COLS,
    cellWidth: 1,
    cellDepth: 1,
    height: 0.22,
    gap: 0.06,
    color: BASE_B,
    rowColors: (row: number) => {
      if (row === READ_ROW) return ROW_BASE;
      return row % 2 === 0 ? BASE_A : BASE_B;
    },
  });

  k.label({
    at: () => cells.cellTop(0, 0),
    text: "72 rows x 28 cols",
    size: 36,
    color: "text",
  });

  const rowLabel = k.label({
    at: () => cells.cellTop(READ_ROW, 14),
    text: "row 59 - one row read",
    size: 36,
    color: "text",
    offset: [-216, 170],
  });

  k.fitCamera([cells], { azimuth: 10, elevation: 35.264, padding: 0.17, dynamic: false });

  return () => {
    const readStart = k.marker("read_start");
    const readEnd = k.marker("read_end");
    const progress = k.ease(k.between(readStart, readEnd));
    const scanned = Math.min(COLS, Math.floor(progress * COLS));
    for (let col = 0; col < COLS; col++) {
      cells.setCellColor(READ_ROW, col, col < scanned ? "accent" : ROW_BASE);
    }
    rowLabel.setText(`row 59 - ${scanned} of 28 cells read`);
  };
});
