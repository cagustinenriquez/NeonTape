// Buy, sell or move a position's levels: one form, checked by the server.
import { coinName, num, price, qty } from '../format.js';

export const TradeDialog = {
  props: { task: Object, position: Object, ticker: Object, limits: Object, strategy: Object, account: Object, quote: String },
  emits: ['close', 'submit'],
  directives: { focus: { mounted: (el) => el.focus() } },
  data() {
    const limits = this.limits || {}, equity = Number(this.account.equity || 0);
    // What one order may spend: the order limit, minus the cash reserve the rules keep.
    const room = Math.min(equity * Number(limits.max_trade_pct || 0) / 100,
                          Number(this.account.cash || 0) - equity * Number(limits.min_cash_reserve_pct || 0) / 100);
    return {
      amount: room >= 1 ? (Math.floor(room * 90) / 100).toFixed(2) : '',     // 90 % of the room, in whole cents
      percent: '100', limit: '', stop: '', target: '',
    };
  },
  computed: {
    coin() { return this.position ? this.position.symbol : this.task.symbol; },
    title() {
      const name = coinName(this.coin, this.quote);
      return { buy: `Buy ${name}`, sell: `Sell ${name}`, levels: `Move levels · ${name}` }[this.task.mode];
    },
    maxOrder() { return Number(this.account.equity || 0) * Number(this.limits.max_trade_pct || 0) / 100; },
    stopHint() { return `${num(this.limits.max_stop_loss_pct, 1)} % (the most the rules allow)`; },
    targetHint() { return `${num(this.strategy.take_profit_guidance[0], 1)} % (the style's lowest take-profit)`; },
    canSubmit() {
      const ok = (v) => Number.isFinite(Number(v)) && Number(v) > 0;
      if (this.task.mode === 'buy') return ok(this.amount);
      if (this.task.mode === 'sell') return ok(this.percent) && Number(this.percent) <= 100;
      return ok(this.stop) || ok(this.target);
    },
  },
  methods: {
    num, price, qty,
    submit() {
      const n = (v) => (v === '' ? null : Number(v)), mode = this.task.mode, symbol = this.coin;
      if (mode === 'buy') {
        this.$emit('submit', '/api/buy', { symbol, quote_amount: Number(this.amount), limit_price: n(this.limit),
                                           stop_loss_pct: n(this.stop), take_profit_pct: n(this.target) });
      } else if (mode === 'sell') {
        this.$emit('submit', '/api/sell', { symbol, percent: Number(this.percent), limit_price: n(this.limit) });
      } else {
        this.$emit('submit', '/api/levels', { symbol, stop_loss_pct: n(this.stop), take_profit_pct: n(this.target) });
      }
    },
  },
  template: `
    <div class="veil" @keydown.esc="$emit('close')" @click.self="$emit('close')">
      <form class="dialog" :data-accent="task.mode === 'buy' ? 'pink' : task.mode === 'sell' ? 'cyan' : 'yellow'" @submit.prevent="submit">
        <h2 class="tag">{{ title }}</h2>
        <button type="button" class="dialog__x" aria-label="Close" @click="$emit('close')">✕</button>

        <template v-if="task.mode === 'buy'">
          <label class="field"><span>Amount to spend <em>{{ quote }}</em></span>
            <input v-model="amount" v-focus type="number" min="0" step="0.01">
            <small>At most {{ num(maxOrder) }} in one order ({{ num(limits.max_trade_pct, 0) }} % of equity)</small>
          </label>
          <label class="field"><span>Limit price <em>optional</em></span>
            <input v-model="limit" type="number" min="0" step="any" :placeholder="'market price (last ' + price(ticker.last) + ')'">
            <small>A limit order waits until the market trades through it</small>
          </label>
          <div class="pair">
            <label class="field"><span>Stop-loss <em>% below entry</em></span>
              <input v-model="stop" type="number" min="0" step="0.1"></label>
            <label class="field"><span>Take-profit <em>% above entry</em></span>
              <input v-model="target" type="number" min="0" step="0.1"></label>
          </div>
          <p class="hint">Left empty, the rules use {{ stopHint }} and {{ targetHint }}.</p>
        </template>

        <template v-else-if="task.mode === 'sell'">
          <p class="lead">You hold <b>{{ qty(position.quantity) }}</b>, worth <b>{{ num(position.value) }} {{ quote }}</b>.</p>
          <label class="field"><span>Sell <em>% of the position</em></span>
            <input v-model="percent" v-focus type="number" min="0" max="100" step="1"></label>
          <p class="chips">
            <button v-for="p in [25, 50, 75, 100]" :key="p" type="button" class="btn btn--tiny"
                    :class="{ chosen: Number(percent) === p }" @click="percent = String(p)">{{ p }} %</button>
          </p>
          <label class="field"><span>Limit price <em>optional</em></span>
            <input v-model="limit" type="number" min="0" step="any" :placeholder="'market price (bid ' + price(ticker.bid) + ')'"></label>
          <p class="hint">A position younger than the style's minimum holding time is not sold; only its stop-loss can.</p>
        </template>

        <template v-else>
          <p class="lead">Now: stop-loss <b class="down">{{ price(position.stop_loss) }}</b>,
            take-profit <b class="up">{{ price(position.take_profit) }}</b>.</p>
          <p class="hint">New levels are percentages away from the current price (bid {{ price(ticker.bid) }}). What you leave empty stays.</p>
          <div class="pair">
            <label class="field"><span>Stop-loss <em>% below price</em></span>
              <input v-model="stop" v-focus type="number" min="0" step="0.1"></label>
            <label class="field"><span>Take-profit <em>% above price</em></span>
              <input v-model="target" type="number" min="0" step="0.1"></label>
          </div>
        </template>

        <p class="dialog__actions">
          <button type="button" class="btn" @click="$emit('close')">Back</button>
          <button type="submit" class="btn btn--go" :disabled="!canSubmit">{{ task.mode === 'levels' ? 'Move levels' : title }}</button>
        </p>
      </form>
    </div>`,
};
