import { useEffect, useId, useRef, useState } from 'react'
import { formatAxis, formatCount, formatMm } from './format'
import type { Moment } from './TimelapsePlayer'
import type { Position } from './types'

interface Props {
  positions: Position[]
  focus: string
  moment: Moment | null // of the time-lapse, the curve is then drawn up to there
}

interface Line {
  id: string
  label: string
  points: { x: number; y: number }[]
}

function niceTicks(max: number, count: number): number[] {
  const rough = max / count
  const power = 10 ** Math.floor(Math.log10(rough))
  const step = power * ([1, 2, 5].find((m) => m * power >= rough) ?? 10)
  return Array.from({ length: Math.floor(max / step + 1e-9) + 1 }, (_, i) => i * step)
}

/** Height of a curve at x, between its points as well. */
function heightAt(points: Line['points'], x: number): number {
  const after = points.findIndex((p) => p.x >= x)
  if (after < 0) return points[points.length - 1].y
  if (after === 0) return points[0].y
  const [a, b] = [points[after - 1], points[after]]
  return a.y + ((b.y - a.y) * (x - a.x)) / (b.x - a.x)
}

/** Crack length over load cycles, or over time as long as no counter is connected. */
export function GrowthChart({ positions, focus, moment }: Props) {
  const box = useRef<HTMLDivElement>(null)
  const [size, setSize] = useState({ width: 0, height: 0, em: 16 })
  const [pointer, setPointer] = useState<number | null>(null)

  useEffect(() => {
    if (!box.current) return
    const observer = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect
      setSize({ width, height, em: parseFloat(getComputedStyle(entry.target).fontSize) })
    })
    observer.observe(box.current)
    return () => observer.disconnect()
  }, [])

  const all = positions.flatMap((p) => p.curve)
  const byCycles = all.filter((p) => p.load_cycles !== null).length > all.length / 2
  const lines: Line[] = positions
    .map((p) => ({
      id: p.id,
      label: p.label,
      points: p.curve.flatMap(({ time, load_cycles, length_mm }) => {
        const x = byCycles ? load_cycles : time
        return x === null ? [] : [{ x, y: length_mm }]
      }),
    }))
    .filter((line) => line.points.length > 1)
    .sort((a, b) => Number(a.id === focus) - Number(b.id === focus)) // focused one on top

  return (
    <div className="chart-box" ref={box}>
      {lines.length === 0 ? (
        <p>Sobald mehrere Aufnahmen ausgewertet sind, wächst hier die Risskurve.</p>
      ) : (
        size.width > 0 && (
          <Plot
            {...{ lines, focus, byCycles, size, pointer }}
            until={moment && (byCycles ? moment.load_cycles : moment.time)}
            onPointer={setPointer}
          />
        )
      )}
    </div>
  )
}

interface PlotProps {
  lines: Line[]
  focus: string
  byCycles: boolean
  size: { width: number; height: number; em: number }
  until: number | null
  pointer: number | null // horizontal position in px
  onPointer: (x: number | null) => void
}

function Plot({ lines, focus, byCycles, size, until, pointer, onPointer }: PlotProps) {
  const clip = useId()
  const { width, height, em } = size
  const left = 2 * em
  const longest = Math.max(...lines.map((line) => line.label.length))
  const right = width - (1 + 0.53 * longest) * em // names at the line ends
  const top = 2.2 * em
  const bottom = height - 2 * em

  const xs = lines.flatMap((line) => line.points.map((p) => p.x))
  const xMin = byCycles ? 0 : Math.min(...xs)
  const xMax = Math.max(...xs, xMin + 1)
  const yMax = Math.max(1, ...lines.flatMap((line) => line.points.map((p) => p.y))) * 1.08
  const sx = (x: number) => left + ((x - xMin) / (xMax - xMin)) * (right - left)
  const sy = (y: number) => bottom - (y / yMax) * (bottom - top)

  const ends = lines
    .map((line) => ({ ...line, at: sy(line.points[line.points.length - 1].y) }))
    .sort((a, b) => a.at - b.at)
  const gap = 1.25 * em
  const labelY: number[] = []
  ends.forEach(({ at }, i) => labelY.push(i === 0 ? at : Math.max(at, labelY[i - 1] + gap)))
  const overflow = Math.max(0, labelY[labelY.length - 1] - bottom)
  for (let i = labelY.length - 1; i >= 0; i--) {
    const limit = i === labelY.length - 1 ? bottom : labelY[i + 1] - gap
    if (overflow > 0) labelY[i] = Math.min(labelY[i], limit)
  }

  const main = lines.find((line) => line.id === focus)
  const last = main?.points[main.points.length - 1]
  const nearest = (x: number) => (a: Line['points'][0], b: Line['points'][0]) =>
    Math.abs(sx(b.x) - x) < Math.abs(sx(a.x) - x) ? b : a
  const picked = main && pointer !== null ? main.points.reduce(nearest(pointer)) : null
  const running =
    main && until !== null && !picked ? { x: until, y: heightAt(main.points, until) } : null
  const readout = picked && `${formatMm(picked.y)} ${byCycles ? 'bei' : 'am'} ${describe(picked.x)}`
  const dot = picked ?? running ?? last

  function polyline(line: Line) {
    return line.points.map((p) => `${sx(p.x).toFixed(1)},${sy(p.y).toFixed(1)}`).join(' ')
  }

  function describe(x: number) {
    return byCycles
      ? `${formatCount(x)} Lastwechseln`
      : new Date(x * 1000).toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' })
  }

  return (
    <svg
      width={width}
      height={height}
      role="img"
      aria-label={
        main && last ? `Risslänge ${main.label}: zuletzt ${formatMm(last.y)}` : 'Risslängen'
      }
      onPointerMove={(e) => onPointer(e.clientX - e.currentTarget.getBoundingClientRect().left)}
      onPointerLeave={() => onPointer(null)}
    >
      <text className="axis-title" x={0} y={em}>
        {readout || 'Risslänge in mm'}
      </text>
      {niceTicks(yMax, 3).map((y) => (
        <g key={y}>
          <line className="grid" x1={left} x2={right} y1={sy(y)} y2={sy(y)} />
          <text className="tick" x={left - 0.6 * em} y={sy(y)} dy="0.35em" textAnchor="end">
            {formatCount(y)}
          </text>
        </g>
      ))}
      {byCycles ? (
        niceTicks(xMax, width > 40 * em ? 4 : 2).map((x) => (
          <text className="tick" key={x} x={sx(x)} y={height - 0.4 * em} textAnchor={x ? 'middle' : 'start'}>
            {x ? formatAxis(x) : '0 Lastwechsel'}
          </text>
        ))
      ) : (
        <>
          <text className="tick" x={left} y={height - 0.4 * em}>{describe(xMin)}</text>
          <text className="tick" x={right} y={height - 0.4 * em} textAnchor="end">{describe(xMax)}</text>
        </>
      )}
      {lines.map((line) => (
        <polyline
          key={line.id}
          className="curve"
          data-main={line.id === focus && !running}
          points={polyline(line)}
        />
      ))}
      {main && running && (
        <>
          <clipPath id={clip}>
            <rect width={sx(running.x)} height={height} />
          </clipPath>
          <polyline className="curve" data-main clipPath={`url(#${clip})`} points={polyline(main)} />
        </>
      )}
      {dot && <circle className="end" cx={sx(dot.x)} cy={sy(dot.y)} r={0.38 * em} />}
      {ends.map((line, i) => (
        <text
          key={line.id}
          className="end-label"
          data-main={line.id === focus}
          x={right + 0.8 * em}
          y={labelY[i]}
          dy="0.35em"
        >
          {line.label}
        </text>
      ))}
    </svg>
  )
}
