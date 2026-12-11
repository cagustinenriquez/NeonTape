// The AI: its status, cost against the daily budget, and its latest reviews as speech bubbles.
import { clock, num } from '../format.js';

export const Brain = {
  props: { ai: Object, decisions: Array },
  computed: {
    newest() { return [...this.decisions].reverse(); },
    budgetUsed() {
      const b = Number(this.ai.budget_per_day);
      return b > 0 ? Math.min(100, (this.ai.cost_today / b) * 100) : 0;
    },
  },
  methods: {
    headline(d) { return d.outcome.split('\n')[0]; },
    rest(d) {
      const lines = d.outcome.split('\n').slice(1);
      return [lines.join('\n'), d.error ? `error: ${d.error}` : ''].filter(Boolean).join('\n');
    },
    cost(d) { return Number(d.cost_usd) > 0 ? `${num(d.cost_usd, 4)} USD` : 'free'; },
    latency(d) { return d.latency_ms ? `${(d.latency_ms / 1000).toFixed(1)} s` : ''; },
    clock,
    num,
  },
  template: `
    <section class="panel span-5" data-accent="violet">
      <h2 class="tag">AI brain</h2>
      <p class="brain__status">
        <b>{{ ai.maker === 'none' ? 'No AI in this run' : ai.model || ai.maker }}</b>
        <span>{{ ai.reviews }} review{{ ai.reviews === 1 ? '' : 's' }} this session</span>
        <span v-if="ai.reviewing" class="thinking"><i></i><i></i><i></i> thinking</span>
      </p>
      <p v-if="ai.maker !== 'none'" class="budget">
        <span class="budget__track"><i :style="{ width: budgetUsed + '%' }"></i></span>
        <span>{{ num(ai.cost_today, 4) }} of {{ num(ai.budget_per_day) }} USD today · {{ num(ai.cost_session, 4) }} this session</span>
      </p>
      <p v-if="!decisions.length" class="empty">No review yet. The first one comes at the start of the run <i>✦</i></p>
      <ul v-else class="chat">
        <li v-for="d in newest" :key="d.time_ms" :class="{ 'chat--bad': d.error }">
          <i class="avatar avatar--ai">AI</i>
          <div>
            <p class="chat__meta">{{ clock(d.time_ms) }} · {{ d.trigger }} · {{ cost(d) }}<span v-if="latency(d)"> · {{ latency(d) }}</span></p>
            <p class="bubble">{{ headline(d) }}</p>
            <details v-if="rest(d)"><summary>More</summary><pre>{{ rest(d) }}</pre></details>
          </div>
        </li>
      </ul>
    </section>`,
};
