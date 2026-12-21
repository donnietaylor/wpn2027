// The runaway job: writes large report documents to the shop database as fast as it can.
// The reports and products containers share the database's throughput, so this starves the web app.
// It runs until something stops the container.
const endpoint = process.env.COSMOS_ENDPOINT.replace(/\/$/, '');
const WORKERS = 12;
const rows = 'x'.repeat(100 * 1024);
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

let token = { value: '', expires: 0 };
async function getToken() {
  if (Date.now() < token.expires) return token.value;
  const injected = process.env.IDENTITY_ENDPOINT;
  const base = injected || 'http://169.254.169.254/metadata/identity/oauth2/token';
  const headers = { Metadata: 'true' };
  if (process.env.IDENTITY_HEADER) headers['X-IDENTITY-HEADER'] = process.env.IDENTITY_HEADER;
  const version = injected ? '2019-08-01' : '2018-02-01';
  const r = await fetch(`${base}?api-version=${version}&resource=https://cosmos.azure.com`, { headers });
  if (!r.ok) throw new Error(`token: HTTP ${r.status} ${await r.text()}`);
  token = { value: (await r.json()).access_token, expires: Date.now() + 30 * 60000 };
  return token.value;
}

const seen = {};
async function worker(n) {
  for (let i = 0; ; i++) {
    try {
      const r = await fetch(`${endpoint}/dbs/shop/colls/reports/docs`, {
        method: 'POST',
        headers: {
          authorization: encodeURIComponent(`type=aad&ver=1.0&sig=${await getToken()}`),
          'x-ms-date': new Date().toUTCString(),
          'x-ms-version': '2018-12-31',
          'x-ms-documentdb-partitionkey': '["monthly"]',
          'x-ms-documentdb-is-upsert': 'True',
          'Content-Type': 'application/json',
          'User-Agent': 'reporting-job',
        },
        body: JSON.stringify({ id: `sales-${n}-${i % 5}`, period: 'monthly', rows }),
      });
      const text = await r.text();
      seen[r.status] = (seen[r.status] || 0) + 1;
      if (r.status >= 400 && r.status !== 429) {
        console.error(`HTTP ${r.status} ${text.slice(0, 300)}`);
        await sleep(3000);
      }
    } catch (e) {
      console.error(e.message);
      await sleep(3000);
    }
    await sleep(50);
  }
}

console.log('reporting-job: building monthly sales reports');
setInterval(() => console.log(`reporting-job: responses so far ${JSON.stringify(seen)}`), 10000);
for (let n = 0; n < WORKERS; n++) worker(n);
