#!/usr/bin/env node
// Writes src/theme/theme.generated.css from src/theme/tokens.ts (`npm run build:theme`).
// The committed file is held to the tokens by src/theme/theme.generated.test.ts.
import { writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { themeCss } from "../src/theme/emitCss.ts";

const out = fileURLToPath(new URL("../src/theme/theme.generated.css", import.meta.url));
writeFileSync(out, themeCss());
console.log(`wrote ${out}`);
