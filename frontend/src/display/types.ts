/** Mirrors the API models in backend/showcase/display.py. */

export interface Crack {
  length_mm: number | null
  confidence: number | null
  path: [number, number][] // 0..1 across the recorded picture
}

export interface Clip {
  id: string
  url: string
  age_s: number
  load_cycles: number | null
  analysed: boolean
  cracks: Crack[]
  longest_mm: number | null
  cracks_drawn_in: boolean
}

export interface CurvePoint {
  time: number // seconds since the epoch
  load_cycles: number | null
  length_mm: number
}

export interface Position {
  id: string
  label: string
  cam_id: string
  side: 'front' | 'back'
  spot: 'top' | 'bottom'
  rotate_180: boolean
  clip: Clip | null
  curve: CurvePoint[]
}

export interface Cycles {
  count: number
  frequency_hz: number // 0 while the machine stands still
  fresh: boolean // false = counter offline, count is the last known one
  age_s: number
  target: number | null
}

export interface Activity {
  recording: string | null
  moving: string[]
  next_cycle_in_s: number | null
}

export interface ShowcaseState {
  demo: boolean
  title: string
  specimen: string
  intro: string
  has_logo: boolean
  cycles: Cycles | null
  positions: Position[]
  clip_count: number
  analysed_count: number
  activity: Activity
  scenes: { overview_s: number; focus_s: number }
}
