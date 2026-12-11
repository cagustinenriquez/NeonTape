// What the account holds, with each position's exit levels.
import { coin, coinName, hue, num, pct, price, qty, signed, stamp, tone } from '../format.js';

export const Positions = {
  props: { positions: Array, quote: String },
  emits: ['sell', 'levels'],
  setup(props) {
    const pnlPct = (p) => (p.value - p.unrealized > 0 ? (p.unrealized / (p.value - p.unrealized)) * 100 : 0);
    return { pnlPct, coin: (s) => coin(s, props.quote), name: (s) => coinName(s, props.quote), hue, num, pct, price, qty, signed, stamp, tone };
  },
  template: `
    <section class="panel span-7" data-accent="pink">
      <h2 class="tag">Positions <em>{{ positions.length }}</em></h2>
      <p v-if="!positions.length" class="empty">No coins held yet. The AI is still looking for a good trade <i>✦</i></p>
      <ul v-else class="cards">
        <li v-for="p in positions" :key="p.symbol" class="pcard">
          <p class="pcard__id">
            <i class="avatar" :style="{ '--hue': hue(p.symbol) }">{{ coin(p.symbol) }}</i>
            <b>{{ name(p.symbol) }}</b><span>{{ coin(p.symbol) }}</span>
            <strong class="pcard__pnl" :class="tone(p.unrealized)">{{ signed(p.unrealized) }}</strong>
          </p>
          <p class="pcard__value">{{ num(p.value) }} <small>{{ quote }} · {{ pct(pnlPct(p)) }}</small></p>
          <dl class="kv">
            <div><dt>Quantity</dt><dd>{{ qty(p.quantity) }}</dd></div>
            <div><dt>Entry</dt><dd>{{ price(p.avg_entry) }}</dd></div>
            <div><dt>Price now</dt><dd>{{ price(p.price) }}</dd></div>
            <div><dt>Stop-loss</dt><dd>{{ price(p.stop_loss) }}<em v-if="p.trailing"> trailing</em></dd></div>
            <div><dt>Take-profit</dt><dd>{{ price(p.take_profit) }}</dd></div>
            <div><dt>Max hold until</dt><dd>{{ stamp(p.hold_until_ms) }}</dd></div>
          </dl>
          <p class="pcard__actions">
            <button class="btn btn--tiny btn--cyan" @click="$emit('sell', p.symbol)">Sell</button>
            <button class="btn btn--tiny" @click="$emit('levels', p.symbol)">Move levels</button>
          </p>
        </li>
      </ul>
    </section>`,
};
