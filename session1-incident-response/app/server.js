// Demo web app for "Automating Incident Response with Azure AI".
// Every request reads the product list from Cosmos DB with the app's managed identity.
// If the database refuses the read (for example HTTP 429, out of throughput), the page returns HTTP 500.
// No packages needed. The https module is used so Application Insights can record each database call.
const http = require('http');
const https = require('https');
const port = process.env.PORT || 8080;
const cosmos = new URL(process.env.COSMOS_ENDPOINT || 'https://localhost');
const PARTITION = 'gadgets';

function send(lib, options, body) {
  return new Promise((resolve, reject) => {
    const req = lib.request(options, (res) => {
      let text = '';
      res.on('data', (c) => { text += c; });
      res.on('end', () => resolve({ status: res.statusCode, text }));
    });
    req.setTimeout(5000, () => req.destroy(new Error('timed out after 5s')));
    req.on('error', reject);
    req.end(body);
  });
}

let token = { value: '', expires: 0 };
async function getToken() {
  if (Date.now() < token.expires) return token.value;
  const url = new URL(process.env.IDENTITY_ENDPOINT);
  const r = await send(http, {
    host: url.hostname,
    port: url.port,
    path: `${url.pathname}?api-version=2019-08-01&resource=https://cosmos.azure.com`,
    headers: { 'X-IDENTITY-HEADER': process.env.IDENTITY_HEADER },
  });
  if (r.status !== 200) throw new Error(`Managed identity token request failed: HTTP ${r.status}`);
  const t = JSON.parse(r.text);
  token = { value: t.access_token, expires: Number(t.expires_on) * 1000 - 300000 };
  return token.value;
}

async function products(body, headers) {
  const r = await send(https, {
    host: cosmos.hostname,
    path: '/dbs/shop/colls/products/docs',
    method: 'POST',
    headers: {
      authorization: encodeURIComponent(`type=aad&ver=1.0&sig=${await getToken()}`),
      'x-ms-date': new Date().toUTCString(),
      'x-ms-version': '2018-12-31',
      'x-ms-documentdb-partitionkey': JSON.stringify([PARTITION]),
      'User-Agent': 'gadget-shop-web',
      ...headers,
    },
  }, JSON.stringify(body));
  if (r.status >= 300) {
    let why = '';
    try { why = JSON.parse(r.text).message.split('\n')[0].slice(0, 200); } catch { /* no detail */ }
    throw new Error(`Database call failed: HTTP ${r.status} ${why}`);
  }
  return JSON.parse(r.text);
}

async function listProducts() {
  const result = await products(
    { query: 'SELECT c.name FROM c', parameters: [] },
    { 'Content-Type': 'application/query+json', 'x-ms-documentdb-isquery': 'True' },
  );
  return result.Documents.map((d) => d.name);
}

async function seed() {
  for (let i = 1; i <= 20; i++) {
    await products(
      { id: String(i), category: PARTITION, name: `Ninja gadget #${i}` },
      { 'Content-Type': 'application/json', 'x-ms-documentdb-is-upsert': 'True' },
    );
  }
}

http.createServer(async (req, res) => {
  const reply = (code, body) => {
    res.writeHead(code, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify(body));
  };
  if (req.url === '/health') return reply(200, { status: 'ok' }); // the app process is up; does not touch the database
  try {
    let items = await listProducts();
    if (!items.length) { await seed(); items = await listProducts(); }
    reply(200, { items });
  } catch (err) {
    console.error(`${req.method} ${req.url} failed: ${err.message}`);
    reply(500, { error: 'Something went wrong' });
  }
}).listen(port, () => console.log(`Listening on ${port}`));
