// The Controls panel: change the AI's behaviour, risk limits, timing and budget during the run (DESIGN.md 12.3).
// Nothing changes until Apply; the server checks every value with the same bounds as plan.toml.
import { coin, coinName, num } from '../format.js';

const HOUR = 3600;
const CANDLES = ['1m', '3m', '5m', '15m', '30m', '1h', '2h', '4h', '6h', '8h', '12h', '1d'];

// key, label, unit, slider range and step. Typing a value outside the slider is fine if the rules allow it.
const GROUPS = [
  ['Risk limits', 'coral', [
    ['max_trade_pct', 'Max per trade', '% of equity', 1, 50, 1],
    ['max_position_pct', 'Max per coin', '% of equity', 1, 100, 1],
    ['min_cash_reserve_pct', 'Cash kept aside', '% of equity', 0, 90, 1],
    ['max_stop_loss_pct', 'Widest stop-loss', '% below entry', 0.5, 30, 0.5],
    ['max_orders_per_hour', 'Orders per hour', 'orders', 1, 60, 1],
    ['daily_loss_limit_pct', 'Daily loss limit', '% in a day', 0.5, 50, 0.5],
    ['max_drawdown_pct', 'Kill switch', '% from peak', 1, 90, 1],
  ]],
  ['Timing', 'cyan', [
    ['price_move_pct', 'Review on a move of', '% (held coins)', 0.5, 20, 0.5],
    ['heartbeat_minutes', 'Review at least every', 'minutes', 15, 1440, 15],
    ['min_seconds_between_reviews', 'Gap between reviews', 'seconds', 0, 3600, 30],
    ['min_hold', 'Min hold', 'hours', 0, 72, 0.25],
    ['max_hold', 'Max hold (new positions)', 'hours', 1, 720, 1],
  ]],
  ['AI budget', 'yellow', [
    ['max_cost_per_day_usd', 'Spending limit', 'USD a day', 0, 20, 0.5],
  ]],
];
const HOURS = new Set(['min_hold', 'max_hold']);
const APPETITE = [['very_cautious', 'Very cautious'], ['cautious', 'Cautious'], ['balanced', 'Balanced'],
                  ['bold', 'Bold'], ['very_bold', 'Very bold']];
const ACTIVITY = [['rarely', 'Rarely'], ['normal', 'Normal'], ['actively', 'Actively']];
const SPEED = [['patient', 'Patient'], ['normal', 'Normal'], ['fast', 'Fast']];
// What the AI is told for each choice (the same words as adapters/ai/prompt.py). The risk limits always apply.
const MEANING = {
  very_cautious: 'The AI is told: protect the money first, only the strongest setups, small orders (about a quarter of the limit), close stops, and cash when in doubt.',
  cautious: 'The AI is told: take less risk, fewer trades with strong conviction, orders well under the limit, stops closer to the entry.',
  balanced: 'No extra instruction: the AI follows the plan as it is.',
  bold: 'The AI is told: take more risk, orders up to the limits, and less certain setups are acceptable. The risk limits still apply.',
  very_bold: 'The AI is told: take a lot of risk, the full per-trade limit on good setups, and speculative setups and volatile coins are acceptable. The risk limits still apply.',
  rarely: 'The AI is told: trade only clear setups; holding cash is fine.',
  normal: 'No extra instruction.',
  patient: 'The AI is told: time is not pressing; let positions develop and don\'t trade just to be active.',
  fast: 'The AI is told: profit in as little time as possible; prefer setups that can reach their take-profit within hours, and sell positions that aren\'t moving. Lower Min hold too, or it can\'t sell early.',
  actively: 'The AI is told: act on reasonable setups instead of waiting for perfect ones.',
};

// The server's values -> what the form shows (hours instead of seconds, text for numbers).
function toDraft(c) {
  const d = {};
  for (const [, , fields] of GROUPS) {
    for (const [key] of fields) d[key] = String(HOURS.has(key) ? c[key] / HOUR : c[key]);
  }
  d.candle_close = c.candle_close;
  const p = c.preferences;
  d.preferences = { risk_appetite: p.risk_appetite, activity: p.activity, speed: p.speed, focus: [...p.focus], avoid: [...p.avoid], note: p.note };
  return d;
}

// The form -> the request body.
function toBody(d) {
  const b = {};
  for (const [, , fields] of GROUPS) {
    for (const [key] of fields) b[key] = HOURS.has(key) ? Math.round(Number(d[key]) * HOUR) : d[key];
  }
  b.candle_close = d.candle_close;
  b.preferences = { ...d.preferences };
  return b;
}

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

export const ControlsPanel = {
  props: { controls: Object, coins: Array, quote: String },
  emits: ['close', 'submit', 'choose'],
  data() { return { draft: toDraft(this.controls.current), GROUPS, CANDLES, APPETITE, ACTIVITY, SPEED, MEANING }; },
  computed: {
    aiMeaning() {
      const c = (this.controls.ai_choices || []).find((x) => x.key === this.controls.ai_choice);
      if (!c) return '';
      return c.key === 'council'
        ? `${c.label}. They deliberate; a trade happens only if all of them propose it. Costs the sum of all models.`
        : `${c.label}: one model decides.`;
    },
    base() { return toDraft(this.controls.current); },
    // What Apply would change, in words.
    diff() {
      const out = [];
      for (const [, , fields] of GROUPS) {
        for (const [key, label, unit] of fields) {
          if (Number(this.draft[key]) !== Number(this.base[key])) out.push(`${label}: ${this.base[key]} → ${this.draft[key]} ${unit}`);
        }
      }
      if (this.draft.candle_close !== this.base.candle_close) out.push(`Review candle: ${this.base.candle_close} → ${this.draft.candle_close}`);
      const p = this.draft.preferences, q = this.base.preferences;
      if (p.risk_appetite !== q.risk_appetite) out.push(`Risk appetite: ${q.risk_appetite} → ${p.risk_appetite}`);
      if (p.activity !== q.activity) out.push(`Activity: ${q.activity} → ${p.activity}`);
      if (p.speed !== q.speed) out.push(`Speed: ${q.speed} → ${p.speed}`);
      if (!same([...p.focus].sort(), [...q.focus].sort())) out.push(`Focus: ${this.names(p.focus)}`);
      if (!same([...p.avoid].sort(), [...q.avoid].sort())) out.push(`Avoid: ${this.names(p.avoid)}`);
      if (p.note.trim() !== q.note) out.push('Note to the AI changed');
      return out;
    },
    changedFromPlan() { return !same(this.controls.current, this.controls.plan); },
    history() { return [...this.controls.changes].reverse(); },
  },
  methods: {
    num,
    name(s) { return coinName(s, this.quote); },
    names(list) { return list.length ? list.map((s) => coin(s, this.quote)).join(', ') : 'none'; },
    // A coin chip cycles: no preference -> focus -> avoid -> no preference.
    stance(s) {
      const p = this.draft.preferences;
      return p.focus.includes(s) ? 'focus' : p.avoid.includes(s) ? 'avoid' : '';
    },
    cycle(s) {
      const p = this.draft.preferences, now = this.stance(s);
      p.focus = p.focus.filter((x) => x !== s);
      p.avoid = p.avoid.filter((x) => x !== s);
      if (now === '') p.focus.push(s);
      else if (now === 'focus') p.avoid.push(s);
    },
    when(ms) { return new Date(ms).toLocaleTimeString('en-GB', { hour12: false, hour: '2-digit', minute: '2-digit' }); },
    apply() { this.$emit('submit', '/api/controls', toBody(this.draft)); },
    reset() { this.$emit('submit', '/api/controls/reset'); },
    undo() { this.draft = toDraft(this.controls.current); },
  },
  template: `
    <div class="veil" @keydown.esc="$emit('close')" @click.self="$emit('close')">
      <form class="dialog dialog--wide" data-accent="violet" @submit.prevent="apply">
        <h2 class="tag">Controls</h2>
        <button type="button" class="dialog__x" aria-label="Close" @click="$emit('close')">✕</button>
        <p class="hint">Changes last until this run ends; plan.toml stays as it is. Only you can change these, never the AI,
          and every change is listed in the session report.</p>

        <section class="ctl" data-accent="violet">
          <h3>AI behaviour</h3>
          <div v-if="controls.ai_choices && controls.ai_choices.length > 1" class="ctl__row">
            <span class="ctl__label">Who decides</span>
            <span class="chips"><button v-for="c in controls.ai_choices" :key="c.key" type="button" class="btn btn--tiny"
              :class="{ chosen: controls.ai_choice === c.key }" :title="c.label"
              @click="$emit('choose', c.key)">{{ c.key === 'council' ? 'Council' : c.key.split('/').pop() }}</button></span>
          </div>
          <p v-if="controls.ai_choices && controls.ai_choices.length > 1" class="hint ctl__meaning">
            {{ aiMeaning }} Switches at once (no Apply); a review under way finishes first.</p>
          <div class="ctl__row">
            <span class="ctl__label">Risk appetite</span>
            <span class="chips"><button v-for="[v, l] in APPETITE" :key="v" type="button" class="btn btn--tiny"
              :class="{ chosen: draft.preferences.risk_appetite === v }" @click="draft.preferences.risk_appetite = v">{{ l }}</button></span>
          </div>
          <p class="hint ctl__meaning">{{ MEANING[draft.preferences.risk_appetite] }}</p>
          <div class="ctl__row">
            <span class="ctl__label">Trades</span>
            <span class="chips"><button v-for="[v, l] in ACTIVITY" :key="v" type="button" class="btn btn--tiny"
              :class="{ chosen: draft.preferences.activity === v }" @click="draft.preferences.activity = v">{{ l }}</button></span>
          </div>
          <p class="hint ctl__meaning">{{ MEANING[draft.preferences.activity] }}</p>
          <div class="ctl__row">
            <span class="ctl__label">Speed</span>
            <span class="chips"><button v-for="[v, l] in SPEED" :key="v" type="button" class="btn btn--tiny"
              :class="{ chosen: draft.preferences.speed === v }" @click="draft.preferences.speed = v">{{ l }}</button></span>
          </div>
          <p class="hint ctl__meaning">{{ MEANING[draft.preferences.speed] }}</p>
          <p class="ctl__label">Coins <small>click: ★ focus → ⛔ avoid (the AI can't buy it) → no preference</small></p>
          <p class="ctl__coins">
            <button v-for="c in coins" :key="c.symbol" type="button" class="coinchip" :class="stance(c.symbol)"
                    :title="c.symbol" @click="cycle(c.symbol)">
              <i v-if="stance(c.symbol) === 'focus'">★</i><i v-else-if="stance(c.symbol) === 'avoid'">⛔</i>{{ name(c.symbol) }}
            </button>
          </p>
          <label class="field"><span>Note to the AI <em>{{ draft.preferences.note.length }} / 500</em></span>
            <textarea v-model="draft.preferences.note" maxlength="500" rows="2"
                      placeholder="e.g. prefer trend-following entries; avoid coins that just spiked"></textarea>
          </label>
        </section>

        <section v-for="[title, accent, fields] in GROUPS" :key="title" class="ctl" :data-accent="accent">
          <h3>{{ title }}</h3>
          <div v-if="title === 'Timing'" class="ctl__row">
            <span class="ctl__label">Review candle</span>
            <select v-model="draft.candle_close" class="ctl__select">
              <option v-for="c in CANDLES" :key="c" :value="c">{{ c }}</option>
            </select>
          </div>
          <div v-for="[key, label, unit, min, max, step] in fields" :key="key" class="ctl__row">
            <span class="ctl__label">{{ label }}</span>
            <input v-model="draft[key]" type="range" :min="min" :max="max" :step="step" class="ctl__range">
            <span class="ctl__value"><input v-model="draft[key]" type="number" min="0" step="any"><em>{{ unit }}</em></span>
          </div>
        </section>

        <div v-if="diff.length" class="alert">
          <b>Apply will change:</b>
          <ul class="ctl__diff"><li v-for="d in diff" :key="d">{{ d }}</li></ul>
        </div>

        <details v-if="history.length" class="ctl__history">
          <summary>Changes this run ({{ history.length }})</summary>
          <ul><li v-for="h in history" :key="h.time_ms"><b>{{ when(h.time_ms) }}</b> {{ h.changes.join('; ') }}</li></ul>
        </details>

        <p class="dialog__actions">
          <button type="button" class="btn" :disabled="!changedFromPlan" @click="reset">Reset to plan</button>
          <button type="button" class="btn" :disabled="!diff.length" @click="undo">Undo edits</button>
          <button type="submit" class="btn btn--go" :disabled="!diff.length">Apply {{ diff.length || '' }}</button>
        </p>
      </form>
    </div>`,
};
