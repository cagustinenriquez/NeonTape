// The big number at the top: equity, this session's result, and the line of the last minutes.
import { computed, ref, watch } from 'vue';
import { num, pct, tone } from '../format.js';
import { Spark } from './spark.js';

export const Hero = {
  components: { Spark },
  props: { account: Object, report: Object, line: Array, quote: String },
  setup(props) {
    const flash = ref(''), losing = computed(() => props.report.result_pct < 0);
    let timer;
    watch(() => props.account.equity, (now, before) => {
      if (before == null || now === before) return;
      flash.value = now > before ? 'up' : 'down';
      clearTimeout(timer);
      timer = setTimeout(() => { flash.value = ''; }, 800);
    });
    return { flash, losing, num, pct, tone };
  },
  template: `
    <section class="panel span-12 hero" data-accent="pink">
      <i class="tw" style="--x: 3%;  --y: 14%; --d: 0s"></i>
      <i class="tw" style="--x: 47%; --y: 78%; --d: -1.4s"></i>
      <i class="tw" style="--x: 96%; --y: 88%; --d: -.7s"></i>
      <div class="hero__text">
        <p class="kicker">Equity right now</p>
        <p class="hero__number" :class="flash">{{ num(account.equity) }}<small>{{ quote }}</small></p>
        <p class="hero__delta" :class="tone(report.result_pct)">
          {{ report.result_pct > 0 ? '▲' : losing ? '▼' : '◆' }} {{ pct(report.result_pct) }}
          <span>this session, after fees and AI cost</span>
        </p>
        <dl class="facts">
          <div><dt>Cash</dt><dd>{{ num(account.cash) }}</dd></div>
          <div><dt>Session start</dt><dd>{{ num(report.start_equity) }}</dd></div>
          <div><dt>Trading fees</dt><dd>{{ num(report.fees_paid + report.fees_due) }}</dd></div>
          <div><dt>AI cost</dt><dd>{{ num(report.ai_cost, 4) }}</dd></div>
        </dl>
      </div>
      <div class="hero__chart">
        <p class="stamp" :class="{ 'stamp--win': report.verdict.won }">
          {{ report.verdict.won ? 'WIN' : 'NO WIN' }}<small>{{ report.verdict.rule }}</small>
        </p>
        <Spark :values="line" :down="losing" class="hero__spark"/>
        <p class="hero__axis"><span>5 minutes ago</span><span>now</span></p>
      </div>
    </section>`,
};
