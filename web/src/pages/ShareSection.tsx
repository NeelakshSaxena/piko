import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { ApiError } from '../api/client'
import type { ShareIssued, ShareState, ShareSummary } from '../api/types'
import { useAuth } from '../auth/AuthContext'
import { useFamily } from '../auth/FamilyContext'
import { Card, Chip, ErrorState } from '../components/ui'
import { formatAge, formatDateTime, ageSeconds } from '../lib/format'
import { useNow } from '../lib/useAsync'

function asError(e: unknown): ApiError {
  return e instanceof ApiError ? e : new ApiError(0, 'UNKNOWN', 'Something went wrong.')
}

/** The link carries its token in the #fragment, which browsers never send to any server or in a Referer. */
export function shareUrl(linkToken: string, origin: string = window.location.origin): string {
  return `${origin}/share#${linkToken}`
}

export function shareMessage(issued: ShareIssued, origin?: string): string {
  return [
    `Live location link (works for 24 hours, until ${formatDateTime(issued.expires_at)}):`,
    shareUrl(issued.link_token, origin),
    `Username: ${issued.username}`,
    `Password: ${issued.password}`,
  ].join('\n')
}

const STATE_LABEL: Record<ShareState, { text: string; tone: 'mint' | 'grey' | 'amber' | 'rose' }> = {
  active: { text: 'Active', tone: 'mint' },
  expired: { text: 'Expired', tone: 'grey' },
  revoked: { text: 'Stopped', tone: 'grey' },
  locked: { text: 'Locked: too many wrong passwords', tone: 'rose' },
}

export function ShareSection({ familyId }: { familyId: string }) {
  const { api } = useAuth()
  const { children } = useFamily()
  const now = useNow(30_000)
  const [memberId, setMemberId] = useState('')
  const [label, setLabel] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  const [issued, setIssued] = useState<ShareIssued | null>(null)
  const [copied, setCopied] = useState(false)
  const [shares, setShares] = useState<ShareSummary[] | null>(null)
  const [listError, setListError] = useState<ApiError | null>(null)

  const chosen = memberId || children[0]?.member.id || ''

  const load = useCallback(async () => {
    try {
      setShares(await api.shares(familyId))
      setListError(null)
    } catch (e) {
      setListError(asError(e))
    }
  }, [api, familyId])

  useEffect(() => {
    void load()
  }, [load])

  async function create(event: FormEvent) {
    event.preventDefault()
    if (!chosen) return
    setBusy(true)
    setError(null)
    setCopied(false)
    try {
      setIssued(await api.createShare(chosen, label.trim() || undefined))
      setLabel('')
      await load()
    } catch (e) {
      setError(asError(e))
    } finally {
      setBusy(false)
    }
  }

  async function revoke(shareId: string) {
    setError(null)
    try {
      await api.revokeShare(shareId)
      if (issued?.share_id === shareId) setIssued(null)
      await load()
    } catch (e) {
      setError(asError(e))
    }
  }

  async function copy() {
    if (!issued) return
    try {
      await navigator.clipboard.writeText(shareMessage(issued))
      setCopied(true)
    } catch {
      setCopied(false)
    }
  }

  const active = (shares ?? []).filter((s) => s.state === 'active' && Date.parse(s.expires_at) > now)
  const ended = (shares ?? []).filter((s) => !active.includes(s)).slice(0, 5)

  return (
    <Card>
      <h2 className="h2">Share a live location link</h2>
      <p className="muted">
        Let one person outside the family follow a child for 24 hours: where they are, where they went since you shared, and their phone's battery and
        network. They never see SOS alerts, messages or anything else, and they cannot change anything. You can stop the link at any time.
      </p>
      {children.length === 0 ? (
        <p className="muted">Link a child's phone first.</p>
      ) : (
        <form onSubmit={create} className="form" noValidate>
          {children.length > 1 && (
            <label>
              Child
              <select value={chosen} onChange={(e) => setMemberId(e.target.value)}>
                {children.map(({ member }) => (
                  <option key={member.id} value={member.id}>
                    {member.name ?? 'Unnamed phone'}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label>
            Who is it for? (optional, only you see this)
            <input value={label} onChange={(e) => setLabel(e.target.value)} maxLength={60} autoComplete="off" placeholder="e.g. Grandma" />
          </label>
          {error && <ErrorState error={error} what="the share link" />}
          <button type="submit" className="btn btn-primary" disabled={busy || !chosen}>
            {busy ? 'Creating…' : 'Create 24-hour link'}
          </button>
        </form>
      )}

      {issued && (
        <div className="secret" aria-live="polite">
          <p>
            <strong>Link:</strong> <code className="wrap">{shareUrl(issued.link_token)}</code>
          </p>
          <p>
            <strong>Username:</strong> <code>{issued.username}</code>
          </p>
          <p>
            <strong>Password:</strong>{' '}
            <code aria-label={`Password ${issued.password.split('').join(' ')}`}>{issued.password}</code>
          </p>
          <p>Works until {formatDateTime(issued.expires_at)} · one person at a time · 10 wrong passwords lock it.</p>
          <p className="muted small">Shown only now. Piko keeps only a scrambled copy, so it cannot show this password again.</p>
          <button type="button" className="btn btn-soft" onClick={() => void copy()}>
            {copied ? 'Copied' : 'Copy link, username and password'}
          </button>
        </div>
      )}

      {listError && <ErrorState error={listError} what="your share links" onRetry={() => void load()} />}
      {active.length > 0 && (
        <>
          <h3 className="h3">Active links</h3>
          <ul className="plain list">
            {active.map((s) => (
              <li key={s.share_id} className="row between">
                <span>
                  <strong>{s.label ?? s.username}</strong>
                  <span className="muted small">
                    {' '}
                    · {s.member_name ?? 'child'} · until {formatDateTime(s.expires_at)} ·{' '}
                    {s.last_viewed_at ? `opened ${formatAge(ageSeconds(s.last_viewed_at, now))}` : 'not opened yet'}
                  </span>
                </span>
                <button type="button" className="btn btn-soft" onClick={() => void revoke(s.share_id)}>
                  Stop link{s.label ? ` for ${s.label}` : ''}
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
      {ended.length > 0 && (
        <>
          <h3 className="h3">Recent links</h3>
          <ul className="plain list">
            {ended.map((s) => {
              const state = s.state === 'active' ? STATE_LABEL.expired : STATE_LABEL[s.state]
              return (
                <li key={s.share_id} className="row between">
                  <span>
                    {s.label ?? s.username}
                    <span className="muted small"> · {s.member_name ?? 'child'} · made {formatDateTime(s.created_at)}</span>
                  </span>
                  <Chip tone={state.tone}>{state.text}</Chip>
                </li>
              )
            })}
          </ul>
        </>
      )}
    </Card>
  )
}
