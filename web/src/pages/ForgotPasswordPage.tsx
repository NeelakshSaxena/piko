import { useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { ApiError } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { Card, PageTitle } from '../components/ui'
import { messageFor } from './LoginPage'

const MIN_PASSWORD = 12

type Step = 'email' | 'code' | 'password' | 'done'

/** Explains a refusal. The server's own message is used where it is written for people (wrong code, not set up). */
function resetMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError && (error.status === 401 || error.status === 503)) {
    return error.message || fallback
  }
  return messageFor(error)
}

export function ForgotPasswordPage() {
  const { api } = useAuth()
  const [step, setStep] = useState<Step>('email')
  const [email, setEmail] = useState('')
  const [code, setCode] = useState('')
  const [token, setToken] = useState<string | null>(null)
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [minutes, setMinutes] = useState(15)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function sendCode(event?: FormEvent) {
    event?.preventDefault()
    setError(null)
    setBusy(true)
    try {
      const sent = await api.requestPasswordReset(email.trim())
      setMinutes(Math.max(1, Math.round(sent.code_expires_in / 60)))
      setCode('')
      setStep('code')
    } catch (e) {
      setError(resetMessage(e, 'Could not send a code. Please try again.'))
    } finally {
      setBusy(false)
    }
  }

  async function checkCode(event: FormEvent) {
    event.preventDefault()
    setError(null)
    setBusy(true)
    try {
      const verified = await api.verifyPasswordReset(email.trim(), code.trim())
      setToken(verified.reset_token)
      setStep('password')
    } catch (e) {
      setError(resetMessage(e, 'That code is wrong or has expired. Ask for a new code.'))
    } finally {
      setBusy(false)
    }
  }

  async function savePassword(event: FormEvent) {
    event.preventDefault()
    setError(null)
    if (password.length < MIN_PASSWORD) {
      setError(`Choose a password of at least ${MIN_PASSWORD} characters.`)
      return
    }
    if (password !== confirm) {
      setError('The two passwords are not the same.')
      return
    }
    if (!token) return
    setBusy(true)
    try {
      await api.completePasswordReset(token, password)
      setToken(null)
      setStep('done')
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        setToken(null)
        setStep('email')
      }
      setError(resetMessage(e, 'This reset has expired. Start again with a new code.'))
    } finally {
      setBusy(false)
    }
  }

  if (step === 'done') {
    return (
      <main id="main" className="narrow">
        <PageTitle>Your password is changed</PageTitle>
        <Card tone="mint">
          <p>Sign in with your new password. Every device that was signed in has been signed out.</p>
          <Link className="btn btn-primary" to="/login">
            Sign in
          </Link>
        </Card>
      </main>
    )
  }

  return (
    <main id="main" className="narrow">
      <PageTitle>Reset your password</PageTitle>
      {step === 'email' && (
        <>
          <p className="muted">Enter the email address you sign in with. We will email you a code.</p>
          <Card>
            <form onSubmit={sendCode} className="form" noValidate>
              <label>
                Email
                <input type="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
              </label>
              {error && (
                <p className="error" role="alert">
                  {error}
                </p>
              )}
              <button type="submit" className="btn btn-primary" disabled={busy || !email.trim()}>
                {busy ? 'Sending…' : 'Email me a code'}
              </button>
            </form>
          </Card>
        </>
      )}
      {step === 'code' && (
        <>
          <p className="muted" role="status">
            If {email.trim()} has a Piko account, a code is on its way. It works once and expires in {minutes} minutes. Check your
            spam folder if it does not arrive.
          </p>
          <Card>
            <form onSubmit={checkCode} className="form" noValidate>
              <label>
                Code from the email
                <input
                  value={code}
                  onChange={(e) => setCode(e.target.value.toUpperCase())}
                  placeholder="ABC-DEF-GHJ"
                  autoComplete="one-time-code"
                  required
                />
              </label>
              {error && (
                <p className="error" role="alert">
                  {error}
                </p>
              )}
              <button type="submit" className="btn btn-primary" disabled={busy || !code.trim()}>
                {busy ? 'Checking…' : 'Continue'}
              </button>
            </form>
          </Card>
          <p className="muted">
            No email?{' '}
            <button type="button" className="btn btn-soft" onClick={() => void sendCode()} disabled={busy}>
              Send a new code
            </button>
          </p>
        </>
      )}
      {step === 'password' && (
        <Card>
          <form onSubmit={savePassword} className="form" noValidate>
            <label>
              New password
              <input
                type="password"
                autoComplete="new-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                aria-describedby="reset-pw-help"
                required
              />
              <span id="reset-pw-help" className="muted small">
                At least {MIN_PASSWORD} characters.
              </span>
            </label>
            <label>
              Repeat the new password
              <input type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} required />
            </label>
            {error && (
              <p className="error" role="alert">
                {error}
              </p>
            )}
            <button type="submit" className="btn btn-primary" disabled={busy || !password || !confirm}>
              {busy ? 'Saving…' : 'Save new password'}
            </button>
          </form>
        </Card>
      )}
      <p className="muted">
        Remembered it? <Link to="/login">Sign in</Link>.
      </p>
    </main>
  )
}
