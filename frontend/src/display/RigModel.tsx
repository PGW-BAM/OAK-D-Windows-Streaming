import { useEffect, useRef, useState } from 'react'
import { cameraName, counterNote, formatMm, rigStatus } from './format'
import { useMediaQuery, useOnScreen } from './hooks'
import { Odometer } from './Odometer'
import { RigScene, type Side } from './rigScene'
import type { ShowcaseState } from './types'

const PLATE_REM = 28 // width of the plate on the big screen, see display.css
const TEXT = 0.32 // part of the big screen that belongs to the text

interface Props {
  state: ShowcaseState
  offline: boolean
  wide: boolean
  active: boolean
  onClose: () => void
}

const sideOf = (side: 'front' | 'back'): Side => (side === 'front' ? 1 : -1)

/** The view behind the curtain: the rig as a 3D model whose cameras move like the real ones. */
export default function RigModel({ state, offline, wide, active, onClose }: Props) {
  const { cameras, positions, activity, cycles, model } = state
  const section = useRef<HTMLElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const rig = useRef<RigScene>(null)
  const pressedAt = useRef(0)
  const [failed, setFailed] = useState(false)
  const [visible, setVisible] = useState(false) // until it has flown back into the cross
  const calm = useMediaQuery('(prefers-reduced-motion: reduce)')
  const onScreen = useOnScreen(canvas)

  const cracks = positions.flatMap((p) =>
    (p.clip?.cracks ?? []).map((crack, i) => ({ ...crack, id: `${p.id} ${i}`, position: p })),
  )
  const crackKey = JSON.stringify(cracks.map((c) => [c.id, c.length_mm, c.path.length]))

  useEffect(() => {
    const element = canvas.current
    if (!element) return
    let scene: RigScene
    try {
      scene = new RigScene(element, model)
    } catch (error) {
      console.warn('No 3D model:', error)
      setFailed(true)
      return
    }
    rig.current = scene
    scene.onLeft = () => setVisible(false)
    scene.onFrame = (placements, arrived) => {
      section.current?.style.setProperty('--arrived', arrived.toFixed(3))
      for (const label of section.current?.querySelectorAll<HTMLElement>('.label') ?? []) {
        const at = placements.get(label.dataset.id!)
        label.style.opacity = String(at?.opacity ?? 0)
        if (at) label.style.transform = `translate(${at.x.toFixed(1)}px, ${at.y.toFixed(1)}px)`
      }
    }
    return () => {
      rig.current = null
      scene.dispose()
    }
    // The sizes never change while the page is open.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    const element = canvas.current
    if (!element) return
    const observer = new ResizeObserver(() => {
      const { clientWidth, clientHeight } = element
      const rem = parseFloat(getComputedStyle(document.documentElement).fontSize)
      rig.current?.resize(clientWidth, clientHeight, clientHeight / (PLATE_REM * rem), wide ? TEXT : 0)
    })
    observer.observe(element)
    return () => observer.disconnect()
  }, [wide])

  useEffect(() => {
    rig.current?.setCameras(
      cameras.map((c) => ({
        id: c.cam_id,
        side: sideOf(c.side),
        tiltDeg: c.tilt_deg,
        recording: activity.recording === c.cam_id,
      })),
    )
    rig.current?.setLoad(cycles?.frequency_hz ?? 0)
  })

  useEffect(() => {
    rig.current?.setCracks(
      cracks.map(({ id, position, length_mm, path }) => ({
        id,
        side: sideOf(position.side),
        top: position.spot === 'top',
        lengthMm: length_mm,
        // as the visitors see the video
        path: position.rotate_180 ? path.map(([x, y]): [number, number] => [1 - x, 1 - y]) : path,
      })),
    )
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [crackKey])

  if (active && !visible) setVisible(true)
  useEffect(() => {
    if (wide ? active : onScreen) rig.current?.enter(calm)
    else if (wide) rig.current?.leave()
    else rig.current?.stop()
  }, [wide, active, onScreen, calm])

  const live = cameras.some((c) => c.live)
  return (
    <section className="model" data-visible={visible} data-active={active} ref={section}>
      <div className="view" hidden={failed}>
        <canvas
          ref={canvas}
          onPointerDown={(e) => {
            e.currentTarget.setPointerCapture(e.pointerId)
            pressedAt.current = e.clientX
          }}
          onPointerMove={(e) => e.buttons > 0 && rig.current?.turn(-e.movementX)}
          onClick={(e) => wide && Math.abs(e.clientX - pressedAt.current) < 10 && onClose()}
        />
        {cameras.map((c) => (
          <p className="label" key={c.cam_id} data-id={c.cam_id}>
            <span>{cameraName(c.cam_id)}</span>
          </p>
        ))}
        {cracks.map((c) => (
          <p className="label" key={c.id} data-id={c.id} data-crack={c.position.spot}>
            <span>{c.length_mm === null ? 'Riss' : formatMm(c.length_mm)}</span>
          </p>
        ))}
      </div>
      <div className="words">
        <h2>Blick hinter den Vorhang</h2>
        <p>
          {failed
            ? 'Dieser Browser kann das 3D-Modell nicht darstellen.'
            : `Zwei Kameras suchen im UV-Licht nach Rissen. ${
                live
                  ? 'Das Modell bewegt sich mit den echten Kameras mit.'
                  : 'Das Modell zeigt, wie sie um die Probe fahren.'
              }`}
        </p>
        <p className="status">{rigStatus(activity)}</p>
        {cycles && (
          <div className="count">
            <Odometer count={cycles.count} frequencyHz={cycles.frequency_hz} ageS={cycles.age_s} />
            <p>Lastwechsel</p>
            <p className="note">{counterNote(state, offline)}</p>
          </div>
        )}
      </div>
    </section>
  )
}
