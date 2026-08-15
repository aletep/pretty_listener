import { createReadStream } from "node:fs";
import { access, stat } from "node:fs/promises";
import { createServer } from "node:http";
import { fileURLToPath } from "node:url";
import path from "node:path";

const defaultRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../dist",
);
const root = path.resolve(process.env.PREVIEW_ROOT ?? defaultRoot);
const host = process.env.HOST ?? "0.0.0.0";
const port = Number(process.env.PORT ?? 4173);
const mime = new Map([
  [".css", "text/css; charset=utf-8"],
  [".html", "text/html; charset=utf-8"],
  [".ico", "image/x-icon"],
  [".js", "text/javascript; charset=utf-8"],
  [".json", "application/json; charset=utf-8"],
  [".mjs", "text/javascript; charset=utf-8"],
  [".png", "image/png"],
  [".svg", "image/svg+xml"],
  [".wasm", "application/wasm"],
  [".xml", "application/xml; charset=utf-8"],
]);

async function existingFile(candidate) {
  try {
    const details = await stat(candidate);
    if (details.isFile()) return candidate;
    if (details.isDirectory()) {
      const index = path.join(candidate, "index.html");
      await access(index);
      return index;
    }
  } catch {
    return null;
  }
  return null;
}

createServer(async (request, response) => {
  const url = new URL(
    request.url ?? "/",
    `http://${request.headers.host ?? "localhost"}`,
  );
  const decodedPath = decodeURIComponent(url.pathname);
  const safePath = path.normalize(decodedPath).replace(/^(\.\.(\/|\\|$))+/, "");
  let file = await existingFile(path.join(root, safePath));
  if (!file && decodedPath.startsWith("/app/")) {
    file = path.join(root, "app/index.html");
  }
  if (!file) {
    response.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
    response.end("Not found");
    return;
  }
  const extension = path.extname(file).toLowerCase();
  response.writeHead(200, {
    "Content-Type": mime.get(extension) ?? "application/octet-stream",
    "Cache-Control":
      extension === ".html" ? "no-cache" : "public, max-age=3600",
  });
  createReadStream(file).pipe(response);
}).listen(port, host, () => {
  console.log(`Pretty Listener preview: http://localhost:${port}`);
});
