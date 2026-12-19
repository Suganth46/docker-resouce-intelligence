import { Timeline } from '../components/Timeline';
import { LogEvidence } from '../components/LogEvidence';
import { useState, useEffect } from 'react';
import {
  LineChart, Line, ReferenceLine, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, Legend,
} from 'recharts';
import { api, type Replay, type HistoryPoint, type ContainerMetrics, type Recommendation, type ForecastData } from '../api/client';
import { Spinner, MetricBar } from '../components/MetricsCard';
import { usePolling } from '../hooks/usePolling';
import { fmtBytes, fmtCoverage, trendBadgeClass } from '../utils/format';
import {
  IconAnomaly, IconCritical, IconTrendUp, IconCheck, IconIdle, IconClose,
} from '../components/icons';


function TrendChart({ history, metric, limit }: { limit?: number; history: HistoryPoint[]; metric: 'cpu' | 'memory' }) {
  const data = history.map(row => ({
    t: new Date(row.timestamp).toLocaleTimeString(),
    v: metric === 'cpu' ? row.cpu_percent : row.memory_usage / 1048576,
  }));
  const color = metric === 'cpu' ? 'var(--info)' : 'var(--ok)';

  return (
    <ResponsiveContainer width="100%" height={180}>
      <LineChart data={data} margin={{ top: 4, right: 8, bottom: 0, left: -20 }}>
        <CartesianGrid strokeDasharray="3 3" stroke="var(--line)" />
        <XAxis dataKey="t" tick={{ fill: 'var(--text-muted)', fontSize: 11 }} />
        <YAxis domain={[0, 'auto']} tick={{ fill: 'var(--text-muted)', fontSize: 11 }} unit={metric === 'cpu' ? '%' : ' MiB'} />
        {limit !== undefined && <ReferenceLine y={limit} ifOverflow="extendDomain" stroke="var(--warn)" strokeDasharray="5 3" />}
        <Tooltip
          contentStyle={{ background: 'var(--bg-surface)', border: '1px solid var(--border-accent)', borderRadius: 8 }}
          labelStyle={{ color: 'var(--text-primary)', fontWeight: 600 }}
        />
        <Legend wrapperStyle={{ fontSize: 11 }} />
        <Line
          type="monotone"
          dataKey="v"
          name={metric === 'cpu' ? 'CPU %' : 'Memory MiB'}
          stroke={color}
          strokeWidth={2}
          dot={{ fill: color, r: 4 }}
        />
      </LineChart>
    </ResponsiveContainer>
  );
}

interface ContainerDetailProps {
  container: ContainerMetrics;
  onClose: () => void;
}

export default function ContainerDetail({ container, onClose }: ContainerDetailProps) {
  const { data: history, error: historyError } = usePolling(
    () => api.history(container.container_id), 30_000, [container.container_id],
  );
  const [replay, setReplay] = useState<Replay>();
  const [replayError, setReplayError] = useState('');
  const [forecast, setForecast] = useState<ForecastData | null>(null);
  const [forecastLoading, setForecastLoading] = useState(false);
  const [forecastError, setForecastError] = useState<string | null>(null);

  // Recommendation: fetched from the list and filtered client-side by container_id
  const { data: recData, error: recError } = usePolling(() => api.recommendations(), 60_000);
  const insufficient = recData?.insufficient?.find(row => row.container_id === container.container_id);
  const rec: Recommendation | undefined = recData?.recommendations.find(
    r => r.container_id === container.container_id,
  );

  useEffect(() => {
    let cancelled = false;
    setForecastLoading(true);
    setForecastError(null);
    api.forecast(container.container_id, 24, 'memory_percent')
      .then(f => { if (!cancelled) { setForecast(f); } })
      .catch(e => { if (!cancelled) { setForecastError(e instanceof Error ? e.message : 'Forecast unavailable'); } })
      .finally(() => { if (!cancelled) setForecastLoading(false); });
    return () => { cancelled = true; };
  }, [container.container_id]);

  const confidenceBadge = (tier: string) => {
    const map: Record<string, string> = { high: 'badge-success', medium: 'badge-info', low: 'badge-warning' };
    return map[tier] ?? 'badge-neutral';
  };

  return (
    <div
      style={{
        position: 'fixed', inset: 0, zIndex: 100,
        background: 'var(--scrim)',
        display: 'flex', alignItems: 'center', justifyContent: 'center',
        padding: 24,
      }}
      onClick={onClose}
    >
      {/* Panel — stop propagation so clicking inside doesn't close */}
      <div
        className="card"
        style={{
          width: '100%', maxWidth: 860, maxHeight: '90vh',
          overflowY: 'auto', padding: 28,
        }}
        onClick={e => e.stopPropagation()}
      >
        {/* Header */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: 20 }}>
          <div>
            <div style={{ fontSize: 20, fontWeight: 700, color: 'var(--text-primary)', marginBottom: 4, display: 'flex', alignItems: 'center', gap: 8 }}>
              {container.is_anomaly && (
                <span title={container.anomaly_detail ?? ''} style={{ color: 'var(--warn)' }}>
                  <IconAnomaly size={18} />
                </span>
              )}
              {container.container_name}
            </div>
            <div style={{ fontFamily: 'monospace', fontSize: 12, color: 'var(--text-muted)' }}>
              {container.container_id}
            </div>
          </div>
          <button
            id="container-detail-close"
            onClick={onClose}
            style={{
              background: 'var(--bg-glass)', border: '1px solid var(--border-glass)',
              borderRadius: 8, color: 'var(--text-muted)',
              padding: '6px 14px', cursor: 'pointer', fontSize: 13,
              display: 'flex', alignItems: 'center', gap: 6,
            }}
          >
            <IconClose size={13} /> Close
          </button>
        </div>

        {/* Anomaly banner */}
        {container.is_anomaly && container.anomaly_type && (
          <div className="badge badge-critical" style={{ marginBottom: 16, display: 'inline-flex' }}>
            <IconCritical size={11} /> Anomaly: {container.anomaly_type.replace(/_/g, ' ')} · {container.anomaly_detail}
          </div>
        )}

        {/* Current stats row */}
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 12, marginBottom: 24 }}>
          <div className="card" style={{ padding: 16 }}>
            <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 8, fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.06em' }}>CPU Usage</div>
            <MetricBar label="Now" value={container.cpu_percent} />
            <MetricBar label="5m avg" value={container.cpu_percent_5m} />
            <MetricBar label="15m avg" value={container.cpu_percent_15m} />
            <MetricBar label="60m avg" value={container.cpu_percent_60m} />
          </div>
          <div className="card" style={{ padding: 16 }}>
            <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 8, fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.06em' }}>Memory Usage</div>
            <MetricBar label="Now" value={container.memory_percent} />
            <MetricBar label="5m avg" value={container.memory_percent_5m} />
            <MetricBar label="15m avg" value={container.memory_percent_15m} />
            <MetricBar label="60m avg" value={container.memory_percent_60m} />
            <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 8 }}>
              Growth: {container.memory_growth_rate_5m.toFixed(2)}%/min (5m)
            </div>
          </div>
          <div className="card" style={{ padding: 16 }}>
            <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 8, fontWeight: 600, textTransform: 'uppercase', letterSpacing: '0.06em' }}>System &amp; I/O</div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10, marginTop: 4 }}>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 2 }}>Network RX / TX</div>
                <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--info)' }}>
                  {fmtBytes(container.net_io_in)} / {fmtBytes(container.net_io_out)}
                </div>
              </div>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 2 }}>Disk Read / Write</div>
                <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--info)' }}>
                  {fmtBytes(container.block_io_read)} / {fmtBytes(container.block_io_write)}
                </div>
              </div>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 2 }}>Processes (PIDs)</div>
                <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--text-primary)' }}>
                  {container.pids ?? 'N/A'}
                </div>
              </div>
            </div>
          </div>
        </div>

        <form onSubmit={async e => {
          e.preventDefault();
          const form = new FormData(e.currentTarget);
          setReplayError('');
          try { setReplay(await api.replay(container.container_id, Number(form.get('cpu')),
            Number(form.get('memory')) * 1048576, 60)); }
          catch { setReplay(undefined); setReplayError('Replay unavailable for the last hour.'); }
        }}>
          <label>CPU % <input type="number" required min={1} name="cpu" defaultValue={100} /></label>
          <label>Memory MiB <input type="number" required min={6} name="memory" defaultValue={512} /></label>
          <button className="btn btn-secondary">Replay last hour</button>
        </form>
        {replayError && <p role="alert">{replayError}</p>}
        {replay && <p>{new Date(replay.start).toLocaleString()} – {new Date(replay.end).toLocaleString()}
          {' · '}{replay.gaps} gaps ({replay.gap_seconds.toFixed(0)} s)
          <br />CPU · {replay.cpu_percent.breaches} samples above limit · {replay.cpu_percent.seconds.toFixed(0)} s · peak {replay.cpu_percent.peak.toFixed(1)}%
          <br />Memory · {replay.memory_usage.breaches} samples above limit · {replay.memory_usage.seconds.toFixed(0)} s · peak {fmtBytes(replay.memory_usage.peak)}
        </p>}
        {historyError && <div role="alert">{historyError}</div>}
        <div className="section-header" style={{ marginBottom: 12 }}>
          <div className="section-title">Last hour of usage</div>
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 16, marginBottom: 28 }}>
          <div className="card" style={{ padding: 16 }}>
            <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 8 }}>CPU %</div>
            <TrendChart history={history ?? []} metric="cpu" limit={replay?.cpu_percent.limit} />
          </div>
          <div className="card" style={{ padding: 16 }}>
            <div style={{ fontSize: 12, color: 'var(--text-muted)', marginBottom: 8 }}>Memory MiB</div>
            <TrendChart history={history ?? []} metric="memory" limit={replay && replay.memory_usage.limit / 1048576} />
          </div>
        </div>

        {/* Recommendation */}
        <div className="section-header" style={{ marginBottom: 12 }}>
          <div className="section-title">Resource Recommendation</div>
        </div>
        {rec ? (
          <div className="card" style={{ padding: 18, marginBottom: 24 }}>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(180px,1fr))', gap: 16 }}>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>CPU Limit (rec)</div>
                <div style={{ fontSize: 20, fontWeight: 700, color: 'var(--info)', fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums' }}>
                  {rec.recommended_cpu_pct.toFixed(1)}%
                </div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>p95 {rec.p95_cpu.toFixed(1)}%</div>
              </div>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Memory Limit (rec)</div>
                <div style={{ fontSize: 20, fontWeight: 700, color: 'var(--ok)', fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums' }}>
                  {fmtBytes(rec.recommended_memory_bytes)}
                </div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                  p95 {fmtBytes(rec.p95_memory_bytes)} ({rec.p95_memory_pct.toFixed(1)}%)
                </div>
              </div>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Confidence</div>
                <span className={`badge ${confidenceBadge(rec.confidence_tier)}`}>
                  {rec.confidence_tier}
                </span>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 4 }}>
                  {rec.sample_count.toLocaleString()} samples · {rec.lookback_days}d lookback
                </div>
              </div>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Memory Trend</div>
                {(() => {
                  const ev = rec.trend_evidence;
                  if (ev === undefined || ev === null) {
                    return (
                      <div>
                        <span className="badge badge-neutral">Trend evidence unavailable</span>
                        {rec.memory_leak_slope_pct_per_hour !== 0 && (
                          <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 4 }}>
                            {rec.memory_leak_slope_pct_per_hour >= 0 ? '+' : ''}
                            {rec.memory_leak_slope_pct_per_hour.toFixed(2)}%/hr (cached)
                          </div>
                        )}
                        <div style={{ fontSize: 10, color: 'var(--text-muted)', marginTop: 2 }}>
                          Awaiting recompute
                        </div>
                      </div>
                    );
                  }
                  const label = ev.trend_label;
                  const badgeClass = trendBadgeClass(label);
                  const slopeHr = ev.slope_pct_per_hour ?? rec.memory_leak_slope_pct_per_hour;
                  const showSlope = label !== 'Insufficient data' && label !== 'Trend evidence unavailable';
                  return (
                    <div>
                      <span className={`badge ${badgeClass}`}>
                        {(label === 'Suspected memory leak' || label === 'Memory rising · early observation') &&
                          <IconTrendUp size={11} />}
                        {label === 'Memory stable' && <IconCheck size={11} />}
                        {' '}{label}
                      </span>
                      {showSlope && (
                        <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 4 }}>
                          {slopeHr >= 0 ? '+' : ''}{slopeHr.toFixed(2)}%/hr
                        </div>
                      )}
                      {ev.evidence_note && (
                        <div style={{ fontSize: 10, color: 'var(--text-muted)', marginTop: 2 }}>
                          {ev.evidence_note}
                        </div>
                      )}
                    </div>
                  );
                })()}
                {rec.is_idle && (
                  <div style={{ marginTop: 6 }}>
                    <span className="badge badge-neutral"><IconIdle size={11} /> Idle — {rec.idle_recommendation}</span>
                  </div>
                )}
              </div>
            </div>
            {/* Coverage / freshness line */}
            <div style={{ marginTop: 12, fontSize: 12, color: 'var(--text-muted)' }}>
              <span>{fmtCoverage(rec)}</span>
              {rec.computed_at ? (
                <span>
                  {' · '}Recommendation cached at {new Date(rec.computed_at).toLocaleTimeString()}
                  {' · '}Latest live metric at {new Date(container.timestamp).toLocaleTimeString()}
                </span>
              ) : (
                <span>
                  {' · '}Computed live · Latest live metric at {new Date(container.timestamp).toLocaleTimeString()}
                </span>
              )}
            </div>
          </div>
        ) : (
          <div style={{ fontSize: 13, color: 'var(--text-muted)', marginBottom: 24, padding: '12px 0' }}>
            {recError ?? (insufficient ? `Need ${Math.max(0, insufficient.min_samples_required - insufficient.samples_available)} more samples (have ${insufficient.samples_available}).`
              : !recData ? 'Loading recommendation…' : recData.pending?.includes(container.container_id)
              ? 'Recommendation is being computed (first run takes up to a minute).' : 'No recommendation reported.')}
          </div>
        )}

        <Timeline key={container.container_id + "-timeline"} id={container.container_id} />
        <LogEvidence key={container.container_id} containerId={container.container_id} />

        {/* Forecast */}
        <div className="section-header" style={{ marginBottom: 12 }}>
          <div className="section-title">24h Memory Forecast</div>
        </div>
        {forecastLoading && <Spinner />}
        {forecastError && (
          <div style={{ fontSize: 13, color: 'var(--text-muted)', padding: '4px 0' }}>
            {forecastError}
          </div>
        )}
        {forecast && !forecastLoading && (
          <div className="card" style={{ padding: 18 }}>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(160px,1fr))', gap: 16 }}>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Current</div>
                <div style={{ fontSize: 22, fontWeight: 700, color: 'var(--text-primary)', fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums' }}>
                  {forecast.current_value.toFixed(1)}%
                </div>
              </div>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>In 24h (predicted)</div>
                <div style={{ fontSize: 22, fontWeight: 700, color: 'var(--accent-purple)', fontFamily: 'var(--font-mono)', fontVariantNumeric: 'tabular-nums' }}>
                  {forecast.predicted_value.toFixed(1)}%
                </div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)' }}>
                  CI [{forecast.confidence_low.toFixed(1)}, {forecast.confidence_high.toFixed(1)}]
                </div>
              </div>
              <div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginBottom: 4 }}>Method</div>
                <div style={{ fontSize: 13, color: 'var(--text-secondary)' }}>
                  {forecast.method_used.replace('_', ' ')}
                </div>
                <div style={{ fontSize: 11, color: 'var(--text-muted)', marginTop: 4 }}>
                  {forecast.sample_count} samples
                </div>
              </div>
            </div>
          </div>
        )}
        {!forecast && !forecastLoading && !forecastError && (
          <div style={{ fontSize: 13, color: 'var(--text-muted)', padding: '4px 0' }}>
            Fetching forecast…
          </div>
        )}
      </div>
    </div>
  );
}
