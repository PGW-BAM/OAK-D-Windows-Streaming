import { formatAge, formatCount, formatMm } from './format'
import { pastFinding, tempo } from './past'
import type { Moment } from './TimelapsePlayer'
import type { Position } from './types'

/** Texts next to the large video. */
export function Detail({ position }: { position: Position }) {
  const { label, clip } = position
  if (!clip) return null
  const count = clip.cracks.length
  const [value, meaning] = !clip.analysed
    ? ['Rohvideo', 'Die Auswertung dieser Aufnahme folgt noch.']
    : count === 0
      ? ['Kein Riss', 'an dieser Schweißnaht gefunden']
      : clip.longest_mm === null
        ? ['Riss gefunden', 'Seine Länge wurde nicht gemessen.']
        : [
            formatMm(clip.longest_mm),
            count === 1
              ? 'lang ist der Riss an dieser Schweißnaht'
              : `lang ist der längste von ${count} Rissen an dieser Schweißnaht`,
          ]
  return (
    <section className="detail" data-measured={clip.longest_mm !== null && count > 0}>
      <h2>{label}</h2>
      <p className="value">{value}</p>
      <p className="meaning">{meaning}</p>
      <p className="when">
        Aufgenommen {formatAge(clip.age_s)}
        {clip.load_cycles !== null && ` bei ${formatCount(clip.load_cycles)} Lastwechseln`}
      </p>
    </section>
  )
}

/** The same place while the time-lapse runs. */
export function PastDetail({ moment }: { moment: Moment }) {
  return (
    <section className="detail" data-past data-measured={!!moment.length_mm}>
      <h2>Zeitraffer</h2>
      <p className="value">{pastFinding(moment)}</p>
      <p className="meaning">So ist der Riss gewachsen: {tempo(moment)}</p>
    </section>
  )
}
