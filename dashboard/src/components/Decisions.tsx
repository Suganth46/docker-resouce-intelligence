import { useState } from 'react';
import { api } from '../api/client';
import { usePolling } from '../hooks/usePolling';
import { ErrorBanner } from './MetricsCard';

export function Decisions({ interval }: { interval: number }) {
  const { data, error, refresh } = usePolling(api.decisions, interval);
  const [failure, setFailure] = useState('');
  const [busy, setBusy] = useState(false);
  async function choose(id: string, choice: string) {
    setBusy(true);
    setFailure('');
    try { await api.decide(id, choice); }
    catch (e) { setFailure(e instanceof Error ? e.message : 'Decision failed'); }
    finally { refresh(); setBusy(false); }
  }
  const seen = new Set<string>();
  return <section className="card" style={{ marginBottom: 20, padding: 16 }}>
    <h3>Policy decisions</h3>
    {(failure || error) && <ErrorBanner message={failure || error || ''} />}
    {data?.length === 0 && <p>No decisions recorded yet.</p>}
    {data?.map((row, index) => {
      const latest = !seen.has(row.action_id);
      seen.add(row.action_id);
      return <div key={index} style={{ padding: 10, borderBottom: '1px solid var(--line)' }}>
        <span className="badge badge-info">{row.state === 'dry_run' ? 'Dry run' : row.state}</span>
        {' '}{row.container_name} · {row.action} · {new Date(row.timestamp).toLocaleString()} · {row.actor}
        <div>{row.reason} {row.parameters && <code>{JSON.stringify(row.parameters)}</code>}</div>
        {latest && row.state === "executed" && row.previous &&
          <button data-operator className="btn btn-secondary" disabled={busy}
            onClick={() => choose(row.action_id, "rollback")}>Roll back</button>}
        {latest && row.state === 'pending' && ['approve', 'reject'].map(choice =>
          <button data-operator className="btn btn-secondary" key={choice} disabled={busy}
            onClick={() => choose(row.action_id, choice)}>{choice}</button>)}
      </div>;
    })}
  </section>;
}
