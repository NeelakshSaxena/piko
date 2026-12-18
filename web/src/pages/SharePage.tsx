import { useCallback, useEffect, useMemo, useState, type FormEvent } from 'react'
import { useLocation } from 'react-router-dom'
import { ApiError } from '../api/client'
import type { SharedView } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { Icon } from '../components/Icon'
import { FleetMap, TileNotice } from '../components/Map'
import { Card, FreshnessBadge, Loading, PageTitle, StatusBadge, Tile } from '../components/ui'
import { config } from '../config'
import {
  accuracyText,
  ageSeconds,
  batteryText,
  chargingText,
  coordinateText,
  formatAge,
  formatDateTime,
  freshnessOf,
  networkText,
} from '../lib/format'
import { buildRoute } from '../lib/route'
import { useNow } from '../lib/useAsync'
import { messageFor } from './LoginPage'

/** Per tab, like the parent's own session. Holds only the viewer token, never the password. */
const VIEWER_KEY = 'piko.share.viewer'

interface SavedViewer {
  link: string
  token: string
  expiresAt: string
}

function loadViewer(link: string): SavedViewer | null {
  try {
    const saved = JSON.parse(window.sessionStorage.getItem(VIEWER_KEY) ?? 'null') as SavedViewer | null
    if (saved && saved.link === link && Date.parse(saved.expiresAt) > Date.now()) return saved
  } catch {
    /* unreadable: sign in again */
  }
  return null
}

function saveViewer(value: SavedViewer | null): void {
  try {
    if (value) window.sessionStorage.setItem(VIEWER_KEY, JSON.stringify(value))
    else window.sessionStorage.removeItem(VIEWER_KEY)
  } catch {
    /* storage unavailable: the viewer signs in again after a reload */
  }
}

/** The link token is the URL fragment, which the browser never sends to a server. */
function linkFromHash(hash: string): string {
  return hash.replace(/^#/, '').trim()
}

function timeLeft(expiresAt: string, now: number): string {
  const seconds = Math.max(0, Math.floor((Date.parse(expiresAt) - now) / 1000))
  if (seconds === 0) return 'This link has ended'
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  return h > 0 ? `Link ends in ${h} h ${m} min` : `Link ends in ${m} min`
}

export function SharePage() {
  const { api } = useAuth()
  const { hash } = useLocation()
  const link = useMemo(() => linkFromHash(hash), [hash])
  const [viewer, setViewer] = useState<SavedViewer | null>(() => (link ? loadViewer(link) : null))
  const current = viewer && viewer.link === link ? viewer : null
  const [ended, setEnded] = useState(false)

  const signOut = useCallback((linkEnded: boolean) => {
    saveViewer(null)
    setViewer(null)
    setEnded(linkEnded)
  }, [])

  if (!link) {
    return (
      <main id="main" className="narrow">
        <PageTitle>Shared location</PageTitle>
        <Card>
          <p>This page needs the full link you were sent. Open the link exactly as it was shared with you.</p>
        </Card>
      </main>
    )
  }

  if (!current) {
    return (
      <SignIn
        ended={ended}
        onSignedIn={async (username, password) => {
          const session = await api.shareSignIn(link, username, password)
          const saved = { link, token: session.viewer_token, expiresAt: session.expires_at }
          saveViewer(saved)
          setEnded(false)
          setViewer(saved)
        }}
      />
    )
  }
  return <Viewer token={current.token} onEnded={() => signOut(true)} />
}

function SignIn({ ended, onSignedIn }: { ended: boolean; onSignedIn: (username: string, password: string) => Promise<void> }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await onSignedIn(username.trim(), password.trim())
    } catch (e) {
      // Every refusal looks the same on purpose, so the page cannot say which part was wrong.
      setError(
        e instanceof ApiError && e.status === 401
          ? 'That username and password do not match this link, or the link has ended or been stopped. Check with the person who sent it.'
          : messageFor(e),
      )
      setBusy(false)
    }
  }

  return (
    <main id="main" className="narrow">
      <PageTitle>Shared live location</PageTitle>
      {ended && (
        <Card tone="peach">
          <p role="status">
            This view has closed. The link may have ended or been stopped, or it was opened on another device. If it still works, you can sign in again.
          </p>
        </Card>
      )}
      <p className="muted">Enter the username and password that came with this link.</p>
      <Card>
        <form onSubmit={submit} className="form" noValidate>
          <label>
            Username
            <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" autoCapitalize="none" spellCheck={false} required />
          </label>
          <label>
            Password
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoComplete="off"
              placeholder="XXXX-XXXX-XXXX"
              required
            />
          </label>
          {error && (
            <p className="error" role="alert">
              {error}
            </p>
          )}
          <button type="submit" className="btn btn-primary" disabled={busy || !username || !password}>
            {busy ? 'Signing in…' : 'View location'}
          </button>
        </form>
      </Card>
      <p className="muted small">Piko is a family safety app. This link was shared with you by a parent and works for 24 hours at most.</p>
    </main>
  )
}

function Viewer({ token, onEnded }: { token: string; onEnded: () => void }) {
  const { api } = useAuth()
  const now = useNow(15_000)
  const [view, setView] = useState<SharedView | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      setView(await api.sharedView(token))
      setError(null)
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) onEnded()
      else setError(messageFor(e))
    }
  }, [api, token, onEnded])

  useEffect(() => {
    void load()
    const timer = setInterval(() => void load(), config.refreshMs)
    return () => clearInterval(timer)
  }, [load])

  const route = useMemo(() => {
    const points = (view?.route ?? []).map((p) => ({ lat: p.latitude, lon: p.longitude, at: p.occurred_at, accuracy: null }))
    return points.length > 1 ? buildRoute(points, config.gapSeconds) : null
  }, [view])

  if (!view) {
    return (
      <main id="main" className="page">
        {error ? (
          <Card tone="rose">
            <p role="alert">{error}</p>
          </Card>
        ) : (
          <Loading label="Loading the shared location…" />
        )}
      </main>
    )
  }

  const name = view.member_name ?? 'Your contact'
  const freshness = freshnessOf(view.occurred_at, now)
  const coords = view.available ? view.coordinates : null
  const h = view.health
  const markers = coords
    ? [{ id: 'child', label: name, lat: coords.latitude, lon: coords.longitude, accuracy: view.accuracy_meters ?? null, fresh: freshness === 'fresh' }]
    : []

  return (
    <main id="main" className="page">
      <PageTitle>{`${name}'s live location`}</PageTitle>
      <p className="muted">
        {timeLeft(view.expires_at, now)} · read-only view{view.label ? ` shared with ${view.label}` : ''}
      </p>
      {error && (
        <Card tone="peach">
          <p role="status">{error} Showing the last information that was loaded.</p>
        </Card>
      )}
      <Card>
        <div className="row between">
          <h2 className="h2">Where {name} is</h2>
          <span className="row">
            <FreshnessBadge freshness={freshness} ageSeconds={ageSeconds(view.occurred_at, now)} />
            <StatusBadge status={view.device_status} />
          </span>
        </div>
        {coords ? (
          <>
            <p>
              Last location {formatAge(ageSeconds(view.occurred_at, now))} ({formatDateTime(view.occurred_at)}) · {coordinateText(coords.latitude, coords.longitude)} ·{' '}
              {accuracyText(view.accuracy_meters)}
            </p>
            {freshness !== 'fresh' && (
              <p className="muted small">This is the last place the phone reported, not necessarily where they are now.</p>
            )}
          </>
        ) : (
          <p>No recent location. The phone has not reported where it is in the last 24 hours.</p>
        )}
        <FleetMap markers={markers} route={route} label={`Location and route for ${name}`} height={420} />
        <p className="muted small">
          {view.route.length === 0
            ? `No movement recorded since the link was shared (${formatDateTime(view.route_since)}).`
            : `Route since the link was shared (${formatDateTime(view.route_since)}), ${view.route.length} points.${view.route_truncated ? ' Only the most recent points are shown.' : ''} Dashed lines mean no location was reported for a while.`}
        </p>
        <TileNotice />
      </Card>
      <div className="tiles">
        <Tile tone="lavender" icon={<Icon name="battery" />} label="Battery" value={batteryText(h.battery_percent)} note={`${chargingText(h.battery_is_charging)}${h.battery_updated_at ? ` · reported ${formatAge(ageSeconds(h.battery_updated_at, now))}` : ''}`} />
        <Tile tone="sky" icon={<Icon name="signal" />} label="Network" value={networkText(h.network_type)} note={h.network_updated_at ? `reported ${formatAge(ageSeconds(h.network_updated_at, now))}` : 'Never reported'} />
        <Tile tone="mint" icon={<Icon name="shield" />} label="Phone" value={view.device_status === 'online' ? 'Reporting' : view.device_status === 'offline' ? 'Silent' : 'Unknown'} note="Inferred from when the phone last contacted Piko" />
      </div>
    </main>
  )
}
