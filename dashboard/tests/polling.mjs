import assert from 'node:assert/strict';
import { connectionStatus, loadInterval, saveInterval } from '../src/utils/polling.ts';

assert.equal(connectionStatus('failed', 'healthy'), 'Offline');
assert.equal(connectionStatus(null, 'degraded'), 'Degraded');
assert.equal(connectionStatus(null, 'healthy'), 'Live');
let stored = '0';
Object.defineProperty(globalThis, 'localStorage', {value: {
  getItem: () => stored, setItem: (_, value) => { stored = value; }
}});
assert.equal(loadInterval(), 10000);
saveInterval(30000);
assert.equal(loadInterval(), 30000);
