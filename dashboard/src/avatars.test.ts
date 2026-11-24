import { sha256 } from "@noble/hashes/sha2.js";
import { describe, expect, it } from "vitest";
import { FAMILY, TINT, rooms, strata, tokenAvatar } from "./avatars";
import { TINTS, TINT_COLORS } from "./themeConfig";
import { CREAM } from "./theme/tokens.ts";
import { COMPANIONS } from "./palette";
import { themeColors } from "./badges/tokens";
import { rgbHex } from "./themePalette";
import { bytesToHex } from "./encoding";
import vectorsText from "../../tests/fixtures/avatar_vectors.json?raw";

const sha = (s: string) => bytesToHex(sha256(new TextEncoder().encode(s)));
// The same file the Python generators are checked against (tests/test_avatars.py): the two languages draw the same bytes.
const { vectors, rooms_marks: roomsMarks, rooms_walls: roomsWalls, full_design: fullDesign, cube_fallback: cubeFallback } = JSON.parse(vectorsText) as {
  vectors: { id: string; token: string }[]; rooms_marks: { id: string; mark: number; token: string }[];
  rooms_walls: { id: string; walls: number; size: number; token: string }[];
  full_design: { id: string; token: string }[]; cube_fallback: { id: string; draws: string; token: string }[];
};
const CUBE_PLACES = [2, 6, 9, 13];  // the last byte mod 16 that belongs to the Cube family (not drawn yet)

describe("the picture palette is the dashboard's", () => {
  it("every tint row is the tint, the dark theme's page background, the light theme's page background and accent, the dark theme's accent", () => {
    TINTS.filter((t) => t !== "tint-cream").forEach((t, i) => {
      const light = themeColors("animatic", "light", t), dark = themeColors("animatic", "dark", t);
      expect(TINT[i].slice(0, 5), t).toEqual([TINT_COLORS[t], rgbHex(dark.surfaces[0].rgb), rgbHex(light.surfaces[0].rgb), rgbHex(light.accent), rgbHex(dark.accent)]);
    });
  });
});

describe("cream, the seventh tint", () => {
  it("is one table of its five colors, the theme's (theme/tokens.ts)", () => {
    expect(Object.values(CREAM).sort()).toEqual(["#241b00", "#e2d48a", "#f2e49a", "#f5c518", "#feffef"]);
  });
  it("is what the themes show: the tint, the light page, the pastel page and panel, the ink on gold", () => {
    const light = themeColors("animatic", "light", "tint-cream"), pastel = themeColors("animatic", "pastel", "tint-cream");
    expect(TINT_COLORS["tint-cream"]).toBe(CREAM.gold);
    expect(rgbHex(light.surfaces[0].rgb)).toBe(CREAM.page);
    expect(rgbHex(light.fill.ink)).toBe(CREAM.ink);
    expect([rgbHex(pastel.surfaces[0].rgb), rgbHex(pastel.surfaces[1].rgb)]).toEqual([CREAM.pastel, CREAM.panel]);
    expect(rgbHex(themeColors("animatic", "vivid", "tint-cream").ink)).toBe(CREAM.ink);
  });
});

describe("the picture colors", () => {
  it("every color in a picture is a tint shade or a companion of the palette, and FAMILY is palette.ts", () => {
    const allowed = new Set<string>([...TINT.flatMap((r) => r.slice(0, 5) as string[]), ...FAMILY.flat(), ...Object.values(CREAM)]);
    expect(FAMILY).toEqual(TINTS.filter((t) => t !== "tint-cream").map((t) => [COMPANIONS[t].light, COMPANIONS[t].deep]));
    for (let i = 0; i < 1500; i++) {
      const id = bytesToHex(sha256(new TextEncoder().encode("accent-" + i)));
      for (const c of tokenAvatar(id).match(/#[0-9a-f]{6}/g) ?? []) expect(allowed.has(c), c).toBe(true);
    }
  });
});

describe("the agent pictures", () => {
  it("has the 64 shared vectors", () => expect(vectors).toHaveLength(64));
  it("draws every Rooms wall pattern and size as avatars.py does (one vector per pattern)", () => {
    expect(roomsWalls.map((v) => v.walls).sort((a, b) => a - b)).toEqual([...Array(16).keys()]);
    expect(new Set(roomsWalls.map((v) => v.size)).size).toBe(8);
    for (const v of roomsWalls) expect(sha(tokenAvatar(v.id))).toBe(v.token);
  });
  it("draws every Rooms floor mark as avatars.py does (one vector per mark)", () => {
    expect(roomsMarks.map((v) => v.mark).sort((a, b) => a - b)).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]);
    for (const v of roomsMarks) expect(sha(tokenAvatar(v.id))).toBe(v.token);
  });
  it("draws the token picture the shared vectors name, for every id", () => {
    for (const v of vectors) expect(sha(tokenAvatar(v.id))).toBe(v.token);
  });
  it("draws, for ids outside the Cube places, the pictures the design with Cube draws (turning Cube on changes none of them)", () => {
    expect(fullDesign.length).toBeGreaterThanOrEqual(64);
    for (const v of fullDesign) {
      expect(CUBE_PLACES).not.toContain(parseInt(v.id.slice(62), 16) % 16);
      expect(sha(tokenAvatar(v.id))).toBe(v.token);
    }
  });
  it("draws Rooms or Strata in a Cube place, alternating by the last byte's high nibble", () => {
    expect(new Set(cubeFallback.map((v) => v.draws))).toEqual(new Set(["rooms", "strata"]));
    for (const v of cubeFallback) {
      const last = parseInt(v.id.slice(62), 16);
      expect(CUBE_PLACES).toContain(last % 16);
      expect(v.draws).toBe((last >> 4) % 2 ? "strata" : "rooms");
      expect(tokenAvatar(v.id)).toBe(v.draws === "strata" ? strata(v.id) : rooms(v.id));
      expect(sha(tokenAvatar(v.id))).toBe(v.token);
    }
  });
  it("stays under the registration's 1,024 bytes as a data URI, over 5,000 ids", () => {
    let biggest = 0;
    for (let i = 0; i < 5000; i++) {
      const svg = tokenAvatar(bytesToHex(sha256(new TextEncoder().encode("size-" + i))));
      biggest = Math.max(biggest, "data:image/svg+xml;base64,".length + Math.ceil(new TextEncoder().encode(svg).length / 3) * 4);
    }
    expect(biggest).toBeLessThan(1024);
  });
  it("is plain SVG: no script, text, outside reference or size", () => {
    for (const v of vectors) for (const svg of [tokenAvatar(v.id)]) {
      expect(svg).toMatch(/^<svg xmlns="http:\/\/www\.w3\.org\/2000\/svg" viewBox="0 0 32 32">/);
      for (const bad of ["<script", "<text", "<image", "href", "<filter", " width=\"32", "onload"]) expect(svg).not.toContain(bad);
    }
  });
});
