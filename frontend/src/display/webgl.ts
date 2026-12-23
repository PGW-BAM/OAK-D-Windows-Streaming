let answer: boolean | undefined

/** Without a graphics card the processor would have to draw the 3D model, and that belongs to
 * the recording. The model is then left out, unless somebody asks for it. */
export function hasGraphicsCard(): boolean {
  if (answer === undefined) {
    const canvas = document.createElement('canvas')
    const gl = canvas.getContext('webgl2', { failIfMajorPerformanceCaveat: true })
    answer = gl !== null
    gl?.getExtension('WEBGL_lose_context')?.loseContext()
  }
  return answer
}
