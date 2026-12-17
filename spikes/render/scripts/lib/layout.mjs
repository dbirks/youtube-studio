// Bounding-box verification helpers for the scene contract test.

export function overlaps(a, b, threshold = 0.25) {
  const ox = Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1);
  const oy = Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1);
  return ox > threshold && oy > threshold;
}

export function rectArea(a, b) {
  const ox = Math.min(a.x2, b.x2) - Math.max(a.x1, b.x1);
  const oy = Math.min(a.y2, b.y2) - Math.max(a.y1, b.y1);
  return ox > 0 && oy > 0 ? ox * oy : 0;
}

const EXPECTED_CAPTIONS = [
  'Each new token adds one row to the cache.',
  'Earlier rows stay where they are.',
  'So memory grows with every token.',
];

export function checkFrameLayout(frame, layout, issues) {
  const { labels, captions, fixture, boxes } = layout;
  const textRects = [];
  for (const c of captions) {
    textRects.push({ kind: 'caption:' + c.id, rect: c.bounds });
    if (c.lines > 2) issues.push(`frame ${frame}: caption ${c.id} has ${c.lines} lines`);
    if (Math.abs(c.fontSize - 60) > 0.1) issues.push(`frame ${frame}: caption font ${c.fontSize}`);
    if (c.bounds.x1 < 90 - 0.1 || c.bounds.x2 > 990 + 0.1) issues.push(`frame ${frame}: caption ${c.id} x bounds ${c.bounds.x1.toFixed(1)}..${c.bounds.x2.toFixed(1)} outside 90..990`);
    if (c.bounds.y2 > 1540 + 0.1) issues.push(`frame ${frame}: caption ${c.id} bottom ${c.bounds.y2.toFixed(1)} enters bottom 380px UI zone`);
    if (c.bounds.y1 < 0 || c.bounds.x1 < 0) issues.push(`frame ${frame}: caption offscreen`);
    if (!EXPECTED_CAPTIONS.includes(c.text)) issues.push(`frame ${frame}: unexpected caption text "${c.text}"`);
  }
  for (const l of labels) {
    textRects.push({ kind: 'label:' + l.id, rect: l.bounds });
    if (l.fontSize < 34) issues.push(`frame ${frame}: label ${l.id} font ${l.fontSize} < 34`);
    if (l.bounds.x1 < 0 || l.bounds.x2 > 1080 || l.bounds.y1 < 0 || l.bounds.y2 > 1920) issues.push(`frame ${frame}: label ${l.id} out of viewport ${JSON.stringify(l.bounds)}`);
  }
  if (fixture.bounds.x1 < 0 || fixture.bounds.x2 > 1080 || fixture.bounds.y1 < 0 || fixture.bounds.y2 > 1920) issues.push(`frame ${frame}: fixture tag offscreen`);
  for (let i = 0; i < textRects.length; i++) {
    for (let j = i + 1; j < textRects.length; j++) {
      if (overlaps(textRects[i].rect, textRects[j].rect)) {
        issues.push(`frame ${frame}: ${textRects[i].kind} overlaps ${textRects[j].kind} by ${rectArea(textRects[i].rect, textRects[j].rect).toFixed(1)} px^2`);
      }
    }
  }
  for (const t of textRects) {
    if (overlaps(t.rect, fixture.bounds)) issues.push(`frame ${frame}: ${t.kind} overlaps fixture tag`);
  }
  for (const b of boxes) {
    if (b.rect.x1 < -0.1 || b.rect.x2 > 1080.1 || b.rect.y1 < -0.1 || b.rect.y2 > 1920.1) {
      issues.push(`frame ${frame}: box col${b.column} layer${b.layer} outside viewport (clipped)`);
    }
    for (const t of textRects) {
      if (overlaps(t.rect, b.rect)) {
        issues.push(`frame ${frame}: ${t.kind} overlaps box col${b.column} layer${b.layer} by ${rectArea(t.rect, b.rect).toFixed(1)} px^2`);
      }
    }
  }
  // Labels must remain near the objects they name (sanity check on association distance).
  for (const l of labels) {
    if (l.id.startsWith('token-')) {
      const activeCol = Number(l.id.split('-')[1]) - 1;
      const colBoxes = boxes.filter((b) => b.column === activeCol);
      if (colBoxes.length > 0) {
        const top = Math.min(...colBoxes.map((b) => b.rect.y1));
        const gap = top - l.bounds.y2;
        if (gap < -0.5 || gap > 60) issues.push(`frame ${frame}: label ${l.id} gap above top ${gap.toFixed(1)}px`);
      }
    }
  }
  const totalTextArea = textRects.reduce((sum, t) => sum + (t.rect.x2 - t.rect.x1) * (t.rect.y2 - t.rect.y1), 0);
  return { visibleBoxes: boxes.length, textItems: textRects.length, totalTextArea };
}
