import { lazy, Suspense, useRef, useState } from 'react'
import { ClipPlayer } from './ClipPlayer'
import { Detail, PastDetail } from './Detail'
import {
  counterNote,
  finding,
  formatAge,
  formatCount,
  formatFrequency,
  rigStatus,
} from './format'
import { GrowthChart } from './GrowthChart'
import { useKiosk, useMediaQuery, useOnScreen, useScene, useShowcase, worst } from './hooks'
import { Odometer } from './Odometer'
import { pastFinding, tempo } from './past'
import { TimelapsePlayer, type Moment } from './TimelapsePlayer'
import type { Clip, Position, ShowcaseState } from './types'
import { hasGraphicsCard } from './webgl'

const RigModel = lazy(() => import('./RigModel')) // brings a large library

/** The screen is the cross section of the specimen: a steel cross, and in each of its four
 * corners the video of the weld that sits there. */
const CORNERS = [
  { corner: 'tl', side: 'front', spot: 'top' },
  { corner: 'tr', side: 'back', spot: 'top' },
  { corner: 'bl', side: 'front', spot: 'bottom' },
  { corner: 'br', side: 'back', spot: 'bottom' },
] as const

type Corner = (typeof CORNERS)[number]

const inCorner = (positions: Position[], { side, spot }: Corner) =>
  positions.filter((p) => p.side === side && p.spot === spot)

export function Display() {
  const { state, offline } = useShowcase()
  useKiosk()
  if (state) return <Stage key={state.specimen} state={state} offline={offline} />
  return (
    <p className="waiting">
      {offline ? 'Der Anzeige-Server antwortet nicht. Neuer Versuch läuft …' : 'Anzeige startet …'}
    </p>
  )
}

function Stage({ state, offline }: { state: ShowcaseState; offline: boolean }) {
  // While a new clip is loading, all texts still belong to the one on the screen.
  const [onScreen, setOnScreen] = useState<Record<string, Clip>>({})
  const positions = state.positions.map((p) => {
    const old = onScreen[p.id]
    return p.clip && old && old.id !== p.clip.id ? { ...p, clip: old } : p
  })
  const wide = useMediaQuery('(min-width: 1100px) and (min-aspect-ratio: 5/4)') // as in the CSS
  const { scene, choose, finish } = useScene(positions, state.scenes, {
    automatic: wide,
    withModel: hasGraphicsCard(),
  })
  // The narrow page shows everything below each other, so one position is always selected.
  const focused =
    positions.find((p) => 'id' in scene && p.id === scene.id) ?? (wide ? undefined : worst(positions))
  const corner = CORNERS.find((c) => c.side === focused?.side && c.spot === focused.spot)
  const [moment, setMoment] = useState<Moment | null>(null)
  const past = wide && scene.kind === 'timelapse' ? moment : null

  // Once shows the position in large, twice its time-lapse, and then all of them again
  const onTile = (p: Position) => {
    const large = wide && p === focused
    if (!large) choose({ kind: 'position', id: p.id })
    else if (scene.kind === 'position' && p.timelapse) choose({ kind: 'timelapse', id: p.id })
    else choose({ kind: 'overview' })
  }
  const onSteel = ({ target }: React.MouseEvent) => {
    if (wide && !(target as Element).closest('.tile, .chart, .model')) choose({ kind: 'model' })
  }

  return (
    <main className="stage" data-focus={wide ? corner?.corner : undefined} onClick={onSteel}>
      <div className="steel plate" />
      <div className="steel bar" />

      <header className="overview">
        {state.has_logo && <img src="/api/showcase/logo" alt="" />}
        <h1 style={fit(Math.max(...state.title.split(' ').map((w) => w.length), state.title.length / 2), 4)}>
          {state.title}
        </h1>
        <p style={fit(1.2 * `Probe ${state.specimen}`.length, 1.9)}>Probe {state.specimen}</p>
      </header>

      <Counter state={state} offline={offline} past={past} />

      {CORNERS.map((c) => {
        const here = inCorner(positions, c)
        return (
          <section className="quadrant" data-corner={c.corner} key={c.corner}>
            <div
              className="tiles"
              data-several={here.length > 1}
              style={{ '--columns': Math.ceil(Math.sqrt(here.length)) } as React.CSSProperties}
            >
              {here.map((p) => (
                <Tile
                  key={p.id}
                  position={p}
                  latest={state.positions.find(({ id }) => id === p.id)?.clip ?? null}
                  onShown={(clip) => setOnScreen((old) => ({ ...old, [p.id]: clip }))}
                  large={wide && p === focused}
                  selected={p === focused}
                  onClick={() => onTile(p)}
                >
                  {wide && p === focused && p.timelapse && (
                    <TimelapsePlayer
                      timelapse={p.timelapse}
                      rotate180={p.rotate_180}
                      running={scene.kind === 'timelapse'}
                      onMoment={setMoment}
                      onEnd={finish}
                    />
                  )}
                </Tile>
              ))}
            </div>
            <svg className="weld" viewBox="0 0 100 100" aria-hidden>
              <path d="M100 0Q48 48 0 100H100Z" />
            </svg>
          </section>
        )
      })}

      {CORNERS.map((c) => {
        const p = worst(inCorner(positions, c))
        const grown = past && c === corner ? past.grown : 1
        return (
          p?.clip && (
            <div className="toe" data-corner={c.corner} data-cracked={p.clip.cracks.length > 0} key={c.corner}>
              <p className="overview">{finding(p.clip)}</p>
              <svg viewBox="0 0 100 24" aria-hidden>
                <path transform={`scale(${grown} 1)`} d="M0 8 11 10 17 7 28 11 37 9 44 13 56 10 66 13 74 11 86 13 100 12 86 15 74 13 66 16 56 13 44 17 37 14 28 16 17 13 11 16 0 15Z" />
              </svg>
            </div>
          )
        )
      })}

      <div className="about overview">
        <p>{state.intro}</p>
        <p className="status">{rigStatus(state.activity)}</p>
      </div>

      {focused?.clip && (
        <>
          {past ? <PastDetail moment={past} /> : <Detail position={focused} key={focused.id} />}
          {!wide && focused.timelapse && (
            <Past position={focused} moment={moment} onMoment={setMoment} key={`${focused.id} past`} />
          )}
          <section className="chart">
            <GrowthChart positions={positions} focus={focused.id} moment={moment} />
          </section>
        </>
      )}

      <Suspense>
        <RigModel
          state={{ ...state, positions }}
          offline={offline}
          wide={wide}
          active={!wide || scene.kind === 'model'}
          onClose={() => choose({ kind: 'overview' })}
        />
      </Suspense>
    </main>
  )
}

/** Big screen: font size in rem at which this many characters fit into the vertical arm. */
function fit(characters: number, max: number) {
  return { '--fit': `${Math.min(max, 56 / characters)}rem` } as React.CSSProperties
}

interface CounterProps {
  state: ShowcaseState
  offline: boolean
  past: Moment | null // the counter runs along with the time-lapse and meets the present again
}

function Counter({ state, offline, past }: CounterProps) {
  const { cycles } = state
  const progress = cycles?.target ? Math.min(1, cycles.count / cycles.target) : null
  return (
    <>
      <div className="fact overview">
        <h2>{cycles ? 'Lastwechsel' : 'Aufnahmen'}</h2>
        <p>
          {!cycles
            ? 'dieser Probe sind bisher gespeichert'
            : cycles.frequency_hz > 0
              ? `${formatFrequency(cycles.frequency_hz)}-mal pro Sekunde wird die Probe belastet`
              : cycles.fresh
                ? 'Die Prüfmaschine steht gerade'
                : 'so oft wurde die Probe schon belastet'}
        </p>
      </div>
      <div className="counter">
        <h2 aria-hidden>{cycles ? 'Lastwechsel' : 'Aufnahmen'}</h2>
        {cycles ? (
          <Odometer
            {...(past?.cyclesPerS && past.load_cycles !== null
              ? { count: past.load_cycles, frequencyHz: past.cyclesPerS, ageS: 0 }
              : { count: cycles.count, frequencyHz: cycles.frequency_hz, ageS: cycles.age_s })}
          />
        ) : (
          <span className="odometer">{formatCount(state.clip_count)}</span>
        )}
        <p>{counterNote(state, offline)}</p>
      </div>
      <div className="fact overview">
        {cycles?.target && progress !== null ? (
          <>
            <h2>{Math.floor(progress * 100)} %</h2>
            <p>vom Ziel: {formatCount(cycles.target)} Lastwechsel</p>
            <meter value={progress} aria-hidden />
          </>
        ) : (
          <>
            <h2>{formatCount(state.analysed_count)}</h2>
            <p>Aufnahmen wurden schon auf Risse untersucht</p>
          </>
        )}
      </div>
    </>
  )
}

interface TileProps {
  position: Position
  latest: Clip | null
  onShown: (clip: Clip) => void
  large: boolean
  selected: boolean
  onClick: () => void
  children?: React.ReactNode // on top of the clip
}

function Tile({ position, latest, onShown, large, selected, onClick, children }: TileProps) {
  const { label, clip } = position
  return (
    <button type="button" className="tile" aria-pressed={selected} disabled={!clip} onClick={onClick}>
      <span className="picture">
        {latest && (
          <ClipPlayer
            clip={latest}
            rotate180={position.rotate_180}
            large={large}
            onShown={onShown}
          />
        )}
        {children}
      </span>
      <span className="caption">
        <b>{label}</b>
        <span>{clip ? formatAge(clip.age_s) : 'noch kein Video'}</span>
        <span className="length" data-cracked={!!clip?.cracks.length}>
          {finding(clip)}
        </span>
      </span>
    </button>
  )
}

interface PastProps {
  position: Position
  moment: Moment | null
  onMoment: (moment: Moment | null) => void
}

/** Time-lapse on the narrow page, where the counter at the top is out of sight. */
function Past({ position, moment, onMoment }: PastProps) {
  const box = useRef<HTMLElement>(null)
  const onScreen = useOnScreen(box)
  return (
    <section className="past" ref={box}>
      <h2>Zeitraffer</h2>
      <p>{moment && tempo(moment)}</p>
      <div className="picture">
        <TimelapsePlayer
          timelapse={position.timelapse!}
          rotate180={position.rotate_180}
          running={onScreen}
          onMoment={onMoment}
        />
      </div>
      <p className="caption">
        <b>{position.label}</b>
        {moment?.load_cycles != null && <span>{formatCount(moment.load_cycles)} Lastwechsel</span>}
        <span className="length" data-cracked={!!moment?.cracks.length}>
          {moment && pastFinding(moment)}
        </span>
      </p>
    </section>
  )
}
