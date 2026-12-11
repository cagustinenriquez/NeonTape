// Limit orders that wait for the market to trade through them.
import { clock, coin, coinName, price, qty } from '../format.js';

const who = { manual: 'you', ai: 'the AI', system: 'the engine' };

export const Orders = {
  props: { orders: Array, quote: String },
  emits: ['cancel'],
  setup(props) {
    return { coin: (s) => coin(s, props.quote), name: (s) => coinName(s, props.quote), clock, price, qty, who };
  },
  template: `
    <section class="panel span-4" data-accent="yellow">
      <h2 class="tag">Open orders <em>{{ orders.length }}</em></h2>
      <p v-if="!orders.length" class="empty">Nothing waiting. A limit order rests here until the market trades through it.</p>
      <ul v-else class="olist">
        <li v-for="o in orders" :key="o.id">
          <span class="side" :class="o.side === 'buy' ? 'up' : 'down'">{{ o.side }}</span>
          <span class="olist__what">
            <b>{{ name(o.symbol) }} · {{ qty(o.quantity) }} {{ coin(o.symbol) }}</b>
            <small>limit {{ price(o.limit_price) }} · {{ clock(o.created_ms) }} · placed by {{ who[o.origin] || o.origin }}</small>
          </span>
          <button class="btn btn--tiny" @click="$emit('cancel', o.id)">Cancel</button>
        </li>
      </ul>
      <p v-if="orders.length > 1" class="olist__all">
        <button class="btn btn--tiny" @click="$emit('cancel', 'all')">Cancel all {{ orders.length }}</button>
      </p>
    </section>`,
};
