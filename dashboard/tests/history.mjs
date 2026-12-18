import assert from 'node:assert/strict';
import { buildChartData } from '../src/utils/history.ts';

const rows = [0, 1].map(i => ({
  timestamp: new Date(60000 * i).toISOString(), cpu_percent: 120 + i, memory_percent: 20,
}));
const points = buildChartData(rows, 'cpu_percent', {
  metric: 'cpu_percent', horizon_hours: 6, predicted_value: 165,
});
assert.deepEqual(points.map(p => p.actual), [120, 121, undefined]);
assert.deepEqual(points.map(p => p.predicted), [undefined, 121, 165]);
