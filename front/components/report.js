// The session report: result after fees and AI cost, against the do-nothing baselines.
import { coin, coinName, num, pct, price, qty, signed, stamp, tone } from '../format.js';
import { Spark } from './spark.js';

export const ReportPanel = {
  components: { Spark },
  props: { report: Object, quote: String },
  computed: {
    trades() { return this.report.trades || {}; },
    curve() { return (this.report.curve && this.report.curve.samples) || []; },
    // This session's result next to the baselines, on one scale from the largest gain to the largest loss.
    compared() {
      const rows = [['this session', Number(this.report.result_pct || 0)]];
      for (const [name, value] of Object.entries(this.report.baselines || {})) rows.push([name, Number(value)]);
      const scale = Math.max(...rows.map(([, v]) => Math.abs(v)), 0.01);
      return rows.map(([name, value]) => ({ name, value, style: this.bar(value / scale * 50) }));
    },
    ai() { return this.report.ai; },
  },
  methods: {
    bar(half) {          // from the middle (0 %) outwards: gains to the right, losses to the left
      return half >= 0 ? { left: '50%', width: `${half}%` } : { left: `${50 + half}%`, width: `${-half}%` };
    },
    coin: (s) => coin(s, ''), name: (s) => coinName(s, ''), num, pct, price, qty, signed, stamp, tone,
  },
  template: `
    <section class="panel span-7" data-accent="cyan">
      <h2 class="tag">Session report</h2>
      <div class="report__top">
        <p class="report__result" :class="tone(report.result)">
          <small>Result, after fees and AI cost</small>
          <b>{{ signed(report.result) }} <i>{{ quote }}</i></b>
          <span>{{ pct(report.result_pct) }}</span>
          <small v-if="report.pct_per_day != null">pace {{ pct(report.pct_per_day) }} a day</small>
          <small v-else>pace: after the first hour</small>
        </p>
        <dl class="kv">
          <div><dt>Trading fees</dt><dd>{{ num(report.fees_paid + report.fees_due) }}</dd></div>
          <div><dt>AI cost</dt><dd>{{ num(report.ai_cost, 4) }}</dd></div>
          <div><dt>Realized P&L</dt><dd>{{ signed(report.realized_pnl) }}</dd></div>
          <div><dt>Unrealized P&L</dt><dd>{{ signed(report.unrealized) }}</dd></div>
        </dl>
      </div>

      <h3>Compared with, over the same time and fees</h3>
      <ul class="bars">
        <li v-for="row in compared" :key="row.name">
          <span>{{ row.name }}</span>
          <span class="bars__track"><i :class="tone(row.value)" :style="row.style"></i></span>
          <b :class="tone(row.value)">{{ pct(row.value) }}</b>
        </li>
      </ul>

      <div class="report__grid">
        <div>
          <h3>Equity this session</h3>
          <Spark :values="curve" :down="report.result < 0" class="report__curve"/>
          <p v-if="report.curve" class="foot">
            <span>low {{ num(report.curve.low) }}</span>
            <span>peak {{ num(report.curve.peak) }}</span>
            <span>max drawdown -{{ num(report.curve.max_drawdown_pct) }} %</span>
          </p>
        </div>
        <div>
          <h3>Trades</h3>
          <dl class="kv">
            <div><dt>Filled</dt><dd>{{ trades.buys }} buys, {{ trades.sells }} sells</dd></div>
            <div><dt>Volume</dt><dd>{{ num(trades.volume) }}</dd></div>
            <div><dt>Closed trades</dt><dd>{{ trades.closed ? trades.closed.length : 0 }}, {{ trades.wins }} won ({{ num(trades.win_rate_pct, 0) }} %)</dd></div>
            <div><dt>Average win / loss</dt><dd>{{ signed(trades.avg_win) }} / {{ signed(trades.avg_loss) }}</dd></div>
            <div><dt>Best / worst</dt><dd>{{ signed(trades.best && trades.best.pnl) }} / {{ signed(trades.worst && trades.worst.pnl) }}</dd></div>
          </dl>
        </div>
        <div>
          <h3>AI</h3>
          <dl v-if="ai" class="kv">
            <div><dt>Reviews</dt><dd>{{ ai.reviews }}, {{ ai.failed }} failed</dd></div>
            <div><dt>Actions</dt><dd>{{ ai.executed }} done, {{ ai.rejected }} rejected, {{ ai.holds }} holds</dd></div>
            <div><dt>Tokens</dt><dd>{{ qty(ai.usage.input_tokens) }} in, {{ qty(ai.usage.output_tokens) }} out</dd></div>
            <div><dt>Cache</dt><dd>{{ qty(ai.usage.cache_read_tokens) }} read, {{ qty(ai.usage.cache_write_tokens) }} written</dd></div>
            <div><dt>Cost</dt><dd>{{ num(ai.cost, 4) }}</dd></div>
          </dl>
          <p v-else class="empty">No AI in this run.</p>
        </div>
        <div>
          <h3>Account since it started</h3>
          <p class="report__account">{{ num(report.account_start) }} <i>→</i> {{ num(report.end_equity) }} <b :class="tone(report.account_pct)">{{ pct(report.account_pct) }}</b></p>
          <p class="foot">
            <span>{{ stamp(report.started_ms) }} to {{ stamp(report.ended_ms) }}</span>
            <span>{{ report.stop_reason }}</span>
          </p>
        </div>
      </div>
      <details v-if="report.setting_changes && report.setting_changes.length" class="bycoin" open>
        <summary>Settings changed ({{ report.setting_changes.length }})</summary>
        <ul class="ctl__diff"><li v-for="c in report.setting_changes" :key="c">{{ c }}</li></ul>
      </details>
      <details v-if="report.coins && report.coins.length" class="bycoin">
        <summary>By coin</summary>
        <table class="table">
          <tbody><tr v-for="c in report.coins" :key="c.symbol">
            <td>{{ name(c.symbol) }}</td><td>{{ c.buys }} buys, {{ c.sells }} sells</td>
            <td>realized {{ signed(c.realized) }}</td><td>fees {{ num(c.fees) }}</td>
          </tr></tbody>
        </table>
      </details>
    </section>`,
};
