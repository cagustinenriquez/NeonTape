// The streamed coins: price line, last price and a Buy button.
import { coin, coinName, hue, num, pct, price, tone } from '../format.js';
import { Spark } from './spark.js';

export const Market = {
  components: { Spark },
  props: { coins: Array, quote: String },
  emits: ['buy'],
  setup(props) {
    // Change over the candles shown in the price line (about the last hour).
    const change = (c) => {
      const v = c.closes.filter((x) => x != null);
      return v.length > 1 ? ((v[v.length - 1] / v[0]) - 1) * 100 : null;
    };
    return { change, losing: (c) => change(c) !== null && change(c) < 0,
             coin: (s) => coin(s, props.quote), name: (s) => coinName(s, props.quote), hue, num, pct, price, tone };
  },
  template: `
    <section class="panel span-5" data-accent="cyan">
      <h2 class="tag">Coins</h2>
      <table class="table table--coins">
        <thead><tr><th>Coin</th><th>Last hour</th><th>Last price</th><th></th></tr></thead>
        <tbody>
          <tr v-for="c in coins" :key="c.symbol">
            <td>
              <span class="who"><i class="avatar avatar--sm" :style="{ '--hue': hue(c.symbol) }">{{ coin(c.symbol) }}</i>
              <span class="who__text"><b>{{ name(c.symbol) }}</b><small>{{ coin(c.symbol) }}<em v-if="!c.tradable" class="mini">sell only</em></small></span></span>
            </td>
            <td class="cell--line">
              <Spark :values="c.closes" :down="losing(c)"/>
              <b :class="tone(change(c))">{{ pct(change(c)) }}</b>
            </td>
            <td class="num">{{ price(c.last) }}<small>{{ num(c.spread_bps, 2) }} bps spread</small></td>
            <td><button class="btn btn--tiny btn--pink" :disabled="!c.tradable" @click="$emit('buy', c.symbol)">Buy</button></td>
          </tr>
        </tbody>
      </table>
    </section>`,
};
