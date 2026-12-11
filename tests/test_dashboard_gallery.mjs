import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import test from "node:test";

const html = readFileSync(new URL("../app/static/index.html", import.meta.url), "utf8");
const match = html.match(/function buildGallerySignature\(\s*gallery\s*,\s*screens\s*,\s*buttons\s*\)\s*\{[\s\S]*?\n\}/);
assert.ok(match, "Dashboard must define buildGallerySignature for stable gallery change detection");
const buildGallerySignature = runInNewContext(`(${match[0]})`);

test("unchanged screen and button lists keep the same gallery signature", () => {
  const gallery = { screen_count: 2, button_count: 2 };
  const screens = [{ screen_file: "screen-a.png" }, { screen_file: "screen-b.png" }];
  const buttons = [{ file: "button-a.png" }, { file: "button-b.png" }];

  assert.equal(
    buildGallerySignature(gallery, screens, buttons),
    buildGallerySignature(gallery, structuredClone(screens), structuredClone(buttons)),
  );
});

test("a harvested screen replacing an older row changes the signature even when counts and newest id stay the same", () => {
  const gallery = { screen_count: 2, button_count: 1 };
  const buttons = [{ file: "button-a.png" }];
  const before = [{ screen_file: "newest.png" }, { screen_file: "older.png" }];
  const after = [{ screen_file: "newest.png" }, { screen_file: "newly-harvested.png" }];

  assert.notEqual(
    buildGallerySignature(gallery, before, buttons),
    buildGallerySignature(gallery, after, buttons),
  );
});

test("a new button template replacing an older row changes the signature when counts stay the same", () => {
  const gallery = { screen_count: 1, button_count: 2 };
  const screens = [{ screen_file: "screen-a.png" }];
  const before = [{ file: "newest-button.png" }, { file: "older-button.png" }];
  const after = [{ file: "newest-button.png" }, { file: "new-button-template.png" }];

  assert.notEqual(
    buildGallerySignature(gallery, screens, before),
    buildGallerySignature(gallery, screens, after),
  );
});
