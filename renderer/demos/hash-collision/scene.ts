// Demo: three tokens hashed mod 8 into a bucket table; two collide on row 2.
import { defineScene } from "@studio/kit";

const TOKENS = [
  { name: "gamma", hex: "0xd029140a", row: 2, x: -4.3, color: "accent" as const, mark: "gamma" },
  { name: "token", hex: "0x9479ea32", row: 2, x: -1.3, color: "accent" as const, mark: "token" },
  { name: "owl", hex: "0xa715b2e5", row: 5, x: 1.7, color: "lavender" as const, mark: "owl" },
];

export default defineScene((k) => {
  k.dottedGround({ center: [0, 1], radius: 12, near: 4, far: 18, size: 6, opacity: 0.55 });
  k.panel({
    at: [90, 120],
    width: 620,
    title: "demo - hash collision",
    fontSize: 36,
    lines: [
      "fnv1a(token) mod 8",
      "gamma 0xd029140a -> 2",
      "token 0x9479ea32 -> 2",
      "owl   0xa715b2e5 -> 5",
    ],
  });

  const rowColors = Array.from({ length: 8 }, (_, r) => {
    if (r === 2) return "#7f70a8";
    if (r === 5) return "lavender";
    return r % 2 === 0 ? "#443a5a" : "#4e4467";
  });
  const stack = k.rows({
    at: [-2.0, 0, 0],
    count: 8,
    width: 4.0,
    depth: 1.6,
    thickness: 0.32,
    gap: 0.18,
    colors: rowColors,
  });

  const boxes = TOKENS.map((tok) =>
    k.box({ at: [tok.x, 7.4, 2.2], size: [1.4, 1.2, 1.4], color: "lavender" }),
  );
  const arrows = TOKENS.map((tok, i) => {
    const slab = stack.slab(tok.row);
    const target =
      tok.row === 2 && i === 0
        ? slab.edge("left")
        : tok.row === 2
          ? slab.edge("front")
          : slab.edge("right");
    return k.arrow(boxes[i].edge("bottom"), target, {
      color: tok.color,
      radius: 0.045,
      headRadius: 0.14,
      headLength: 0.32,
    });
  });
  for (const tok of TOKENS) {
    k.label({
      at: () => boxes[TOKENS.indexOf(tok)].top(),
      text: tok.name,
      size: 36,
      color: "text",
      leader: false,
    });
  }
  const row2 = stack.slab(2);
  const collisionLabel = k.label({
    at: () => row2.top(),
    text: "collision: row 2",
    size: 36,
    color: "text",
  });
  const row2Base = "#7f70a8";

  k.fitCamera([stack, ...boxes], { padding: 0.36, dynamic: false });

  return () => {
    const collision = k.marker("collision");
    const collided = k.between(collision, collision + 1) >= 0;
    row2.setColor(collided ? "accent" : row2Base);
    collisionLabel.setVisible(collided);
    TOKENS.forEach((tok, i) => {
      const start = k.marker(tok.mark);
      const p = k.ease(k.between(start, start + 1200));
      arrows[i].setProgress(p);
    });
  };
});
