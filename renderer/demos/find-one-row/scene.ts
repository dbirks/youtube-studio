// One email address among ten million rows: first by reading everything, then with a sorted list.
// What to learn from it: the viewer sees the WORD travel and the work being done; every line of
// speech changes the picture; a number appears only while something on screen is counting it.
import { defineScene } from "@studio/kit";

type P3 = [number, number, number];
const ROWS = 24;
const ANSWER = 17; // the row that holds ana@mail.com
const ENTRY = 4; // her place in the sorted list
const JUMPS = [12, 6, 3, ENTRY]; // where the search opens the list

// Screen-left / screen-right as seen by the fixed isometric camera.
const beside = (p: P3, d: number): P3 => [p[0] + d, p[1], p[2] - d];
const mix = (a: P3, b: P3, t: number): P3 => [
  a[0] + (b[0] - a[0]) * t,
  a[1] + (b[1] - a[1]) * t,
  a[2] + (b[2] - a[2]) * t,
];

export default defineScene((k) => {
  k.dottedGround({ center: [0, 0], radius: 9, near: 3, far: 11, size: 6, opacity: 0.4 });
  const users = k.rows({
    at: [0, 0, 0],
    count: ROWS,
    width: 2.6,
    depth: 2.6,
    thickness: 0.2,
    gap: 0.08,
  });
  const list = k.rows({
    at: [-2.6, 0, 2.6],
    count: ROWS,
    width: 1.1,
    depth: 1.1,
    thickness: 0.2,
    gap: 0.08,
  });
  const note = k.arrow(
    list.slab(ROWS - 1 - ENTRY).edge("right"),
    beside(users.slab(ROWS - 1 - ANSWER).edge("left"), 0.7),
    { color: "accent", radius: 0.07 },
  );
  const ask = k.card({ at: [0, 8, 0], text: "ana@mail.com", size: 52, bg: "accent" });
  const count = k.card({
    at: [0, -1.6, 0],
    text: "",
    size: 54,
    bg: "ink",
    color: "text",
    border: "muted",
  });
  const verdict = k.card({ at: [0, 0, 0], text: "too far", size: 46, visible: false });
  const t = {
    scan: k.marker("scan"),
    silly: k.marker("silly"),
    list: k.marker("list"),
    middle: k.marker("middle"),
    back: k.marker("back"),
    note: k.marker("note"),
  };
  // What is there when: nothing stands in the picture before its sentence or after its use.
  k.during(t.scan, t.list - 300, count);
  k.during(t.note + 900, null, count);
  k.during(t.list + 500, null, list);
  k.during(t.note, null, note);

  // The camera shows what the sentence is about, as large as it fits: first the word at the top
  // of the table, then the whole table being read, then both, then the list being halved.
  k.shots([
    { at: 0, show: [ask, users.slab(ROWS - 1), users.slab(ROWS - 5)] },
    { at: t.scan - 300, show: [ask, users, count], move: 1100 },
    { at: t.list, show: [users, list, ask] },
    { at: t.middle - 300, show: [list, ask, verdict] },
    { at: t.note - 100, show: [users, list, ask, count] },
  ]);
  const jumpAt = [t.middle, t.back, t.back + 1300, t.note - 500];
  const span = (from: number, ms: number) => k.ease(k.between(from, from + ms));

  return (ms) => {
    // The table stands alone in the middle until the list needs its place.
    const aside = span(t.list, 1100);
    const tower = mix([-1.0, 0, 1.0], [0.7, 0, -0.7], aside);
    users.setPosition(tower);
    const home = mix([-1.0, 7.9, 1.0], [-2.6, 7.9, 2.6], aside);

    // First the slow way, then the same work again although the answer is the same.
    const first = k.between(t.scan, t.silly - 500);
    const again = k.between(t.silly + 500, t.list - 400);
    const pass = again > 0 ? again : first;
    const scanning = ms >= t.scan && ms < t.list - 300;
    const reading = scanning ? Math.min(ROWS - 1, Math.floor(pass * ROWS)) : -1;
    const found = span(t.note + 900, 500);
    for (let i = 0; i < ROWS; i++) {
      const row = ROWS - 1 - i; // read from the top down
      const isAnswer = i === ANSWER && ((scanning && i <= reading) || found > 0.5);
      const color = isAnswer
        ? "accent"
        : i === reading
          ? "text"
          : scanning && i < reading
            ? "#8d7fb8"
            : "#5a4f7a";
      users.slab(row).setColor(color);
    }

    // The sorted list grows; each jump throws away the half that cannot hold the answer.
    const grow = span(t.list + 500, 1600);
    let low = 0;
    let high = ROWS - 1;
    let at = -1;
    JUMPS.forEach((stop, j) => {
      if (ms < jumpAt[j]) return;
      if (at >= 0 && at > ENTRY) high = at - 1;
      else if (at >= 0) low = at + 1;
      at = stop;
    });
    for (let i = 0; i < ROWS; i++) {
      const slab = list.slab(ROWS - 1 - i);
      slab.setVisible(i < grow * ROWS);
      const inPlay = i >= low && i <= high;
      slab.setColor(i === at ? "accent" : inPlay ? "lavender" : "#3a3152");
    }

    // The question itself travels: down the table, back up, then along the list.
    let place: P3 = home;
    if (scanning) place = beside(users.slab(ROWS - 1 - reading).edge("left"), 0.35);
    if (at >= 0) {
      const j = JUMPS.indexOf(at);
      const target = (entry: number): P3 => {
        const top = list.slab(ROWS - 1 - entry).top();
        return [top[0], top[1] + 0.62, top[2]]; // sits on the opened entry, which stays visible
      };
      const from = j > 0 ? target(JUMPS[j - 1]) : home;
      place = mix(from, target(at), span(jumpAt[j], 600));
    }
    ask.setPosition(place);

    const tooFar = at > ENTRY && ms > jumpAt[JUMPS.indexOf(at)] + 700;
    verdict
      .setVisible(tooFar)
      .setPosition(beside(list.slab(ROWS - 1 - Math.max(at, 0)).edge("right"), 0.9));

    // The only number on screen is the one the picture is counting right now.
    const read = Math.round(pass * 10_000_000);
    count.setText(found > 0 ? "1 row read" : `${read.toLocaleString("en-US")} rows read`);
    count.setPosition([tower[0] + 1.6, -1.3, tower[2] + 1.6]);

    const p = span(t.note, 900);
    note.setProgress(p);
  };
});
