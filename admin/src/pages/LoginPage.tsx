import { useState, type FormEvent } from "react";
import {
  ArrowLeft,
  Check,
  Copy,
  Eye,
  EyeOff,
  KeyRound,
  Lock,
  ShieldCheck,
} from "lucide-react";
import {
  adminApi,
  AdminApiError,
  type AdminLoginResult,
  type AdminProfile,
} from "../api/client";
import { QrCodeSvg } from "../components/QrCodeSvg";

interface LoginPageProps {
  onAuthenticated: (profile: AdminProfile) => void;
}

export function LoginPage({ onAuthenticated }: LoginPageProps) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [code, setCode] = useState("");
  const [challenge, setChallenge] = useState<AdminLoginResult | null>(null);
  const [copied, setCopied] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handlePasswordSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const res = await adminApi.login(email.trim(), password);
      setChallenge(res);
      setCode("");
    } catch (err) {
      setError(err instanceof AdminApiError ? err.message : "Sign-in failed.");
    } finally {
      setBusy(false);
    }
  };

  const handleMfaSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!challenge) return;
    setError(null);
    setBusy(true);
    try {
      const profile =
        challenge.status === "mfa_setup_required"
          ? await adminApi.enrollVerifyMfa(challenge.challenge_token, code.trim())
          : await adminApi.verifyMfa(challenge.challenge_token, code.trim());
      onAuthenticated(profile);
    } catch (err) {
      setError(
        err instanceof AdminApiError ? err.message : "Invalid 6-digit code.",
      );
    } finally {
      setBusy(false);
    }
  };

  const copySecret = async () => {
    if (!challenge?.manual_secret) return;
    try {
      await navigator.clipboard.writeText(challenge.manual_secret);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      // ignore clipboard restrictions
    }
  };

  return (
    <div className="auth-shell">
      <div className="auth-card">
        <div className="auth-header">
          <div className="auth-brand">
            <div className="brand-badge lg">L</div>
            <div>
              <h1>Platform Console</h1>
              <p className="muted">Restricted internal operations access</p>
            </div>
          </div>

          <div className="auth-steps" aria-label="Sign-in steps">
            <span className={`step-pill ${!challenge ? "is-active" : "is-done"}`}>
              1. Credentials
            </span>
            <span className="step-sep" aria-hidden="true" />
            <span className={`step-pill ${challenge ? "is-active" : ""}`}>
              2. Authenticator 2FA
            </span>
          </div>
        </div>

        {error && (
          <div className="alert error" role="alert">
            {error}
          </div>
        )}

        {!challenge ? (
          <form onSubmit={handlePasswordSubmit} className="auth-form">
            <label className="field">
              <span>Admin email</span>
              <input
                type="email"
                required
                autoComplete="username"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="founder@company.com"
                autoFocus
              />
            </label>

            <div className="field">
              <label htmlFor="admin-login-password">Password</label>
              <div className="input-with-action">
                <input
                  id="admin-login-password"
                  type={showPassword ? "text" : "password"}
                  required
                  autoComplete="current-password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Enter your 15+ character password"
                />
                <button
                  type="button"
                  className="input-eye-btn"
                  onClick={() => setShowPassword((prev) => !prev)}
                  aria-label={showPassword ? "Hide password" : "Show password"}
                  tabIndex={-1}
                >
                  {showPassword ? <EyeOff size={16} /> : <Eye size={16} />}
                </button>
              </div>
            </div>

            <button type="submit" className="btn primary full lg" disabled={busy}>
              <KeyRound size={16} />
              {busy ? "Verifying credentials…" : "Continue to 2FA"}
            </button>
          </form>
        ) : challenge.status === "mfa_setup_required" ? (
          <form onSubmit={handleMfaSubmit} className="auth-form">
            <div className="mfa-banner">
              <ShieldCheck size={19} className="mfa-icon" />
              <div>
                <strong>First-login 2FA setup required</strong>
                <p className="muted">
                  Scan this QR code with Google Authenticator, Authy, or 1Password,
                  then enter the 6-digit code below.
                </p>
              </div>
            </div>

            {challenge.otpauth_uri && (
              <div className="qr-wrap">
                <QrCodeSvg value={challenge.otpauth_uri} size={176} />
              </div>
            )}

            {challenge.manual_secret && (
              <div className="secret-row">
                <code className="mono">{challenge.manual_secret}</code>
                <button
                  type="button"
                  className="btn ghost sm"
                  onClick={copySecret}
                >
                  {copied ? <Check size={14} /> : <Copy size={14} />}
                  {copied ? "Copied" : "Copy key"}
                </button>
              </div>
            )}

            <label className="field">
              <span>6-digit verification code</span>
              <input
                type="text"
                className="otp-input"
                inputMode="numeric"
                autoComplete="one-time-code"
                required
                maxLength={8}
                value={code}
                onChange={(e) => setCode(e.target.value)}
                placeholder="000 000"
                autoFocus
              />
            </label>

            <div className="row-between">
              <button
                type="button"
                className="btn ghost"
                onClick={() => {
                  setChallenge(null);
                  setError(null);
                }}
              >
                <ArrowLeft size={15} />
                Back
              </button>
              <button type="submit" className="btn primary" disabled={busy}>
                {busy ? "Activating…" : "Verify & enter Console"}
              </button>
            </div>
          </form>
        ) : (
          <form onSubmit={handleMfaSubmit} className="auth-form">
            <div className="mfa-banner">
              <ShieldCheck size={19} className="mfa-icon" />
              <div>
                <strong>Two-factor verification</strong>
                <p className="muted">
                  Enter the current 6-digit code from your authenticator app for{" "}
                  <strong>{email}</strong>.
                </p>
              </div>
            </div>

            <label className="field">
              <span>Authenticator code</span>
              <input
                type="text"
                className="otp-input"
                inputMode="numeric"
                autoComplete="one-time-code"
                required
                maxLength={8}
                value={code}
                onChange={(e) => setCode(e.target.value)}
                placeholder="000 000"
                autoFocus
              />
            </label>

            <div className="row-between">
              <button
                type="button"
                className="btn ghost"
                onClick={() => {
                  setChallenge(null);
                  setError(null);
                }}
              >
                <ArrowLeft size={15} />
                Back
              </button>
              <button type="submit" className="btn primary" disabled={busy}>
                {busy ? "Signing in…" : "Sign in"}
              </button>
            </div>
          </form>
        )}

        <div className="auth-footer">
          <Lock size={13} />
          <span>Isolated admin session · Mandatory 2FA · Metadata only</span>
        </div>
      </div>
    </div>
  );
}
