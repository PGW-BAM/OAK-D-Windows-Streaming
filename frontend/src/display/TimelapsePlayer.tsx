import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { CrackOverlay } from './CrackOverlay'
import type { Frame, Timelapse, TimelapseData } from './types'

const HOLD_MS = 2500 // the last picture, which is the present state

/** Where a running time-lapse is right now. */
export interface Moment extends Frame {
  spanS: number // from the first to the last recording
  playedInS: number
  cyclesPerS: number // speed of the counter, 0 at the end
  grown: number // 0..1, how much of the present crack is there
}

interface Props {
  timelapse: Timelapse
  rotate180: boolean
  running: boolean // before that it only loads
  onMoment: (moment: Moment | null) => void
  onEnd?: () => void
}

/** Plays from the first recording until now, waits a moment and starts again. */
export function TimelapsePlayer({ timelapse, rotate180, running, onMoment, onEnd }: Props) {
  const [shown] = useState(timelapse) // a newer one must not interrupt this one
  const video = useRef<HTMLVideoElement>(null)
  const [data, setData] = useState<TimelapseData | null>(null)
  const [ratio, setRatio] = useState(16 / 9)
  const [index, setIndex] = useState(0)

  useEffect(() => {
    const request = new AbortController()
    fetch(shown.data_url, { signal: request.signal })
      .then((res) => (res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`))))
      .then(setData)
      .catch(() => {}) // then this scene ends without a time-lapse
    return () => request.abort()
  }, [shown])

  const show = useEffectEvent((next: number) => {
    if (!data) return
    const { frames, seconds } = data
    const [first, now, last] = [frames[0], frames[next], frames[frames.length - 1]]
    setIndex(next)
    onMoment({
      ...now,
      grown: last.length_mm ? (now.length_mm ?? 0) / last.length_mm : Number(now.cracks.length > 0),
      spanS: last.time - first.time,
      playedInS: seconds,
      cyclesPerS:
        next < frames.length - 1 ? ((last.load_cycles ?? 0) - (first.load_cycles ?? 0)) / seconds : 0,
    })
  })
  const end = useEffectEvent(() => onEnd?.())
  const clear = useEffectEvent(() => onMoment(null))

  useEffect(() => {
    const element = video.current
    if (!element || !data || !running) return
    const spacing = data.seconds / data.frames.length
    let request = 0
    let timer = 0
    const onFrame: VideoFrameRequestCallback = (_, { mediaTime }) => {
      show(Math.min(data.frames.length - 1, Math.round(mediaTime / spacing)))
      request = element.requestVideoFrameCallback(onFrame)
    }
    const play = () => {
      element.currentTime = 0
      element.play().catch(() => {}) // paused again before it could start
    }
    const onEnded = () => {
      show(data.frames.length - 1)
      timer = window.setTimeout(() => {
        end()
        play()
      }, HOLD_MS)
    }
    show(0)
    request = element.requestVideoFrameCallback(onFrame)
    element.addEventListener('ended', onEnded)
    play()
    return () => {
      element.cancelVideoFrameCallback(request)
      element.removeEventListener('ended', onEnded)
      clearTimeout(timer)
      element.pause()
      clear()
    }
  }, [running, data])

  useEffect(() => {
    const element = video.current
    return () => {
      element?.removeAttribute('src') // frees the decoder now
      element?.load()
    }
  }, [])

  return (
    <span className="clip timelapse" data-running={running && data !== null}>
      <span className="frame" data-visible style={{ '--ratio': ratio } as React.CSSProperties}>
        <video
          ref={video}
          src={shown.url}
          preload="auto"
          muted
          playsInline
          style={rotate180 ? { rotate: '180deg' } : undefined}
          onLoadedMetadata={({ currentTarget: v }) => setRatio(v.videoWidth / v.videoHeight)}
        />
        {data && (
          <CrackOverlay
            cracks={data.frames[index].cracks}
            ratio={ratio}
            rotate180={rotate180}
            view="timelapse"
          />
        )}
      </span>
    </span>
  )
}
