/**
 * Signup and login.
 *
 * Accounts exist so approvals have an accountable identity: the policy gate
 * names the role required to authorise each exception, and the audit trail
 * records who decided what.
 */

import { useState } from 'react';
import { api, setToken, type Session } from '../lib/api';

const ROLES = [
  ['procurement_manager', 'Procurement manager — approves emergency spend'],
  ['plant_manager', 'Plant manager — approves safety-stock consumption'],
  ['operations_manager', 'Operations manager — approves reschedules and escalations'],
  ['viewer', 'Viewer — read only, cannot authorise'],
];

export function Auth({ onAuthenticated }: { onAuthenticated: (s: Session) => void }) {
  const [mode, setMode] = useState<'login' | 'signup'>('signup');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [fullName, setFullName] = useState('');
  const [role, setRole] = useState('operations_manager');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const session =
        mode === 'signup'
          ? await api.signup({ email, password, full_name: fullName, role })
          : await api.login({ email, password });
      setToken(session.token);
      onAuthenticated(session);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'authentication failed');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth">
      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: 18 }}>TwinCouncil</h2>
        <p className="muted small" style={{ marginTop: -6 }}>
          Autonomous supply-chain disruption controller
        </p>

        <div className="row" style={{ marginBottom: 12 }}>
          <button
            className={mode === 'signup' ? 'primary' : ''}
            onClick={() => setMode('signup')}
            type="button"
          >
            Create account
          </button>
          <button
            className={mode === 'login' ? 'primary' : ''}
            onClick={() => setMode('login')}
            type="button"
          >
            Sign in
          </button>
        </div>

        <form onSubmit={submit}>
          <label>Email</label>
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            required
            autoComplete="email"
          />

          <label>Password</label>
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
            minLength={8}
            autoComplete={mode === 'signup' ? 'new-password' : 'current-password'}
          />

          {mode === 'signup' && (
            <>
              <label>Full name</label>
              <input value={fullName} onChange={(e) => setFullName(e.target.value)} />

              <label>Role — determines what you may authorise</label>
              <select value={role} onChange={(e) => setRole(e.target.value)}>
                {ROLES.map(([value, label]) => (
                  <option key={value} value={value}>
                    {label}
                  </option>
                ))}
              </select>
            </>
          )}

          <button
            className="primary"
            type="submit"
            disabled={busy}
            style={{ width: '100%', marginTop: 16 }}
          >
            {busy ? 'Working…' : mode === 'signup' ? 'Create account' : 'Sign in'}
          </button>
        </form>

        {error && <div className="error">{error}</div>}
      </div>
    </div>
  );
}
