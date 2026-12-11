// A one-line SVG chart: a coin's prices, or equity over time.
// Values are oldest first; null leaves a gap.
import { getCurrentInstance } from 'vue';

export const Spark = {
  name: 'Spark',
  props: {
    values: { type: Array, default: () => [] },
    down: { type: Boolean, default: false },     // colour the line as a loss
  },
  setup() {
    return { id: `spark-line-${getCurrentInstance().uid}` };     // one gradient per chart
  },
  computed: {
    points() {
      const known = this.values.filter((x) => x != null);
      if (known.length < 2) return '';
      const lo = Math.min(...known), range = Math.max(...known) - lo || 1, n = this.values.length;
      return this.values
        .map((x, i) => (x == null ? '' : `${((i * 100) / (n - 1)).toFixed(2)},${(29 - ((x - lo) / range) * 26).toFixed(2)}`))
        .join(' ');
    },
    area() {
      return this.points ? `${this.points} 100,32 0,32` : '';
    },
    stroke() {
      return this.down ? 'var(--coral)' : `url(#${this.id})`;
    },
  },
  template: `
    <svg class="spark" viewBox="0 0 100 32" preserveAspectRatio="none" aria-hidden="true">
      <defs>
        <linearGradient :id="id" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stop-color="#ff4d9d"/><stop offset="1" stop-color="#2ee6e0"/>
        </linearGradient>
      </defs>
      <polygon v-if="area" :points="area" :style="{ fill: stroke }" opacity=".16"/>
      <polyline v-if="points" :points="points" fill="none" :style="{ stroke }" stroke-width="2.6"
                stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>
      <path v-else d="M2 16 Q 26 7 50 16 T 98 16" fill="none" :style="{ stroke }" opacity=".55" stroke-dasharray="5 7"
            stroke-width="2" vector-effect="non-scaling-stroke"/>
    </svg>`,
};
