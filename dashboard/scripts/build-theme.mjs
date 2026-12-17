#!/usr/bin/env node
// Writes src/theme/theme.generated.css from src/theme/tokens.ts (`npm run build:theme`), and the result card's looks
// (src/emporia/data/card_looks.json, read by emporia/brand.py). Tests hold both committed files to the tokens.
import { writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { themeCss } from "../src/theme/emitCss.ts";
import { cardLooksJson } from "../src/theme/cardLooks.ts";

const out = fileURLToPath(new URL("../src/theme/theme.generated.css", import.meta.url));
writeFileSync(out, themeCss());
console.log(`wrote ${out}`);
const looks = fileURLToPath(new URL("../../src/emporia/data/card_looks.json", import.meta.url));
writeFileSync(looks, cardLooksJson());
console.log(`wrote ${looks}`);
