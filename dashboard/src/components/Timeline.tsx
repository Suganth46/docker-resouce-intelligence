import { useState } from 'react';
import { api } from '../api/client';
import { usePolling } from '../hooks/usePolling';

export function Timeline({ id }: { id: string }) {
  const [minutes, setMinutes] = useState(60);
  const [source, setSource] = useState('');
  const { data, error } = usePolling(() => api.timeline(id, minutes, source), 30000, [id, minutes, source]);
  return <section className="card" style={{ padding: 16 }}>
    <h3>Incident timeline</h3>
    <label>Source <select value={source} onChange={e => setSource(e.target.value)}>
      <option value="">All</option>
      {['metrics', 'logs', 'events', 'alerts', 'actions'].map(s => <option key={s}>{s}</option>)}
    </select></label>
    <label> Last <select value={minutes} onChange={e => setMinutes(Number(e.target.value))}>
      {[15, 60, 360, 1440].map(m => <option key={m} value={m}>{m} minutes</option>)}
    </select></label>
    {error && <p role="alert">{error}</p>}
    <div style={{ maxHeight: 320, overflow: 'auto' }}>
      {data?.length === 500 && <p>Showing the latest 500 entries.</p>}
      {data?.length === 0 && <p>No entries for this period.</p>}
      {data?.map((row, index) => <p key={index} style={{ overflowWrap: 'anywhere' }}>
        <time>{new Date(row.timestamp).toLocaleString()}</time>
        {' '}<span className="badge badge-info">{row.source}</span> {row.detail}
      </p>)}
    </div>
  </section>;
}
