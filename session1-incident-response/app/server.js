// Demo web app for "Automating Incident Response with Azure AI".
// Every request parses the APP_CONFIG app setting. A bad value (for example invalid JSON)
// makes every request fail with HTTP 500, which is the break the pipeline detects and fixes.
const http = require('http');
const port = process.env.PORT || 8080;

function loadConfig() {
  const raw = process.env.APP_CONFIG;
  if (!raw) throw new Error('APP_CONFIG is not set');
  const cfg = JSON.parse(raw); // throws on invalid JSON
  if (typeof cfg.catalogPageSize !== 'number' || cfg.catalogPageSize < 1) {
    throw new Error('APP_CONFIG.catalogPageSize must be a positive number');
  }
  return cfg;
}

http.createServer((req, res) => {
  try {
    const cfg = loadConfig();
    if (req.url === '/health') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify({ status: 'ok' }));
    }
    const items = Array.from({ length: cfg.catalogPageSize }, (_, i) => `Ninja gadget #${i + 1}`);
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ items }));
  } catch (err) {
    console.error(`Request failed: ${err.message}`);
    res.writeHead(500, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ error: 'Configuration error' }));
  }
}).listen(port, () => console.log(`Listening on ${port}`));
