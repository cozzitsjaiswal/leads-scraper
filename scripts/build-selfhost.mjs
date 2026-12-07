/**
 * Build the self-hosted server into dist/selfhost/.
 *
 * The server is bundled so `node dist/selfhost/server.mjs` runs it directly.
 * The dashboard is copied next to the bundle because the server reads it from
 * disk at startup.
 */
import { build } from "esbuild";
import { copyFile, mkdir } from "node:fs/promises";

const outdir = "dist/selfhost";
await mkdir(outdir, { recursive: true });

await build({
  entryPoints: ["selfhost/server.ts"],
  bundle: true,
  platform: "node",
  format: "esm",
  target: "node22",
  outfile: `${outdir}/server.mjs`,
  // node:sqlite is a builtin; nodemailer is bundled.
  external: ["node:sqlite"],
  banner: { js: "import { createRequire as __cr } from 'node:module'; const require = __cr(import.meta.url);" },
  logLevel: "info",
});

await copyFile("selfhost/dashboard.html", `${outdir}/dashboard.html`);
console.log(`built ${outdir}/server.mjs and dashboard.html`);
