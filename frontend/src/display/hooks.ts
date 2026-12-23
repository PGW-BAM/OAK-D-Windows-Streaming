import { useEffect, useEffectEvent, useState, useSyncExternalStore } from 'react'
import type { Position, ShowcaseState } from './types'

const POLL_MS = 1000
const OFFLINE_AFTER_MS = 6000
const HOLD_S = 60 // a position chosen by hand stays this long
const CURSOR_MS = 3000

/** Current state of the display server. Keeps the last one while the server is away. */
export function useShowcase(): { state: ShowcaseState | null; offline: boolean } {
  const [state, setState] = useState<ShowcaseState | null>(null)
  const [offline, setOffline] = useState(false)

  useEffect(() => {
    let stopped = false
    let timer = 0
    let lastAnswer = performance.now()

    async function poll() {
      try {
        const res = await fetch('/api/showcase/state', { signal: AbortSignal.timeout(4000) })
        if (!res.ok) throw new Error(`HTTP ${res.status}`)
        const next = (await res.json()) as ShowcaseState
        if (stopped) return
        lastAnswer = performance.now()
        setState(next)
        setOffline(false)
      } catch {
        if (!stopped && performance.now() - lastAnswer > OFFLINE_AFTER_MS) setOffline(true)
      }
      if (!stopped) timer = window.setTimeout(poll, POLL_MS)
    }

    poll()
    return () => {
      stopped = true
      clearTimeout(timer)
    }
  }, [])

  return { state, offline }
}

/**
 * Which position is shown in large. Alternates between overview (null) and one position after
 * the other; choosing one by key, mouse or touch interrupts that for a while.
 */
export function useScene(
  positions: Position[],
  scenes: ShowcaseState['scenes'],
  automatic: boolean,
): [string | null, (id: string | null) => void] {
  const [scene, setScene] = useState<{ focus: string | null; byHand: number }>({
    focus: null,
    byHand: 0,
  })
  const [turn, setTurn] = useState(0)
  const choose = (focus: string | null) => setScene({ focus, byHand: Date.now() })

  const advance = useEffectEvent(() => {
    const available = positions.filter((p) => p.clip)
    if (scene.focus !== null || scenes.focus_s === 0 || available.length === 0) {
      setScene({ focus: null, byHand: 0 })
    } else {
      setScene({ focus: available[turn % available.length].id, byHand: 0 })
      setTurn(turn + 1)
    }
  })
  const seconds = scene.byHand ? HOLD_S : scene.focus ? scenes.focus_s : scenes.overview_s
  useEffect(() => {
    if (!automatic) return
    const timer = setInterval(() => advance(), seconds * 1000)
    return () => clearInterval(timer)
  }, [scene, seconds, automatic])

  const onKey = useEffectEvent((event: KeyboardEvent) => {
    if (event.ctrlKey || event.altKey || event.metaKey) return
    if (event.key === '0' || event.key === 'Escape') choose(null)
    const position = positions[Number(event.key) - 1]
    if (position?.clip) choose(position.id)
  })
  useEffect(() => {
    const listener = (event: KeyboardEvent) => onKey(event)
    window.addEventListener('keydown', listener)
    return () => window.removeEventListener('keydown', listener)
  }, [])

  return [scene.focus, choose]
}

export function useMediaQuery(query: string): boolean {
  return useSyncExternalStore(
    (onChange) => {
      const list = matchMedia(query)
      list.addEventListener('change', onChange)
      return () => list.removeEventListener('change', onChange)
    },
    () => matchMedia(query).matches,
  )
}

/** A screen nobody touches: keep it awake and hide the mouse pointer. */
export function useKiosk(): void {
  useEffect(() => {
    let timer = 0
    const showCursor = () => {
      document.documentElement.style.cursor = ''
      clearTimeout(timer)
      timer = window.setTimeout(() => {
        document.documentElement.style.cursor = 'none'
      }, CURSOR_MS)
    }
    const stayAwake = () => {
      if (document.visibilityState === 'visible') {
        navigator.wakeLock?.request('screen').catch(() => {}) // only a convenience
      }
    }
    showCursor()
    stayAwake()
    window.addEventListener('pointermove', showCursor)
    document.addEventListener('visibilitychange', stayAwake)
    return () => {
      clearTimeout(timer)
      window.removeEventListener('pointermove', showCursor)
      document.removeEventListener('visibilitychange', stayAwake)
    }
  }, [])
}
