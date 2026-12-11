// How the dashboard shows numbers, coins and times.
import { reactive } from 'vue';

const digits = (max) => ({ maximumFractionDigits: max });

export const num = (v, d = 2) => {
  const n = Number(v);
  return v == null || v === '' || !Number.isFinite(n) ? '–'
    : n.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
};
export const price = (v) => (v == null ? '–' : Number(v).toLocaleString('en-US', digits(8)));
export const qty = (v) => (v == null ? '–' : Number(v).toLocaleString('en-US', digits(8)));
export const signed = (v, d = 2) => (v == null || v === 0 ? '' : v > 0 ? '+' : '') + num(v, d);
export const pct = (v, d = 2) => (v == null ? '–' : (v > 0 ? '+' : '') + num(v, d) + ' %');

/** "BTCUSDT" -> "BTC" when the quote asset is USDT. */
export const coin = (symbol, quote) => (quote && symbol.endsWith(quote) ? symbol.slice(0, -quote.length) : symbol);

// Full coin names ("Bitcoin") by symbol, from the coins the run tracks (D30).
const names = reactive({});
export const setNames = (coins) => coins.forEach((c) => { if (c.name) names[c.symbol] = c.name; });
/** "BTCUSDT" -> "Bitcoin"; the short ticker when the name is not known. */
export const coinName = (symbol, quote) => names[symbol] || coin(symbol, quote);

export const clock = (ms) => (ms ? new Date(ms).toLocaleTimeString('en-GB', { hour12: false }) : '–');
export const stamp = (ms) => (ms ? new Date(ms).toLocaleString('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', hour12: false }) : '–');

/** A length of time in words: "3d 4h", "1h 05m", "42s". */
export function span(ms) {
  const s = Math.max(0, Math.floor(ms / 1000)), d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60), pad = (n) => String(n).padStart(2, '0');
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${pad(m)}m`;
  return m ? `${m}m ${pad(s % 60)}s` : `${s % 60}s`;
}

/** A CSS class for a profit or loss: "up", "down" or "". */
export const tone = (v) => (v == null || v === 0 ? '' : v > 0 ? 'up' : 'down');

/** A stable hue per coin, for its avatar. */
export const hue = (text) => [...text].reduce((h, ch) => (h * 31 + ch.charCodeAt(0)) % 360, 7);
