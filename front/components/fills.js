// What was traded this session, newest first, and what the engine and the risk check did.
import { clock, coin, coinName, price, qty } from '../format.js';

export const Fills = {
  props: { fills: Array, report: Object, quote: String },
  setup(props) {
    const exits = (exits) => Object.entries(exits || {}).map(([kind, n]) => `${kind} ${n}`);
    return { coin: (s) => coin(s, props.quote), name: (s) => coinName(s, props.quote), clock, price, qty, exits };
  },
  template: `
    <section class="panel span-5" data-accent="mint">
      <h2 class="tag">Fills <em>{{ fills.length }}</em></h2>
      <p v-if="!fills.length" class="empty">No trade yet. Every fill pays the exchange fee <i>✦</i></p>
      <ul v-else class="olist">
        <li v-for="f in [...fills].reverse()" :key="f.order_id + f.time_ms">
          <span class="side" :class="f.side === 'buy' ? 'up' : 'down'">{{ f.side }}</span>
          <span class="olist__what">
            <b>{{ name(f.symbol) }} · {{ qty(f.quantity) }} {{ coin(f.symbol) }} at {{ price(f.price) }}</b>
            <small>{{ clock(f.time_ms) }} · fee {{ qty(f.fee) }} {{ f.fee_asset }}{{ f.maker ? ' · limit fill' : '' }}</small>
          </span>
        </li>
      </ul>
      <p class="foot">
        <span>Engine exits: {{ exits(report.exits).join(', ') || 'none' }}</span>
        <span>Risk check: {{ report.risk_rejections }} rejected</span>
      </p>
    </section>`,
};
