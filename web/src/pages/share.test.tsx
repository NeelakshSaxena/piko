import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { forwardRef } from 'react'
import { describe, expect, it, vi } from 'vitest'
import type { SharedView, ShareSummary } from '../api/types'
import { CHILD_ID, FAMILY_ID, a11yViolations, apiError, detail, json, renderApp, sessionRoutes } from '../test/helpers'
import { shareMessage, shareUrl } from './ShareSection'

vi.mock('../components/Map', () => ({
  FleetMap: forwardRef(function FleetMap(
    { markers, route }: { markers: { fresh: boolean }[]; route?: { segments: unknown[] } | null },
    _ref,
  ) {
    return <div data-testid="map" role="img" aria-label="map" data-markers={markers.length} data-segments={route ? route.segments.length : 'no-route'} />
  }),
  TileNotice: () => <p>tile notice</p>,
}))

const LINK = 'L1nkT0kenL1nkT0kenL1nkT0kenL1nkT0kenAbCdE'
const ago = (s: number) => new Date(Date.now() - s * 1000).toISOString()
const ahead = (s: number) => new Date(Date.now() + s * 1000).toISOString()

function sharedView(extra: Partial<SharedView> = {}): SharedView {
  return {
    member_name: 'Aarav', label: 'Grandma', expires_at: ahead(20 * 3600), available: true, freshness: 'fresh',
    freshness_seconds: 30, device_status: 'online', coordinates: { latitude: 12.9716, longitude: 77.5946 },
    accuracy_meters: 12, occurred_at: ago(30),
    health: { battery_percent: 64, battery_is_charging: false, battery_updated_at: ago(60), network_type: 'cellular', network_updated_at: ago(60) },
    route: [
      { latitude: 12.97, longitude: 77.59, occurred_at: ago(600) },
      { latitude: 12.9716, longitude: 77.5946, occurred_at: ago(30) },
    ],
    route_since: ago(3600), route_truncated: false, ...extra,
  }
}

function summaryRow(extra: Partial<ShareSummary> = {}): ShareSummary {
  return {
    share_id: 'share-1', member_id: CHILD_ID, member_name: 'Aarav', label: 'Grandma', username: 'piko-abc234',
    state: 'active', created_at: ago(3600), expires_at: ahead(23 * 3600), last_viewed_at: null, ...extra,
  }
}

describe('share link: viewer page', () => {
  it('asks for the username and password, then shows location, route and phone health only', async () => {
    let signInBody: unknown = null
    let viewAuth: string | null = null
    const view = renderApp(`/share#${LINK}`, {
      'POST /share/session': ({ body }) => {
        signInBody = body
        return json({ viewer_token: 'pks_viewer', expires_at: ahead(20 * 3600) }, 201)
      },
      'GET /share/view': ({ init }) => {
        viewAuth = new Headers(init.headers).get('Authorization')
        return json(sharedView())
      },
    }, { signedIn: false })
    expect(await screen.findByRole('heading', { name: 'Shared live location' })).toBeInTheDocument()
    expect(await a11yViolations(view.container)).toEqual([])
    await userEvent.type(screen.getByLabelText('Username'), 'piko-abc234')
    await userEvent.type(screen.getByLabelText('Password'), 'ABCD-EFGH-JKLM')
    await userEvent.click(screen.getByRole('button', { name: 'View location' }))
    expect(await screen.findByRole('heading', { name: "Aarav's live location" })).toBeInTheDocument()
    expect(signInBody).toEqual({ link: LINK, username: 'piko-abc234', password: 'ABCD-EFGH-JKLM' })
    expect(viewAuth).toBe('Bearer pks_viewer')
    expect(screen.getByText(/Link ends in 19 h|Link ends in 20 h/)).toBeInTheDocument()
    expect(screen.getByTestId('map')).toHaveAttribute('data-markers', '1')
    expect(screen.getByTestId('map')).toHaveAttribute('data-segments', '1')
    expect(screen.getByText('64%')).toBeInTheDocument()
    expect(screen.getByText('Mobile data')).toBeInTheDocument()
    // nothing about SOS or messages exists on this page, and no parent session was touched
    expect(screen.queryByText(/sos/i)).toBeNull()
    expect(screen.queryByText(/message/i)).toBeNull()
    expect(view.store.value).toBeNull()
    expect(view.server.calls).not.toContain('POST /auth/session/refresh')
    expect(await a11yViolations(view.container)).toEqual([])
  })

  it('gives one answer for every refusal at sign-in', async () => {
    renderApp(`/share#${LINK}`, { 'POST /share/session': apiError(401, 'AUTH_INVALID') }, { signedIn: false })
    await userEvent.type(await screen.findByLabelText('Username'), 'someone')
    await userEvent.type(screen.getByLabelText('Password'), 'wrong')
    await userEvent.click(screen.getByRole('button', { name: 'View location' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('do not match this link, or the link has ended or been stopped')
  })

  it('goes back to sign-in, with a note, when the link ends or is stopped', async () => {
    window.sessionStorage.setItem('piko.share.viewer', JSON.stringify({ link: LINK, token: 'pks_old', expiresAt: ahead(3600) }))
    renderApp(`/share#${LINK}`, { 'GET /share/view': apiError(401, 'AUTH_INVALID') }, { signedIn: false })
    expect(await screen.findByText(/This view has closed/)).toBeInTheDocument()
    expect(screen.getByLabelText('Username')).toBeInTheDocument()
    expect(window.sessionStorage.getItem('piko.share.viewer')).toBeNull()
  })

  it('says plainly when the last location is old, and when there is none', async () => {
    window.sessionStorage.setItem('piko.share.viewer', JSON.stringify({ link: LINK, token: 'pks_ok', expiresAt: ahead(3600) }))
    renderApp(`/share#${LINK}`, {
      'GET /share/view': json(sharedView({ freshness: 'stale', occurred_at: ago(3 * 3600), route: [] })),
    }, { signedIn: false })
    expect(await screen.findByText(/not necessarily where they are now/)).toBeInTheDocument()
    expect(screen.getByText(/No movement recorded since the link was shared/)).toBeInTheDocument()
    expect(screen.getByTestId('map')).toHaveAttribute('data-segments', 'no-route')
  })

  it('needs the full link', async () => {
    renderApp('/share', {}, { signedIn: false })
    expect(await screen.findByText(/needs the full link/)).toBeInTheDocument()
  })
})

describe('share link: parent controls', () => {
  function childRoutes() {
    return { ...sessionRoutes('parent'), [`GET /families/${FAMILY_ID}`]: json(detail('parent', true)) }
  }

  it('creates a link and shows the link, username and password once', async () => {
    let created: unknown = null
    const routes = {
      ...childRoutes(),
      'POST /shares': ({ body }: { body: unknown }) => {
        created = body
        return json({ share_id: 'share-1', member_id: CHILD_ID, label: 'Grandma', link_token: LINK, username: 'piko-abc234', password: 'ABCD-EFGH-JKLM', expires_at: ahead(24 * 3600) }, 201)
      },
    }
    const view = renderApp('/family', routes)
    await userEvent.type(await screen.findByLabelText(/Who is it for/), 'Grandma')
    await userEvent.click(screen.getByRole('button', { name: 'Create 24-hour link' }))
    expect(await screen.findByText('piko-abc234')).toBeInTheDocument()
    expect(screen.getByText('ABCD-EFGH-JKLM')).toBeInTheDocument()
    expect(screen.getByText(shareUrl(LINK))).toBeInTheDocument()
    expect(screen.getByText(/cannot show this password again/)).toBeInTheDocument()
    expect(created).toEqual({ member_id: CHILD_ID, label: 'Grandma' })
    expect(await a11yViolations(view.container)).toEqual([])
  })

  it('lists active links and stops one', async () => {
    let rows = [summaryRow(), summaryRow({ share_id: 'share-0', label: null, username: 'piko-old111', state: 'expired', expires_at: ago(60) })]
    const deleted: string[] = []
    const routes = {
      ...childRoutes(),
      [`GET /families/${FAMILY_ID}/shares`]: () => json({ shares: rows }),
      'DELETE /shares/share-1': () => {
        deleted.push('share-1')
        rows = rows.map((r) => (r.share_id === 'share-1' ? { ...r, state: 'revoked' as const } : r))
        return json(null, 204)
      },
    }
    renderApp('/family', routes)
    const stop = await screen.findByRole('button', { name: 'Stop link for Grandma' })
    expect(screen.getByText(/not opened yet/)).toBeInTheDocument()
    expect(within(screen.getByText('piko-old111').closest('li') as HTMLElement).getByText('Expired')).toBeInTheDocument()
    await userEvent.click(stop)
    await waitFor(() => expect(deleted).toEqual(['share-1']))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Stop link for Grandma' })).toBeNull())
    expect(screen.getByText('Stopped')).toBeInTheDocument()
  })

  it('is not offered to a guardian', async () => {
    renderApp('/family', sessionRoutes('guardian'))
    expect(await screen.findByText('View-only access')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Create 24-hour link' })).toBeNull()
  })

  it('puts the token in the fragment, which is never sent to a server', () => {
    expect(shareUrl('abc', 'https://piko.example')).toBe('https://piko.example/share#abc')
    const text = shareMessage({ share_id: 's', member_id: 'm', label: null, link_token: 'abc', username: 'piko-x', password: 'AAAA-BBBB-CCCC', expires_at: ahead(3600) }, 'https://piko.example')
    expect(text).toContain('https://piko.example/share#abc')
    expect(text).toContain('Username: piko-x')
    expect(text).toContain('Password: AAAA-BBBB-CCCC')
  })
})
