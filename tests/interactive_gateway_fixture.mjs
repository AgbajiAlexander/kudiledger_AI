import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import { Readable } from "node:stream";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const root = process.argv[2];
const { default: entry } = await import(pathToFileURL(join(root, "api", "index.mjs")));
const { headers: [rule] } = JSON.parse(readFileSync(join(root, "vercel.json"), "utf8"));
const dashboard = readFileSync(join(root, "public", "app.html"));
const server = createServer(async (request, response) => {
  if (request.url === "/app" && request.method === "GET") {
    response.writeHead(200, {
      ...Object.fromEntries(rule.headers.map(({ key, value }) => [key, value])),
      "content-type": "text/html; charset=utf-8",
    });
    response.end(dashboard);
    return;
  }
  try {
    const body = request.headers["content-length"] || request.headers["transfer-encoding"]
      ? Readable.toWeb(request) : undefined;
    const result = await entry.fetch(new Request("http://127.0.0.1" + request.url, {
      method: request.method, headers: request.headers, body, duplex: "half",
    }));
    response.writeHead(result.status, Object.fromEntries(result.headers));
    response.end(Buffer.from(await result.arrayBuffer()));
  } catch {
    response.writeHead(400, { "cache-control": "no-store" });
    response.end();
  }
});
server.listen(0, "127.0.0.1", () => console.log(server.address().port));
