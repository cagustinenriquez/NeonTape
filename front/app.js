// NeonTape dashboard: one page that follows a paper-trading run (DESIGN.md 12).
import { createApp, computed, onBeforeUnmount, onMounted, reactive, ref } from 'vue';
import { Brain } from './components/brain.js';
import { ControlsPanel } from './components/controls.js';
import { TradeDialog } from './components/dialog.js';
import { Fills } from './components/fills.js';
import { Hero } from './components/hero.js';
import { Market } from './components/market.js';
import { Orders } from './components/orders.js';
import { Positions } from './components/positions.js';
import { ReportPanel } from './components/report.js';
import { RiskPanel } from './components/risk.js';
import { clock, coin, coinName, price, qty, setNames, span } from './format.js';

// What the page shows before the first message from the run arrives.
const BLANK = {
  status: {
    running: true, stop_reason: '', now_ms: 0, started_ms: 0, ends_at_ms: null, feed_connected: false, feed_detail: '',
    coins: [], strategy: { take_profit_guidance: [null, null] }, risk: { max_drawdown_pct: 1, daily_loss_limit_pct: 1 },
  },
  account: { cash: null, equity: null, positions: [] },
  orders: [], decisions: [], fills: [],
  risk: { drawdown_pct: 0, day_pct: 0, orders_last_hour: 0, max_orders_per_hour: 0 },
  ai: { maker: 'none', model: '', reviews: 0, reviewing: false, cost_today: 0, cost_session: 0, budget_per_day: 0 },
  report: {
    start_equity: null, result: null, result_pct: null, fees_paid: 0, fees_due: 0, ai_cost: 0, realized_pnl: 0,
    unrealized: 0, account_start: null, account_pct: 0, verdict: {}, baselines: {}, curve: null, trades: {},
    ai: null, coins: [], exits: {}, risk_events: [], risk_rejections: 0, quote_asset: 'USDT',
  },
  equity_line: [],
  controls: null,
};

// What to say when a command went through.
const DONE = {
  '/api/buy': (d) => `Order ${d.order.id} is ${d.order.status}`,
  '/api/sell': (d) => `Order ${d.order.id} is ${d.order.status}`,
  '/api/levels': (d) => `Levels moved: stop-loss ${price(d.position.stop_loss)}, take-profit ${price(d.position.take_profit)}`,
  '/api/cancel': (d) => `Cancelled order ${d.order.id}`,
  '/api/cancel-all': (d) => `Cancelled ${d.cancelled} order${d.cancelled === 1 ? '' : 's'}`,
  '/api/review': (d) => (d.requested ? 'The AI looks at the market at its next turn' : 'There is no AI in this run'),
  '/api/resume': () => 'Kill switch cleared. Buying can go on.',
  '/api/stop': () => 'The run is ending. The final report is on its way.',
  '/api/controls': () => 'Settings applied. They count from now on.',
  '/api/controls/reset': () => 'Settings are back to the plan.',
  '/api/ai': () => 'Switched. The next review uses it.',
};

async function post(path, body) {
  const response = await fetch(path, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const why = Array.isArray(data.detail) ? data.detail[0].msg : data.error || data.detail;
    throw new Error(why || `the server answered ${response.status}`);
  }
  return data;
}

const App = {
  components: { Brain, ControlsPanel, TradeDialog, Fills, Hero, Market, Orders, Positions, ReportPanel, RiskPanel },
  setup() {
    const state = ref(BLANK), final = ref(null), task = ref(null);
    const link = ref('connecting'), arming = ref(false), toasts = reactive([]), panel = ref(false);
    let source, toastId = 0, disarm;

    function toast(text, kind = '') {
      const id = ++toastId;
      toasts.push({ id, text, kind });
      setTimeout(() => dismiss(id), kind === 'bad' ? 8000 : 4500);
    }
    function dismiss(id) {
      const i = toasts.findIndex((t) => t.id === id);
      if (i >= 0) toasts.splice(i, 1);
    }

    // Every message carries the whole state; what changed since the last one becomes a note.
    function onState(next) {
      setNames(next.status.coins);
      const before = state.value;
      if (before !== BLANK) {
        next.fills.slice(before.fills.length).forEach((f) => toast(
          `${f.side === 'buy' ? 'Bought' : 'Sold'} ${coinName(f.symbol, next.report.quote_asset)}: ${qty(f.quantity)} ${coin(f.symbol, next.report.quote_asset)} at ${price(f.price)}`,
          f.side === 'buy' ? 'good' : ''));
        const fresh = next.decisions.filter((d) => !before.decisions.some((old) => old.time_ms === d.time_ms));
        [...fresh].reverse().forEach((d) => toast(`AI: ${d.outcome.split('\n')[0]}`, d.error ? 'bad' : 'ai'));
        next.report.risk_events.slice(before.report.risk_events.length).forEach((e) => toast(e, 'bad'));
        if (next.risk.kill_switch && !before.risk.kill_switch) toast(`Kill switch: ${next.risk.kill_reason}`, 'bad');
        if (!next.status.running && before.status.running) toast(`The run is ending: ${next.status.stop_reason}`);
      }
      state.value = next;
    }

    function onFinal(report) {
      final.value = report;
      link.value = 'ended';
      source.close();
      toast('The run has ended. This page shows its final report.');
    }

    function connect() {
      source = new EventSource('/api/stream');
      source.addEventListener('state', (event) => { link.value = 'live'; onState(JSON.parse(event.data)); });
      source.addEventListener('final', (event) => onFinal(JSON.parse(event.data)));
      source.onerror = () => { if (link.value !== 'ended') link.value = 'reconnecting'; };
    }

    async function run(path, body) {
      try {
        const data = await post(path, body);
        toast(DONE[path](data));
        return data;
      } catch (error) {
        toast(error.message, 'bad');
        return null;
      }
    }
    function submit(path, body) {
      run(path, body).then((data) => { if (data) task.value = null; });
    }
    function applyControls(path, body) {
      run(path, body).then((data) => { if (data) panel.value = false; });
    }
    function chooseAI(key) {             // takes effect at once; the panel stays open
      run('/api/ai', { choice: key });
    }
    function cancel(id) {
      run(id === 'all' ? '/api/cancel-all' : '/api/cancel', id === 'all' ? undefined : { order_id: id });
    }
    function stop() {
      if (!arming.value) {                 // one click asks, the next one ends the run
        arming.value = true;
        disarm = setTimeout(() => { arming.value = false; }, 4000);
        return;
      }
      clearTimeout(disarm);
      arming.value = false;
      run('/api/stop');
    }

    onMounted(connect);
    onBeforeUnmount(() => source && source.close());

    const s = computed(() => state.value);
    return {
      state, task, toasts, arming, link, panel, dismiss, submit, applyControls, chooseAI, cancel, stop,
      open: (mode, symbol) => { task.value = { mode, symbol }; },
      status: computed(() => s.value.status),
      report: computed(() => final.value || s.value.report),
      quote: computed(() => s.value.report.quote_asset),
      line: computed(() => s.value.equity_line.map(([, equity]) => equity)),
      left: computed(() => (s.value.status.ends_at_ms ? s.value.status.ends_at_ms - s.value.status.now_ms : null)),
      positionOf: (symbol) => s.value.account.positions.find((p) => p.symbol === symbol),
      tickerOf: (symbol) => s.value.status.coins.find((c) => c.symbol === symbol) || {},
      linkWord: computed(() => ({ connecting: 'Connecting', live: 'Live', reconnecting: 'Reconnecting', ended: 'Run over' })[link.value]),
      clock, span,
    };
  },
  template: `
    <div class="shell">
      <div class="sky" aria-hidden="true"><i></i><i></i><i></i></div>

      <header class="bar">
        <a class="logo" href="/">
          <svg class="logo__tape" viewBox="0 0 64 44" aria-hidden="true">
            <rect x="3" y="3" width="58" height="38" rx="9" fill="#ff4d9d" stroke="#1d1740" stroke-width="3.5"/>
            <rect x="16" y="10" width="32" height="10" rx="3" fill="#fff9f0" stroke="#1d1740" stroke-width="2.5"/>
            <circle cx="22" cy="30" r="6.5" fill="#fff9f0" stroke="#1d1740" stroke-width="3"/>
            <circle cx="42" cy="30" r="6.5" fill="#fff9f0" stroke="#1d1740" stroke-width="3"/>
            <path d="M22 30 Q 32 39 42 30" fill="none" stroke="#1d1740" stroke-width="2.5"/>
          </svg>
          <span>Neon<em>tape</em></span>
        </a>
        <nav class="pills">
          <span class="pill" :class="link"><i></i>{{ linkWord }}</span>
          <span class="pill" :class="status.feed_connected ? 'ok' : 'off'" :title="status.feed_detail">
            {{ status.feed_connected ? 'Prices live' : 'Prices paused' }}</span>
          <span v-if="status.strategy.style" class="pill">{{ status.strategy.style }} style</span>
          <span v-if="left !== null" class="pill">{{ status.running ? span(left) + ' left' : 'Time is up' }}</span>
          <span v-if="status.started_ms" class="pill">up since {{ clock(status.started_ms) }}</span>
        </nav>
        <div class="bar__actions">
          <button class="btn btn--violet" :disabled="!state.controls || !status.running" @click="panel = true">Controls</button>
          <button class="btn" :disabled="state.ai.maker === 'none' || state.ai.reviewing || !status.running" @click="submit('/api/review')">Ask for a review</button>
          <button v-if="state.risk.kill_switch && status.running" class="btn btn--yellow" @click="submit('/api/resume')">Resume buying</button>
          <button v-if="status.running" class="btn btn--stop" @click="stop">{{ arming ? 'Really stop?' : 'Stop the run' }}</button>
        </div>
      </header>

      <main class="grid">
        <Hero :account="state.account" :report="report" :line="line" :quote="quote"/>
        <Positions :positions="state.account.positions" :quote="quote" @sell="open('sell', $event)" @levels="open('levels', $event)"/>
        <Market :coins="status.coins" :quote="quote" @buy="open('buy', $event)"/>
        <Brain :ai="state.ai" :decisions="state.decisions"/>
        <Orders :orders="state.orders" :quote="quote" @cancel="cancel"/>
        <RiskPanel :risk="state.risk" :limits="status.risk"/>
        <Fills :fills="state.fills" :report="report" :quote="quote"/>
        <ReportPanel :report="report" :quote="quote"/>
      </main>

      <footer class="foot foot--page">Paper trading only: no real money. This page and the terminal commands do the same things.</footer>

      <Transition name="pop">
        <TradeDialog v-if="task" :key="task.mode + task.symbol" :task="task" :position="positionOf(task.symbol)"
                     :ticker="tickerOf(task.symbol)" :limits="status.risk" :strategy="status.strategy"
                     :account="state.account" :quote="quote" @close="task = null" @submit="submit"/>
      </Transition>

      <Transition name="pop">
        <ControlsPanel v-if="panel && state.controls" :controls="state.controls" :coins="status.coins" :quote="quote"
                       @close="panel = false" @submit="applyControls" @choose="chooseAI"/>
      </Transition>

      <div class="toasts" aria-live="polite">
        <TransitionGroup name="toast">
          <button v-for="t in toasts" :key="t.id" class="toast" :class="t.kind" @click="dismiss(t.id)">{{ t.text }}</button>
        </TransitionGroup>
      </div>
    </div>`,
};

createApp(App).mount('#app');
