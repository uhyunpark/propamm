// Read-only public funding pulls. Node 22, no deps. Output: funding.csv, snapshot_*.json
import fs from 'node:fs';
const COINS = ['BTC','ETH','SOL','XRP','DOGE','BNB','ADA','AVAX','LINK','SUI','LTC','DOT','AAVE'];
const NOW = Date.now(), DAY = 864e5, START = NOW - 91 * DAY;
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function j(url, opts, delay) {
  for (let a = 0; a < 6; a++) {
    await sleep(delay);
    try {
      const r = await fetch(url, opts);
      if (r.status === 429 || r.status === 418 || r.status === 403) { await sleep(3000 * (a + 1)); continue; }
      if (!r.ok) return { err: r.status };
      return await r.json();
    } catch (e) { await sleep(1000); }
  }
  return { err: 'fail' };
}
const rows = []; // venue,coin,ts,rate
const push = (v, c, ts, rate) => rows.push([v, c, ts, rate]);

// Binance: ascending, limit 1000
for (const c of COINS) {
  const d = await j(`https://fapi.binance.com/fapi/v1/fundingRate?symbol=${c}USDT&startTime=${START}&limit=1000`, {}, 250);
  if (!Array.isArray(d)) { console.error('binance', c, d); continue; }
  d.forEach(x => push('binance', c, x.fundingTime, x.fundingRate));
}
// Bybit: descending, limit 200, page by endTime
for (const c of COINS) {
  let end = NOW, got = 0;
  while (end > START) {
    const d = await j(`https://api.bybit.com/v5/market/funding/history?category=linear&symbol=${c}USDT&startTime=${START}&endTime=${end}&limit=200`, {}, 250);
    const l = d?.result?.list; if (!l || !l.length) { if (!l) console.error('bybit', c, d); break; }
    l.forEach(x => push('bybit', c, +x.fundingRateTimestamp, x.fundingRate)); got += l.length;
    const oldest = Math.min(...l.map(x => +x.fundingRateTimestamp));
    if (l.length < 200) break; end = oldest - 1;
  }
}
// OKX: descending, limit 100, page with `after` = older than ts
for (const c of COINS) {
  let after = NOW + 1;
  for (let p = 0; p < 6; p++) {
    const d = await j(`https://www.okx.com/api/v5/public/funding-rate-history?instId=${c}-USDT-SWAP&after=${after}&limit=100`, {}, 350);
    const l = d?.data; if (!l || !l.length) { if (!l) console.error('okx', c, d); break; }
    l.forEach(x => push('okx', c, +x.fundingTime, x.realizedRate ?? x.fundingRate));
    const oldest = Math.min(...l.map(x => +x.fundingTime)); if (oldest < START || l.length < 100) break; after = oldest;
  }
}
// Hyperliquid: ascending, max 500 per call, page by startTime
for (const c of COINS) {
  let st = START;
  for (let p = 0; p < 8; p++) {
    const d = await j('https://api.hyperliquid.xyz/info', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ type: 'fundingHistory', coin: c, startTime: st }) }, 2500);
    if (!Array.isArray(d)) { console.error('hl', c, d); break; }
    d.forEach(x => push('hl', c, x.time, x.fundingRate));
    if (d.length < 500) break; st = d[d.length - 1].time + 1;
  }
}
// dedupe + write
const seen = new Set(), out = ['venue,coin,ts,rate'];
for (const r of rows) { const k = r.join('|').split('|').slice(0, 3).join('|'); if (seen.has(k)) continue; seen.add(k); out.push(r.join(',')); }
fs.writeFileSync('funding.csv', out.join('\n'));
console.log('rows', out.length - 1, 'now', new Date(NOW).toISOString());
