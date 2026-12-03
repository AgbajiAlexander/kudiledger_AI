import { createHash } from "node:crypto";
import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { resolve, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const source = fileURLToPath(new URL("../../app/web/index.html", import.meta.url));
const local = name => fileURLToPath(new URL(name, import.meta.url));

function dashboardHeaders(html) {
  const policy = ["default-src 'none'", "connect-src 'self'", "frame-ancestors 'none'",
    "base-uri 'none'", "form-action 'self'"];
  for (const tag of ["script", "style"]) {
    const hashes = [...html.matchAll(new RegExp(`<${tag}\\b[^>]*>(.*?)</${tag}>`, "gs"))]
      .map(([, block]) => `'sha256-${createHash("sha256").update(block).digest("base64")}'`);
    policy.push(`${tag}-src ${hashes.join(" ") || "'none'"}`);
  }
  return Object.entries({
    "Content-Security-Policy": policy.join("; "),
    "Cache-Control": "no-store",
    "Permissions-Policy": "microphone=(), camera=(), geolocation=()",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "X-Robots-Tag": "noindex, nofollow",
    "Strict-Transport-Security": "max-age=31536000",
  }).map(([key, value]) => ({ key, value }));
}

export function packageDashboard(destination) {
  const html = readFileSync(source, "utf8").replace(/\r\n?/g, "\n");
  const config = {
    framework: null, installCommand: "", buildCommand: "", outputDirectory: "public",
    git: { deploymentEnabled: false },
    headers: [{ source: "/(.*)", headers: dashboardHeaders(html) }],
    rewrites: [
      { source: "/app", destination: "/app.html" },
      { source: "/api/v1/:path*", destination: "/api/index" },
    ],
    functions: { "api/index.mjs": { maxDuration: 15 } },
  };
  mkdirSync(destination);
  mkdirSync(join(destination, "public"));
  mkdirSync(join(destination, "api"));
  writeFileSync(join(destination, "public", "app.html"), html, { flag: "wx" });
  writeFileSync(join(destination, "vercel.json"), JSON.stringify(config, null, 2) + "\n", { flag: "wx" });
  writeFileSync(join(destination, "package.json"),
    JSON.stringify({ private: true, engines: { node: "24.x" } }) + "\n", { flag: "wx" });
  copyFileSync(local("gateway.mjs"), join(destination, "gateway.mjs"));
  copyFileSync(local("api/index.mjs"), join(destination, "api", "index.mjs"));
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
  if (process.argv.length !== 3) throw new Error("Usage: node package.mjs <new project directory>");
  packageDashboard(resolve(process.argv[2]));
}
