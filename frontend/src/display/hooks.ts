import {
  useEffect,
  useEffectEvent,
  useState,
  useSyncExternalStore,
  type RefObject,
} from 'react'
import type { Position, Scenes, ShowcaseState } from './types'

const POLL_MS = 1000
const OFFLINE_AFTER_MS = 6000
const HOLD_S = 60 // a scene chosen by hand stays this long
const LATE_S = 8 // a time-lapse that has not finished by then has failed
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

export type Scene =
  | { kind: 'overview' | 'model' }
  | { kind: 'position' | 'timelapse'; id: string }

const ROUND = ['overview', 'position', 'timelapse', 'model'] as const
const OVERVIEW: Scene = { kind: 'overview' }

/**
 * What the big screen shows. Runs in rounds: overview, one position in large, its time-lapse,
 * the 3D model, and the next position in the next round. Choosing a scene by key, mouse or
 * touch interrupts that for a while. `finish` ends a time-lapse, which takes as long as it takes.
 */
export function useScene(
  positions: Position[],
  scenes: Scenes,
  { automatic, withModel }: { automatic: boolean; withModel: boolean },
): { scene: Scene; choose: (scene: Scene) => void; finish: () => void } {
  const [{ scene, byHand }, setScene] = useState({ scene: OVERVIEW, byHand: 0 })
  const [turn, setTurn] = useState(0)
  const choose = (next: Scene) => setScene({ scene: next, byHand: Date.now() })

  const advance = () => {
    const available = positions.filter((p) => p.clip)
    const subject = available[turn % available.length] as Position | undefined
    const possible = {
      overview: true,
      position: scenes.focus_s > 0 && !!subject,
      timelapse: scenes.timelapse_s > 0 && !!subject?.timelapse,
      model: scenes.model_s > 0 && withModel,
    }
    const later = ROUND.slice(ROUND.indexOf(scene.kind) + 1).find((kind) => possible[kind])
    if (byHand || !later) {
      setScene({ scene: OVERVIEW, byHand: 0 })
      if (!byHand) setTurn(turn + 1)
    } else {
      setScene({ scene: { kind: later, id: subject?.id ?? '' }, byHand: 0 })
    }
  }
  const onTimer = useEffectEvent(advance)

  const seconds = byHand
    ? HOLD_S
    : {
        overview: scenes.overview_s,
        position: scenes.focus_s,
        timelapse: scenes.timelapse_s + LATE_S,
        model: scenes.model_s,
      }[scene.kind]
  useEffect(() => {
    if (!automatic) return
    const timer = setInterval(() => onTimer(), seconds * 1000)
    return () => clearInterval(timer)
  }, [scene, seconds, automatic])

  const onKey = useEffectEvent((event: KeyboardEvent) => {
    if (event.ctrlKey || event.altKey || event.metaKey) return
    const key = event.key.toLowerCase()
    const position = positions[Number(key) - 1]
    if (key === '0' || key === 'escape') choose(OVERVIEW)
    else if (key === 'm') choose({ kind: 'model' })
    else if (key === 'z') {
      const shown = positions.find((p) => 'id' in scene && p.id === scene.id && p.timelapse)
      const chosen = shown ?? worst(positions.filter((p) => p.timelapse))
      if (chosen) choose({ kind: 'timelapse', id: chosen.id })
    } else if (position?.clip) choose({ kind: 'position', id: position.id })
  })
  useEffect(() => {
    if (!automatic) return
    const listener = (event: KeyboardEvent) => onKey(event)
    window.addEventListener('keydown', listener)
    return () => window.removeEventListener('keydown', listener)
  }, [automatic])

  const finish = () => {
    if (scene.kind === 'timelapse' && !byHand) advance()
  }
  return { scene, choose, finish }
}

/** The position with the longest crack. */
export function worst(positions: Position[]): Position | undefined {
  const score = ({ clip }: Position) =>
    clip ? (clip.longest_mm ?? 0) + (clip.cracks.length > 0 ? 1e-3 : 0) : -1
  return [...positions].sort((a, b) => score(b) - score(a))[0]
}

/** Whether an element can be seen right now. What cannot be seen does not need to move. */
export function useOnScreen(ref: RefObject<Element | null>): boolean {
  const [onScreen, setOnScreen] = useState(false)
  useEffect(() => {
    if (!ref.current) return
    const observer = new IntersectionObserver((entries) =>
      setOnScreen(entries[entries.length - 1].isIntersecting),
    )
    observer.observe(ref.current)
    return () => observer.disconnect()
  }, [ref])
  return onScreen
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
