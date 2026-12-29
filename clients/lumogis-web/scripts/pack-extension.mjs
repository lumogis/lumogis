#!/usr/bin/env node
// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
/** Zips dist-extension/ into dist/lumogis-browser-extension.zip, all inside lumogis-browser/. */

import { mkdirSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { zipSync } from "fflate";

const root = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const source = process.argv[2] ? path.resolve(process.argv[2]) : path.join(root, "dist-extension");
const target = process.argv[3] ? path.resolve(process.argv[3]) : path.join(root, "dist", "lumogis-browser-extension.zip");

const manifest = JSON.parse(readFileSync(path.join(source, "manifest.json"), "utf8"));
if (manifest.host_permissions) {
  console.error("pack-extension: this build grants hosts up front (a test build); not packing it.");
  process.exit(1);
}

const files = {};
for (const name of readdirSync(source, { recursive: true })) {
  const file = path.join(source, name);
  if (statSync(file).isFile()) files[`lumogis-browser/${name.split(path.sep).join("/")}`] = readFileSync(file);
}
mkdirSync(path.dirname(target), { recursive: true });
writeFileSync(target, zipSync(files, { level: 9 }));
console.log(`Packed ${Object.keys(files).length} files into ${path.relative(root, target)}`);
