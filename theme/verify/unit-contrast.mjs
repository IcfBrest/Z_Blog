import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const css = readFileSync(new URL("../src/css/tokens.css", import.meta.url), "utf8");
const colors = new Map([...css.matchAll(/--sg-([\w-]+):\s*#([0-9a-f]{6});/gi)]
  .map(([, name, hex]) => [name, hex]));

function luminance(name) {
  const hex = colors.get(name);
  assert.ok(hex, `缺少配色 --sg-${name}`);
  const [r, g, b] = hex.match(/../g).map(pair => {
    const value = parseInt(pair, 16) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

// 基础前景、背景组合。渐变、插画、透明叠层仍要在浏览器中检查。
for (const fg of ["text", "text-dim", "alpha", "beta"]) {
  for (const bg of ["panel", "bg", "bg-deep"]) {
    const ratio = (luminance(fg) + 0.05) / (luminance(bg) + 0.05);
    test(`${fg} / ${bg} 对比度 ${ratio.toFixed(2)}:1`, () => assert.ok(ratio >= 4.5));
  }
}
