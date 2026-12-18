const key = 'dri.pollIntervalMs';

export function loadInterval() {
  try {
    const value = Number(localStorage.getItem(key));
    if ([5000, 10000, 15000, 30000, 60000].includes(value)) return value;
  } catch { /* Storage may be disabled. */ }
  return 10000;
}

export function saveInterval(ms: number) {
  try { localStorage.setItem(key, String(ms)); } catch { /* Keep session preference. */ }
}

export function connectionStatus(error: string | null, status?: string) {
  if (error !== null) return 'Offline';
  if (!status) return 'Connecting';
  return status === 'healthy' ? 'Live' : 'Degraded';
}
