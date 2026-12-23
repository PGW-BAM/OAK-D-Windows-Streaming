import { formatMm, formatSpan } from './format'
import type { Moment } from './TimelapsePlayer'

/** What the time-lapse shows right now, in a word or two. */
export function pastFinding({ length_mm, cracks }: Moment): string {
  if (length_mm) return formatMm(length_mm)
  return cracks.length > 0 ? 'Riss gefunden' : 'Noch kein Riss'
}

/** "30 Stunden Versuch in 12 Sekunden" */
export const tempo = ({ spanS, playedInS }: Moment) =>
  `${formatSpan(spanS)} Versuch in ${Math.round(playedInS)}\u00a0Sekunden`
