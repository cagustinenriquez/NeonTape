// Risk rules in play: drawdown against the kill switch, the day against the daily limit, the order rate.
import { computed } from 'vue';
import { num, pct } from '../format.js';

const clamp = (v) => Math.max(0, Math.min(100, v));

export const RiskPanel = {
  props: { risk: Object, limits: Object },
  setup(props) {
    // Today's result on a scale from the daily limit (0 %) to the same gain (100 %); no change is at 50 %.
    const today = computed(() => {
      const limit = Number(props.limits.daily_loss_limit_pct);
      return limit > 0 ? clamp(((props.risk.day_pct + limit) / (2 * limit)) * 100) : 50;
    });
    // The bar runs from the middle (no change) to where today stands.
    const bar = computed(() => {
      const t = today.value;
      return t < 50 ? { left: `${t}%`, width: `${50 - t}%` } : { left: '50%', width: `${t - 50}%` };
    });
    const drawdown = computed(() => clamp((props.risk.drawdown_pct / props.limits.max_drawdown_pct) * 100));
    return { today, bar, drawdown, num, pct };
  },
  template: `
    <section class="panel span-3" data-accent="coral">
      <h2 class="tag">Risk</h2>
      <div class="gauge">
        <p><span>Drawdown from peak</span><b>{{ pct(-risk.drawdown_pct) }}</b></p>
        <span class="gauge__track"><i :style="{ width: drawdown + '%' }"></i></span>
        <small>kill switch at -{{ num(limits.max_drawdown_pct, 0) }} %</small>
      </div>
      <div class="gauge">
        <p><span>Today</span><b>{{ pct(risk.day_pct) }}</b></p>
        <span class="gauge__track gauge__track--day"><i :class="{ low: today < 50 }" :style="bar"></i></span>
        <small>buying stops at -{{ num(limits.daily_loss_limit_pct, 0) }} % for the day</small>
      </div>
      <p class="rate">
        <span>New orders this hour</span>
        <span class="dots">
          <i v-for="n in Number(risk.max_orders_per_hour)" :key="n" :class="{ on: n <= risk.orders_last_hour }"></i>
        </span>
        <b>{{ risk.orders_last_hour }} / {{ risk.max_orders_per_hour }}</b>
      </p>
      <p v-if="risk.kill_switch" class="alert alert--bad">Kill switch on: {{ risk.kill_reason }}. Press Resume to buy again.</p>
      <p v-else-if="risk.daily_limit_hit" class="alert">Daily loss limit reached. No buying until tomorrow (UTC).</p>
      <p v-else class="alert alert--ok">All clear. The rules run in code, so the AI cannot break them.</p>
    </section>`,
};
