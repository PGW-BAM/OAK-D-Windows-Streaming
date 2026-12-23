import { useId } from 'react'
import { formatMm } from './format'
import type { Crack } from './types'

const WIDTH = 1000

type Point = [number, number]

interface Props {
  cracks: Crack[]
  ratio: number
  rotate180: boolean
  view: 'small' | 'large' | 'timelapse' // large draws them bit by bit, timelapse at once
}

/** Outlines the detected cracks, so that the crack itself stays visible inside the outline. */
export function CrackOverlay({ cracks, ratio, rotate180, view }: Props) {
  const id = useId()
  const height = WIDTH / ratio
  const place = ([x, y]: Point): Point =>
    rotate180 ? [(1 - x) * WIDTH, (1 - y) * height] : [x * WIDTH, y * height]

  return (
    <svg className="cracks" data-view={view} viewBox={`0 0 ${WIDTH} ${height}`} aria-hidden>
      {cracks.map((crack, i) => {
        if (crack.path.length < 2) return null
        const points = crack.path.map(place)
        const d = `M${points.map(([x, y]) => `${x.toFixed(1)} ${y.toFixed(1)}`).join('L')}`
        return (
          <g key={i}>
            <mask id={`${id}${i}`} maskUnits="userSpaceOnUse" width={WIDTH} height={height}>
              <rect width={WIDTH} height={height} fill="#fff" />
              <path className="inside" d={d} />
            </mask>
            <g mask={`url(#${id}${i})`}>
              <path className="outline" d={d} pathLength={1} />
            </g>
            {view !== 'small' && crack.length_mm !== null && (
              <Dimension points={points} label={formatMm(crack.length_mm)} />
            )}
          </g>
        )
      })}
    </svg>
  )
}

/** Dimension line parallel to the crack, as in a technical drawing. */
function Dimension({ points, label }: { points: Point[]; label: string }) {
  const [[x0, y0], [x1, y1]] = [points[0], points[points.length - 1]].sort((a, b) => a[0] - b[0])
  const tilt = Math.atan2(y1 - y0, x1 - x0)
  // A level line looks calmer. The direction of a very short crack means nothing.
  const angle = Math.abs(tilt) < 0.2 || Math.hypot(x1 - x0, y1 - y0) < 60 ? 0 : tilt
  const [ux, uy] = [Math.cos(angle), Math.sin(angle)]
  const length = (x1 - x0) * ux + (y1 - y0) * uy
  const across = points.map(([x, y]) => (y - y0) * ux - (x - x0) * uy) // distance from the line
  const above = Math.min(...points.map(([, y]) => y)) > 140
  const y = above ? Math.min(...across) - 46 : Math.max(...across) + 46
  const outward = above ? -1 : 1

  return (
    <g className="dimension" transform={`translate(${x0} ${y0}) rotate(${(angle * 180) / Math.PI})`}>
      <path
        d={
          `M0 ${y - outward * 26}V${y + outward * 9}` +
          `M${length} ${y - outward * 26}V${y + outward * 9}M0 ${y}H${length}` +
          `M-7 ${y + 7}L7 ${y - 7}M${length - 7} ${y + 7}L${length + 7} ${y - 7}`
        }
      />
      <text x={length / 2} y={above ? y - 15 : y + 46}>
        {label}
      </text>
    </g>
  )
}
