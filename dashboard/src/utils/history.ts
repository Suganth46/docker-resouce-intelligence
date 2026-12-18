import type { HistoryPoint, ForecastData } from '../api/client';

type Point = { name: string; actual?: number; predicted?: number; high?: number; low?: number };

export function buildChartData(rows: HistoryPoint[], metric: string, forecast: ForecastData | null) {
  const points: Point[] = rows.map(row => ({
    name: new Date(row.timestamp).toLocaleTimeString(),
    actual: metric === 'cpu_percent' ? row.cpu_percent : row.memory_percent,
  }));
  if (forecast && forecast.metric === metric) {
    const last = points.at(-1);
    if (last) last.predicted = last.actual;
    points.push({ name: `+${forecast.horizon_hours}h`, predicted: forecast.predicted_value,
      low: forecast.confidence_low, high: forecast.confidence_high });
  }
  return points;
}
