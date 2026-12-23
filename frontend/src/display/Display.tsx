import { useState } from 'react'
import { ClipPlayer } from './ClipPlayer'
import { finding, formatAge, formatCount, formatFrequency, formatMm, rigStatus } from './format'
import { GrowthChart } from './GrowthChart'
import { useKiosk, useMediaQuery, useScene, useShowcase } from './hooks'
import { Odometer } from './Odometer'
import type { Clip, Position, ShowcaseState } from './types'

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
  const [scene, choose] = useScene(positions, state.scenes, wide)
  // The narrow page shows everything below each other, so one position is always selected.
  const focused = positions.find((p) => p.id === scene) ?? (wide ? undefined : worst(positions))
  const corner = CORNERS.find((c) => c.side === focused?.side && c.spot === focused.spot)

  return (
    <main className="stage" data-focus={wide ? corner?.corner : undefined}>
      <div className="steel plate" />
      <div className="steel bar" />

      <header className="overview">
        {state.has_logo && <img src="/api/showcase/logo" alt="" />}
        <h1 style={fit(Math.max(...state.title.split(' ').map((w) => w.length), state.title.length / 2), 4)}>
          {state.title}
        </h1>
        <p style={fit(1.2 * `Probe ${state.specimen}`.length, 1.9)}>Probe {state.specimen}</p>
      </header>

      <Counter state={state} offline={offline} />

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
                  large={wide && p.id === scene}
                  selected={p.id === focused?.id}
                  onClick={() => choose(wide && p.id === scene ? null : p.id)}
                />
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
        return (
          p?.clip && (
            <div className="toe" data-corner={c.corner} data-cracked={p.clip.cracks.length > 0} key={c.corner}>
              <p className="overview">{finding(p.clip)}</p>
              <svg viewBox="0 0 100 24" aria-hidden>
                <path d="M0 8 11 10 17 7 28 11 37 9 44 13 56 10 66 13 74 11 86 13 100 12 86 15 74 13 66 16 56 13 44 17 37 14 28 16 17 13 11 16 0 15Z" />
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
          <Detail position={focused} key={focused.id} />
          <section className="chart">
            <GrowthChart positions={positions} focus={focused.id} />
          </section>
        </>
      )}
    </main>
  )
}

/** Big screen: font size in rem at which this many characters fit into the vertical arm. */
function fit(characters: number, max: number) {
  return { '--fit': `${Math.min(max, 56 / characters)}rem` } as React.CSSProperties
}

/** The position with the longest crack. */
function worst(positions: Position[]): Position | undefined {
  const score = ({ clip }: Position) =>
    clip ? (clip.longest_mm ?? 0) + (clip.cracks.length > 0 ? 1e-3 : 0) : -1
  return [...positions].sort((a, b) => score(b) - score(a))[0]
}

function Counter({ state, offline }: { state: ShowcaseState; offline: boolean }) {
  const { cycles } = state
  const progress = cycles?.target ? Math.min(1, cycles.count / cycles.target) : null
  const note = offline
    ? 'Verbindung unterbrochen, gezeigt wird der letzte Stand'
    : state.demo
      ? 'Demo mit erfundenen Messwerten'
      : cycles && !cycles.fresh
        ? `Zähler ohne Signal, Stand ${formatAge(cycles.age_s)}`
        : null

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
          <Odometer count={cycles.count} frequencyHz={cycles.frequency_hz} ageS={cycles.age_s} />
        ) : (
          <span className="odometer">{formatCount(state.clip_count)}</span>
        )}
        <p>{note}</p>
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
}

function Tile({ position, latest, onShown, large, selected, onClick }: TileProps) {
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

function Detail({ position }: { position: Position }) {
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
