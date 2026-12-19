import { useEffect, useState, type ReactNode } from 'react';

type Identity = { enabled: boolean; user?: string; role?: string };
const base = import.meta.env.VITE_API_BASE ?? 'http://localhost:8000';

export function Session({ children }: { children: ReactNode }) {
  const [identity, setIdentity] = useState<Identity>();
  const [error, setError] = useState('');

  async function refresh() {
    try {
      const response = await fetch(base + '/api/v1/session', { credentials: 'include' });
      if (!response.ok) throw new Error();
      setIdentity(await response.json());
      setError('');
    } catch { setError('Unable to check your session.'); }
  }

  useEffect(() => {
    void refresh();
    const timer = setInterval(refresh, 30_000);
    return () => clearInterval(timer);
  }, []);

  if (!identity) return <p role="status">{error || 'Connecting…'}</p>;
  if (!identity.enabled) return children;
  if (!identity.user) return (
    <form className="card" style={{ width: 'min(380px, 90vw)', margin: '15vh auto', padding: 32,
      display: 'grid', gap: 16 }} onSubmit={async e => {
      e.preventDefault();
      const body = JSON.stringify(Object.fromEntries(new FormData(e.currentTarget)));
      try {
        const response = await fetch(base + '/api/v1/login', {
          method: 'POST', credentials: 'include', headers: { 'Content-Type': 'application/json' }, body,
        });
        if (!response.ok) {
          setError(response.status === 429 ? 'Too many attempts. Try again in a minute.' : 'Login failed.');
          return;
        }
        await refresh();
      } catch { setError('Login service unavailable.'); }
    }}>
      <h2>Sign in to DRI</h2>
      <label>Username <input required name="user" autoComplete="username" /></label>
      <label>Password <input required name="password" type="password" autoComplete="current-password" /></label>
      {error && <span role="alert">{error}</span>}
      <button className="btn btn-primary">Sign in</button>
    </form>
  );
  return <div data-role={identity.role}>
    <button className="btn btn-secondary" style={{ position: 'fixed', right: 16, bottom: 16, zIndex: 10 }}
      onClick={async () => {
        await fetch(base + '/api/v1/logout', { method: 'POST', credentials: 'include' });
        await refresh();
      }}>Sign out · {identity.user} ({identity.role})</button>
    {children}
  </div>;
}
