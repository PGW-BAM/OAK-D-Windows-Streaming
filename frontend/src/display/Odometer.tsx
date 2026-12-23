import { useEffect, useRef } from 'react'
import { formatCount } from './format'

const REEL = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 0]
const CATCH_UP_S = 0.6
const MAX_AHEAD_MS = 3000 // a count normally is up to 2 s old when the next one arrives

/** Reel position 0..10 of one digit. Like a mechanical counter it only turns while all lower
 * digits are on their way from 9 to 0. */
function reelPosition(value: number, place: number): number {
  const whole = Math.floor(value / place)
  return (whole % 10) + Math.max(0, value - whole * place - (place - 1))
}

interface Props {
  count: number
  frequencyHz: number
  ageS: number // how long ago the count was measured
}

/** Rolling counter. Between two updates it runs on at the frequency of the machine, but it
 * stops when the updates stop: it must not show load cycles that nobody counted. */
export function Odometer({ count, frequencyHz, ageS }: Props) {
  const root = useRef<HTMLSpanElement>(null)
  const source = useRef({ count, hz: 0, at: 0 })

  useEffect(() => {
    source.current = { count, hz: frequencyHz, at: performance.now() - ageS * 1000 }
  }, [count, frequencyHz, ageS])

  useEffect(() => {
    const calm = matchMedia('(prefers-reduced-motion: reduce)')
    let shown = NaN
    let last = 0
    let frame = 0

    const turn = (now: number) => {
      const { count, hz, at } = source.current
      const target = count + (hz * Math.min(now - at, MAX_AHEAD_MS)) / 1000
      const speed = now - at < MAX_AHEAD_MS ? hz : 0
      const elapsed = (now - last) / 1000
      last = now
      const error = target - shown
      if (!(Math.abs(error) < 20 + 2 * hz)) {
        shown = target // first frame, new test, or the page was hidden for a while
      } else {
        const step = speed * elapsed + error * Math.min(1, elapsed / CATCH_UP_S)
        shown += hz > 0 ? Math.max(0, step) : step // a running machine never counts back
      }
      const value = Math.max(0, calm.matches ? Math.floor(shown) : shown)
      root.current?.querySelectorAll<HTMLElement>('.digit').forEach((digit) => {
        const place = Number(digit.dataset.place)
        digit.hidden = place > 1 && value < place
        const reel = digit.firstElementChild?.firstElementChild as HTMLElement
        const offset = (reelPosition(value, place) / REEL.length) * 100
        reel.style.transform = `translateY(${-offset.toFixed(3)}%)`
      })
      frame = requestAnimationFrame(turn)
    }
    frame = requestAnimationFrame(turn)
    return () => cancelAnimationFrame(frame)
  }, [])

  // One digit more than needed, hidden until the count gets there.
  const places = Array.from({ length: String(Math.floor(count)).length + 1 }, (_, i) => 10 ** i)
  return (
    <span className="odometer" ref={root} role="img" aria-label={formatCount(count)}>
      {places.reverse().map((place) => (
        <span className="digit" key={place} data-place={place} hidden={place > 1 && count < place}>
          <span className="window">
            <span className="reel">
              {REEL.map((n, i) => (
                <span key={i}>{n}</span>
              ))}
            </span>
          </span>
          {place > 1 && Math.log10(place) % 3 === 0 && <span className="point">.</span>}
        </span>
      ))}
    </span>
  )
}
