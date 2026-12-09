import { copyFileSync, mkdirSync, readdirSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const publicFiles = ["demo.css", "demo.js", "index.html"];
const headers = {
  "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
  "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff",
  "X-Robots-Tag": "noindex, nofollow",
};

export function inspectDemo(destination) {
  function names(path) {
    return readdirSync(path, { withFileTypes: true }).sort((a, b) =>
      a.name < b.name ? -1 : Number(a.name > b.name));
  }
  const entries = names(destination);
  const files = names(join(destination, "public"));
  if (entries.length !== 2 || entries[0].name !== "public" || !entries[0].isDirectory() ||
      entries[1].name !== "vercel.json" || !entries[1].isFile() ||
      files.length !== publicFiles.length ||
      !files.every((file, index) => file.isFile() && file.name === publicFiles[index])) {
    throw new Error("Demo package contains unexpected paths");
  }
}

export function packageDemo(destination) {
  mkdirSync(destination);
  mkdirSync(join(destination, "public"));
  for (const name of publicFiles) {
    copyFileSync(fileURLToPath(new URL(name, import.meta.url)), join(destination, "public", name));
  }
  const config = {
    framework: null,
    installCommand: "",
    buildCommand: "",
    outputDirectory: "public",
    git: { deploymentEnabled: false },
    headers: [{ source: "/(.*)", headers: Object.entries(headers).map(([key, value]) => ({ key, value })) }],
  };
  writeFileSync(join(destination, "vercel.json"), JSON.stringify(config, null, 2) + "\n", { flag: "wx" });
  inspectDemo(destination);
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  if (process.argv.length !== 3) throw new Error("Usage: node package.mjs <new project directory>");
  packageDemo(resolve(process.argv[2]));
}
