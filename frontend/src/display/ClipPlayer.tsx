import { useEffect, useRef, useState } from 'react'
import { CrackOverlay } from './CrackOverlay'
import type { Clip } from './types'

const RETRY_MS = 3000

interface Props {
  clip: Clip
  rotate180: boolean
  large: boolean
  onShown: (clip: Clip) => void
}

/** Endless loop of the latest clip. A new one is loaded behind it and then faded in. */
export function ClipPlayer({ clip, rotate180, large, onShown }: Props) {
  const [shown, setShown] = useState<{ clip: Clip; previous: Clip | null } | null>(null)
  const incoming = shown?.clip.id === clip.id ? null : clip
  const previous = shown?.previous?.id === clip.id ? null : shown?.previous
  const layers = [previous, shown?.clip, incoming].filter((c) => c != null)

  return (
    <span className="clip">
      {layers.map((layer) => (
        <Layer
          key={layer.id}
          clip={layer.id === clip.id ? clip : layer} // its crack result may be newer
          rotate180={rotate180}
          large={large}
          visible={layer !== incoming}
          onReady={() => {
            setShown({ clip: layer, previous: shown?.clip ?? null })
            onShown(layer)
          }}
          onFadedIn={() => setShown({ clip: layer, previous: null })}
        />
      ))}
    </span>
  )
}

interface LayerProps extends Omit<Props, 'onShown'> {
  visible: boolean
  onReady: () => void
  onFadedIn: () => void
}

function Layer({ clip, rotate180, large, visible, onReady, onFadedIn }: LayerProps) {
  const video = useRef<HTMLVideoElement>(null)
  const [ratio, setRatio] = useState(16 / 9)

  useEffect(() => {
    const element = video.current
    if (!element) return
    let timer = 0
    const retry = () => {
      timer = window.setTimeout(() => element.load(), RETRY_MS)
    }
    element.addEventListener('error', retry)
    element.src = clip.url
    return () => {
      clearTimeout(timer)
      element.removeEventListener('error', retry)
      // Frees the decoder now. The display runs for weeks and removes thousands of videos.
      element.removeAttribute('src')
      element.load()
    }
  }, [clip.url])

  return (
    <span
      className="frame"
      style={{ '--ratio': ratio } as React.CSSProperties}
      data-visible={visible}
      onAnimationEnd={(event) => event.target === event.currentTarget && onFadedIn()}
    >
      <video
        ref={video}
        autoPlay
        loop
        muted
        playsInline
        style={rotate180 ? { rotate: '180deg' } : undefined}
        onLoadedMetadata={({ currentTarget: v }) => setRatio(v.videoWidth / v.videoHeight)}
        onCanPlay={visible ? undefined : onReady}
      />
      {visible && !clip.cracks_drawn_in && (
        <CrackOverlay
          key={String(large)} // drawn again for the large view
          cracks={clip.cracks}
          ratio={ratio}
          rotate180={rotate180}
          view={large ? 'large' : 'small'}
        />
      )}
    </span>
  )
}
