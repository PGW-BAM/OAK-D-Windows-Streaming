import type { Activity, Clip, ShowcaseState } from './types'

const whole = new Intl.NumberFormat('de-DE', { maximumFractionDigits: 0 })
const tenths = new Intl.NumberFormat('de-DE', { minimumFractionDigits: 1, maximumFractionDigits: 1 })
const short = new Intl.NumberFormat('de-DE', { maximumFractionDigits: 2 })

export const formatCount = (n: number) => whole.format(n)
export const formatMm = (mm: number) => `${tenths.format(mm)}\u00a0mm`
export const formatFrequency = (hz: number) => short.format(hz >= 10 ? Math.round(hz) : hz)

/** 500000 -> "500.000", 1500000 -> "1,5 Mio." */
export const formatAxis = (n: number) =>
  n >= 1e6 ? `${short.format(n / 1e6)}\u00a0Mio.` : whole.format(n)

export function formatAge(seconds: number): string {
  if (seconds < 60) return 'gerade eben'
  if (seconds < 3600) return `vor ${Math.floor(seconds / 60)}\u00a0min`
  if (seconds < 2 * 86400) return `vor ${Math.floor(seconds / 3600)}\u00a0h`
  return `vor ${Math.floor(seconds / 86400)} Tagen`
}

/** 5400 -> "90 Minuten", 104400 -> "29 Stunden", 400000 -> "5 Tage" */
export function formatSpan(seconds: number): string {
  if (seconds < 2 * 3600) return `${Math.round(seconds / 60)}\u00a0Minuten`
  if (seconds < 2 * 86400) return `${Math.round(seconds / 3600)}\u00a0Stunden`
  return `${Math.round(seconds / 86400)}\u00a0Tage`
}

/** What visitors have to know about the number of load cycles, if there is anything. */
export function counterNote({ demo, cycles }: ShowcaseState, offline: boolean): string | null {
  if (offline) return 'Verbindung unterbrochen, gezeigt wird der letzte Stand'
  if (demo) return 'Demo mit erfundenen Messwerten'
  return cycles && !cycles.fresh ? `Zähler ohne Signal, Stand ${formatAge(cycles.age_s)}` : null
}

/** What the crack analysis says about a clip, in a word or two. */
export function finding(clip: Clip | null): string {
  if (!clip) return ''
  if (!clip.analysed) return 'Auswertung folgt'
  if (clip.cracks.length === 0) return 'kein Riss'
  return clip.longest_mm === null ? 'Riss' : formatMm(clip.longest_mm)
}

export const cameraName = (id: string) => `Kamera ${id.replace(/^cam/, '')}`

export function rigStatus({ recording, moving, next_cycle_in_s }: Activity): string | null {
  if (recording) return `${cameraName(recording)} nimmt gerade auf`
  if (moving.length > 0) {
    const names = moving.map(cameraName).join(' und ')
    return `${names} ${moving.length > 1 ? 'fahren' : 'fährt'} zur nächsten Naht`
  }
  if (next_cycle_in_s) {
    const seconds = Math.ceil(next_cycle_in_s)
    const rest = String(seconds % 60).padStart(2, '0')
    return `Nächste Aufnahme in ${Math.floor(seconds / 60)}:${rest}\u00a0min`
  }
  return null
}
