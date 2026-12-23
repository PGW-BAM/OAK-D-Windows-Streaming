import {
  ACESFilmicToneMapping,
  AdditiveBlending,
  BoxGeometry,
  BufferAttribute,
  BufferGeometry,
  CanvasTexture,
  CatmullRomCurve3,
  Color,
  ConeGeometry,
  CylinderGeometry,
  DirectionalLight,
  DoubleSide,
  EdgesGeometry,
  ExtrudeGeometry,
  Group,
  LineBasicMaterial,
  LineSegments,
  Matrix4,
  Mesh,
  MeshBasicMaterial,
  MeshStandardMaterial,
  Path,
  PerspectiveCamera,
  PMREMGenerator,
  RepeatWrapping,
  Scene,
  Shape,
  ShapeGeometry,
  SpotLight,
  SRGBColorSpace,
  TubeGeometry,
  Vector2,
  Vector3,
  WebGLRenderer,
  type Light,
  type Material,
  type Object3D,
} from 'three'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import { RoundedBoxGeometry } from 'three/examples/jsm/geometries/RoundedBoxGeometry.js'
import type { Model } from './types'

/**
 * The rig as a 3D model. Millimetres, origin in the middle of the specimen, x towards camera 1,
 * y across the specimen, z up: the same frame as the digital twin of the Pi project (src/sim),
 * where the sizes of the drives come from.
 *
 * Seen along y, the specimen is exactly the steel cross of the big screen. That is where every
 * visit to the model starts and ends.
 */

// The cross on the big screen in rem, see display.css. The plate is `plate_thickness` mm wide.
const PLATE = 28
const BAR = 15.75
const LEG = 5.5

// Drives and camera, from src/sim/view.py of the Pi project
const BODY = { width: 130, height: 75, depth: 38 }
const RING = { inner: 140, outer: 156.5, half: 61.5, thickness: 21 }
const GEAR = { tip: 118, root: 122.5, outer: 134, half: 78, pitch: 3, thickness: 16 }
const PINION = { at: 104, radius: 17 }
const ROLLERS = { at: 173.5, spread: 9, radius: 12 }
const RAIL_AT = 200
const FILLET_RADIUS = 200

const FRAME_MS = 1000 / 30
const SWING_S = 34 // once to the front welds, once to the back welds
const WAIT_S = 0.9 // until the cross on the page is back in its place, see --move in display.css
const ARRIVE_S = 3
const LEAVE_S = 1.8
const FOLLOW_S = 0.7 // the measured angle arrives once per second

export type Side = 1 | -1 // 1 = front (camera 1), -1 = back

export interface CameraInput {
  id: string
  side: Side
  tiltDeg: number
  recording: boolean
}

export interface CrackInput {
  id: string
  side: Side
  top: boolean
  lengthMm: number | null
  path: [number, number][] // 0..1 across the picture
}

/** Where a label belongs, in pixels, and how well its object can be seen (0..1). */
export type Placement = { x: number; y: number; opacity: number }

const rad = (deg: number) => (deg * Math.PI) / 180
const mix = (a: number, b: number, t: number) => a + (b - a) * t
const ease = (t: number) => (t < 0.5 ? 4 * t ** 3 : 1 - (2 - 2 * t) ** 3 / 2)
const clamp = (x: number, min: number, max: number) => Math.min(max, Math.max(min, x))

export class RigScene {
  /** `arrived`: 0 in the start view, 1 when the whole rig is in view. */
  onFrame: (labels: Map<string, Placement>, arrived: number) => void = () => {}
  /** Back in the start view after leave(). */
  onLeft: () => void = () => {}

  private readonly renderer: WebGLRenderer
  private readonly scene = new Scene()
  private readonly camera = new PerspectiveCamera(20, 1, 50, 20000)
  private readonly materials: ReturnType<typeof makeMaterials>
  private readonly heads = new Map<string, Head>()
  private readonly cracks = new Group()
  private readonly arrows: Mesh[] = []
  private readonly lights: { light: Light; intensity: number }[] = []
  private readonly model: Model
  private readonly barHalf: number
  private readonly toe: number // height of the upper weld toe

  private size = { width: 1, height: 1 }
  private sectionHeight = 60 // mm visible in the start view
  private room = { height: 900, shift: 0 }
  private loadHz = 0
  private request = 0
  private last = 0
  private clock = 0 // s since the last arrival
  private arrived = 0 // 0 = start view, 1 = the whole rig
  private leaving = false
  private calm = false
  private drag = 0 // degrees

  constructor(canvas: HTMLCanvasElement, model: Model) {
    this.model = model
    const scale = model.plate_thickness / PLATE // mm per rem
    this.barHalf = (BAR / 2) * scale
    this.toe = this.barHalf + LEG * scale

    this.renderer = new WebGLRenderer({ canvas, antialias: true })
    this.renderer.toneMapping = ACESFilmicToneMapping
    this.materials = makeMaterials(scale)
    this.scene.background = css('--ground')
    this.camera.up.set(0, 0, 1)

    const generator = new PMREMGenerator(this.renderer)
    const room = generator.fromScene(new RoomEnvironment(), 0.03).texture
    generator.dispose()
    this.scene.environment = room
    this.scene.environmentRotation.set(Math.PI / 2, 0, 0) // z is up here
    for (const shiny of [this.materials.steel, this.materials.bead, this.materials.glass]) {
      shiny.envMap = room // to dim it for these
      shiny.envMapRotation = this.scene.environmentRotation
    }

    this.addLights()
    this.scene.add(this.buildSpecimen(scale), this.buildMachine(), this.cracks)
  }

  // ---------------------- input ----------------------

  setCameras(cameras: CameraInput[]) {
    for (const { id, side, tiltDeg, recording } of cameras) {
      let head = this.heads.get(id)
      if (!head) {
        head = new Head(side, this.model, this.toe, this.materials)
        head.jumpTo(tiltDeg)
        this.heads.set(id, head)
        this.scene.add(head.root)
      }
      head.target = clamp(tiltDeg, -52, 52)
      head.recording = recording
    }
  }

  setCracks(cracks: CrackInput[]) {
    for (const old of [...this.cracks.children] as Mesh[]) {
      old.geometry.dispose()
      this.cracks.remove(old)
    }
    for (const crack of cracks) {
      const curve = this.crackCurve(crack)
      const line = new Mesh(new TubeGeometry(curve, 60, 1.3, 6), this.materials.crack)
      const glow = new Mesh(new TubeGeometry(curve, 60, 3.8, 8), this.materials.crackGlow)
      line.userData = crack
      this.cracks.add(line, glow)
    }
  }

  setLoad(hz: number) {
    this.loadHz = hz
  }

  /** `section`: height of the canvas in units of the plate width. `text`: part of the width
   * that belongs to the text on the left. */
  resize(width: number, height: number, section: number, text: number) {
    if (width === 0 || height === 0) return
    const pixels = Math.min(devicePixelRatio, Math.sqrt(4e6 / (width * height))) // for weak GPUs
    this.renderer.setPixelRatio(pixels)
    this.renderer.setSize(width, height, false)
    this.size = { width, height }
    this.sectionHeight = section * this.model.plate_thickness
    const free = (width * (1 - text)) / height
    this.room = { height: Math.max(1060, 1120 / free), shift: text / 2 }
    this.camera.aspect = width / height
  }

  /** Turn the model by hand, in pixels. */
  turn(dx: number) {
    this.drag = clamp(this.drag + (dx / this.size.width) * 180, -120, 120)
  }

  // ---------------------- running ----------------------

  enter(calm: boolean) {
    this.calm = calm
    this.leaving = false
    if (this.arrived === 0) this.clock = -WAIT_S
    if (!this.request) {
      this.last = performance.now()
      this.request = requestAnimationFrame(this.tick)
    }
  }

  leave() {
    this.leaving = true
  }

  stop() {
    cancelAnimationFrame(this.request)
    this.request = 0
  }

  dispose() {
    this.stop()
    this.renderer.dispose()
  }

  private readonly tick = (now: number) => {
    this.request = requestAnimationFrame(this.tick)
    if (now - this.last < FRAME_MS - 4) return
    const dt = Math.min(0.1, (now - this.last) / 1000)
    this.last = now
    this.clock += dt
    const way = this.leaving ? -dt / LEAVE_S : dt / ARRIVE_S
    if (this.calm) this.arrived = Number(!this.leaving)
    else if (this.clock > 0) this.arrived = clamp(this.arrived + way, 0, 1)
    this.drag *= Math.exp(-dt / 6)

    // Nothing but the cross belongs to the start view.
    const shown = clamp(this.arrived * 3 - 1, 0, 1)
    const bright = clamp(this.arrived * 2, 0, 1)
    this.scene.environmentIntensity = 0.42 * bright
    this.materials.steel.envMapIntensity = this.materials.bead.envMapIntensity = 0.26 * bright
    for (const { light, intensity } of this.lights) light.intensity = intensity * bright
    this.materials.edge.opacity = 0.75 * shown
    this.materials.crack.opacity = shown
    this.materials.crackGlow.opacity = 0.3 * shown
    for (const head of this.heads.values()) head.move(dt, now, shown)
    this.pull(now)
    this.look()
    this.renderer.render(this.scene, this.camera)
    this.onFrame(this.place(), this.arrived)
    if (this.leaving && this.arrived === 0) {
      this.drag = 0
      this.stop()
      this.onLeft()
    }
  }

  /** Seen from (azimuth, elevation) around the weld; azimuth 0 looks along the welds. */
  private look() {
    const t = ease(this.arrived)
    const phase = this.calm ? 0.25 : this.clock / SWING_S
    const azimuth = t * (rad(52) * Math.sin(2 * Math.PI * phase) + rad(this.drag))
    const elevation = t * rad(7 + 13 * Math.cos(2 * Math.PI * (phase - 0.18)))
    const height = Math.exp(mix(Math.log(this.sectionHeight), Math.log(this.room.height), t))
    this.camera.fov = mix(2, 24, t)
    const distance = height / 2 / Math.tan(rad(this.camera.fov) / 2)
    this.camera.position.set(
      distance * Math.cos(elevation) * Math.sin(azimuth),
      this.model.plate_width / 2 * (1 - t) + distance * Math.cos(elevation) * Math.cos(azimuth),
      distance * Math.sin(elevation),
    )
    this.camera.lookAt(0, 0, 0)
    const { width, height: h } = this.size
    this.camera.setViewOffset(width, h, -t * this.room.shift * width, 0, width, h)
  }

  /** The testing machine pulls: the arrows show it in slow motion. */
  private pull(now: number) {
    const load = this.loadHz > 0 ? 0.5 + 0.5 * Math.sin(now / 160) : 0
    this.arrows.forEach((arrow, i) => {
      arrow.visible = this.loadHz > 0
      arrow.position.z = (i === 0 ? 1 : -1) * (this.model.plate_length / 2 + 34 + 16 * load)
    })
    this.materials.arrow.opacity = 0.35 + 0.55 * load
  }

  private place(): Map<string, Placement> {
    const labels = new Map<string, Placement>()
    const eye = this.camera.position
    const shown = clamp((this.arrived - 0.75) * 4, 0, 1)
    const onScreen = (at: Vector3) => {
      const p = at.clone().project(this.camera)
      return { x: ((p.x + 1) / 2) * this.size.width, y: ((1 - p.y) / 2) * this.size.height }
    }
    const middle = onScreen(new Vector3()).x
    const gap = Math.max(18, 0.027 * this.size.height)
    for (const [id, head] of this.heads) {
      // Above a camera that looks down and below one that looks up, away from its drive
      const corners = head.corners().map(onScreen)
      const [xs, ys] = [corners.map((c) => c.x), corners.map((c) => c.y)]
      const [left, right] = [Math.min(...xs), Math.max(...xs)]
      labels.set(id, {
        x: (left + right) / 2 < middle ? mix(left, right, 0.75) : mix(left, right, 0.25),
        y: mix(Math.max(...ys) + gap, Math.min(...ys) - gap, head.above),
        opacity: shown * clamp(Math.abs(head.above - 0.5) * 4 - 1, 0, 1), // not in passing
      })
    }
    for (const { userData } of this.cracks.children) {
      if (!userData.id) continue
      const { id, side, top } = userData as CrackInput
      const { plate_thickness, plate_width } = this.model
      const facing = (side * eye.x) / Math.hypot(eye.x, eye.y)
      const at = new Vector3((side * plate_thickness) / 2, plate_width / 2, top ? this.toe : -this.toe)
      labels.set(id, { ...onScreen(at), opacity: shown * clamp((facing - 0.15) * 5, 0, 1) })
    }
    return labels
  }

  // ---------------------- building ----------------------

  private addLights() {
    const key = new DirectionalLight(0xfff4e6, 1.5)
    key.position.set(500, 900, 900)
    const rim = new DirectionalLight(0x9fd0e6, 1.1)
    rim.position.set(-700, -300, 500)
    this.lights.push({ light: key, intensity: 1.5 }, { light: rim, intensity: 1.1 })
    this.scene.add(key, rim)
    for (const side of [1, -1]) {
      const uv = new SpotLight(0x4a25ff, 7, 0, rad(13), 1, 0)
      uv.position.set(side * 430, 240, 260)
      this.lights.push({ light: uv, intensity: 7 })
      this.scene.add(uv, uv.target)
    }
  }

  /** The loaded plate, the two plates welded to it and the four welds. */
  private buildSpecimen(scale: number): Group {
    const { steel, cut, weldCut, bead, edge } = this.materials
    const { plate_thickness: t, plate_width, plate_length, grip_width, grip_length } = this.model
    const group = new Group()
    const [w, g, end] = [plate_width / 2, grip_width / 2, plate_length / 2]

    // Outline from the front: wide where it is clamped, narrow at the welds
    const radius = Math.max(FILLET_RADIUS, g - w)
    const fillet = Math.min(Math.sqrt(radius ** 2 - (radius - (g - w)) ** 2), end - grip_length)
    const corner: [number, number][] = []
    for (let i = 0; i <= 20; i++) {
      const z = (i / 20) * fillet
      const y = w + radius - Math.sqrt(radius ** 2 - z ** 2)
      corner.push([Math.min(g, y), end - grip_length - fillet + z])
    }
    corner.push([g, end])
    const outline = new Shape()
    const right = [...corner.map(([y, z]) => [y, -z]).reverse(), ...corner]
    const left = [...right].reverse().map(([y, z]) => [-y, z])
    ;[...right, ...left].forEach(([y, z], i) => (i ? outline.lineTo(y, z) : outline.moveTo(y, z)))
    const plate = extrude(outline, t, 'yz')
    group.add(new Mesh(plate, [steel, cut]), outlineOf(plate, edge))

    // As long as the bar of the cross reaches to the edge of the screen
    const reach = ((120 - PLATE) / 2) * scale + 9
    for (const side of [1, -1]) {
      const plateGeometry = new BoxGeometry(reach, plate_width, 2 * this.barHalf)
      cutUv(plateGeometry)
      const cross = new Mesh(plateGeometry, [steel, steel, cut, cut, steel, steel])
      cross.position.x = side * (t / 2 + reach / 2)
      const lines = outlineOf(plateGeometry, edge)
      lines.position.copy(cross.position)
      group.add(cross, lines)
      for (const up of [1, -1]) {
        const weld = new Group()
        weld.add(new Mesh(beadSurface(plate_width, LEG * scale), bead))
        for (const y of [w, -w]) {
          const cap = new Mesh(beadProfile(LEG * scale), weldCut)
          cap.rotation.x = Math.PI / 2
          cap.position.y = y * 1.0005
          weld.add(cap)
        }
        weld.position.set((side * t) / 2, 0, up * this.barHalf)
        weld.scale.set(side, 1, up)
        group.add(weld)
      }
    }
    return group
  }

  /** The grips of the testing machine and what pulls on them. */
  private buildMachine(): Group {
    const { machine, arrow } = this.materials
    const { plate_thickness: t, plate_length, grip_width, grip_length } = this.model
    const group = new Group()
    const middle = plate_length / 2 - grip_length / 2
    for (const up of [1, -1]) {
      for (const side of [1, -1]) {
        const jaw = new Mesh(new RoundedBoxGeometry(46, grip_width + 24, grip_length, 3, 5), machine)
        jaw.position.set(side * (t / 2 + 23), 0, up * middle)
        group.add(jaw)
      }
      const head = new Mesh(new CylinderGeometry(78, 78, 60, 48), machine)
      const rod = new Mesh(new CylinderGeometry(42, 42, 900, 48), machine)
      head.rotation.x = rod.rotation.x = Math.PI / 2
      head.position.z = up * (plate_length / 2 + 31)
      rod.position.z = up * (plate_length / 2 + 510)
      group.add(head, rod)

      const pointer = new Mesh(new ConeGeometry(15, 34, 32), arrow)
      const shaft = new Mesh(new CylinderGeometry(5, 5, 46, 20), arrow)
      shaft.position.y = -40
      pointer.add(shaft)
      pointer.rotation.x = (up * Math.PI) / 2
      pointer.position.set(0, 106, 0)
      this.arrows.push(pointer)
      group.add(pointer)
    }
    return group
  }

  /** The course of the crack in the picture, laid along the weld toe. */
  private crackCurve({ side, top, lengthMm, path }: CrackInput): CatmullRomCurve3 {
    const { plate_thickness, plate_width } = this.model
    let points = path.length > 1 ? path : ([[0.4, 0.5], [0.6, 0.5]] as [number, number][])
    if (points.length > 24) {
      points = Array.from({ length: 24 }, (_, i) => points[Math.round((i * (points.length - 1)) / 23)])
    }
    const xs = points.map(([x]) => x)
    const middle = (Math.min(...xs) + Math.max(...xs)) / 2
    const height = points.reduce((sum, [, y]) => sum + y, 0) / points.length
    const drawn = (Math.max(...xs) - Math.min(...xs)) * plate_width
    const stretch = lengthMm && drawn > 0 ? lengthMm / drawn : 1
    return new CatmullRomCurve3(
      points.map(([x, y]) => {
        const along = (middle - 0.5 + (x - middle) * stretch) * plate_width
        return new Vector3(
          side * (plate_thickness / 2 + 0.3),
          side * clamp(along, -plate_width / 2, plate_width / 2),
          (top ? 1 : -1) * this.toe + (height - y) * plate_width * 0.56 * stretch,
        )
      }),
    )
  }
}

/** One camera with its two drives: up and down on a rail, and around the weld on a ring. */
class Head {
  readonly root = new Group()
  target = 0
  recording = false
  private tilt = 0
  private speed = 0
  private glow = 0
  private readonly lift = new Group()
  private readonly swing = new Group()
  private readonly beam = new Group()
  private readonly beamMaterial: MeshBasicMaterial
  private readonly beamEdge: LineBasicMaterial
  private readonly lamp: MeshBasicMaterial
  private readonly toe: number
  private readonly reach: number // tilt axis to plate
  private readonly lens: number // lens behind the tilt axis

  constructor(side: Side, model: Model, toe: number, m: ReturnType<typeof makeMaterials>) {
    this.toe = toe
    this.lens = model.lens_to_pivot
    this.reach = model.working_distance - model.lens_to_pivot
    this.root.position.x = side * (model.plate_thickness / 2 + this.reach)
    if (side < 0) this.root.rotation.z = Math.PI // everything below is built for camera 1

    const travel = this.heightFor(-45) + 56
    const post = new Mesh(extrude(slottedProfile(), 2 * travel, 'xy'), m.frame)
    post.position.x = RAIL_AT + 44
    const rail = new Mesh(new BoxGeometry(10, 18, 2 * travel - 20), m.bright)
    rail.position.x = RAIL_AT + 20
    const screw = new Mesh(new CylinderGeometry(5, 5, 2 * travel, 16), m.bright)
    screw.rotation.x = Math.PI / 2
    screw.position.set(RAIL_AT + 14, -26, 0)
    const motor = new Mesh(new RoundedBoxGeometry(56, 56, 62, 3, 4), m.dark)
    motor.position.set(RAIL_AT + 22, -22, travel + 32)
    this.root.add(post, rail, screw, motor, this.lift)

    const ring = new Mesh(
      extrude(sector(RING.inner, RING.outer, RING.half), RING.thickness, 'xz', 0.8),
      m.bright,
    )
    const gear = new Mesh(extrude(toothedSector(), GEAR.thickness, 'xz'), m.frame)
    const arm = new Mesh(new RoundedBoxGeometry(50, 44, 26, 2, 3), m.frame)
    arm.position.x = RING.outer + 22
    const slide = new Mesh(new RoundedBoxGeometry(24, 62, 74, 2, 3), m.frame)
    slide.position.x = RAIL_AT + 8
    this.lift.add(ring, gear, arm, slide, this.swing)

    this.buildCarriage(m)
    this.lamp = new MeshBasicMaterial({ color: css('--ink'), toneMapped: false })
    this.buildCamera(m)

    this.beamMaterial = m.beam.clone()
    this.beamEdge = m.beamEdge.clone()
    const { solid, lines } = beamGeometry(model.plate_width)
    this.beam.add(new Mesh(solid, this.beamMaterial), new LineSegments(lines, this.beamEdge))
    this.beam.position.x = this.lens
    this.beam.renderOrder = 2
    this.swing.add(this.beam)
  }

  jumpTo(tilt: number) {
    this.tilt = this.target = tilt
  }

  move(dt: number, now: number, shown: number) {
    // Critically damped: smooth although the measured angle arrives in steps
    const omega = 2 / FOLLOW_S
    const x = omega * dt
    const decay = 1 / (1 + x + 0.48 * x * x + 0.235 * x ** 3)
    const change = this.tilt - this.target
    const temp = (this.speed + omega * change) * dt
    this.speed = (this.speed - omega * temp) * decay
    this.tilt = this.target + (change + temp) * decay

    this.lift.position.z = this.heightFor(this.tilt)
    this.swing.rotation.y = rad(this.tilt)
    this.beam.scale.x = this.lens + this.reach / Math.cos(rad(this.tilt))

    this.glow = mix(this.glow, Number(this.recording), 1 - Math.exp(-dt / 0.25))
    const pulse = 0.88 + 0.12 * Math.sin(now / 260)
    this.beamMaterial.opacity = shown * mix(0.2, 0.95 * pulse, this.glow)
    this.beamEdge.opacity = shown * mix(0.16, 0.9, this.glow)
    this.lamp.color.copy(css('--edge')).lerp(css('--ink'), this.glow)
  }

  /** 1 = above the weld and looks down, 0 = below and looks up. */
  get above(): number {
    return (1 + clamp(-this.tilt / 15, -1, 1)) / 2
  }

  /** The corners of the camera in the scene. */
  corners(): Vector3[] {
    return [0, 1, 2, 3, 4, 5, 6, 7].map((i) =>
      this.swing.localToWorld(
        new Vector3(
          this.lens + (i & 1 ? BODY.depth : 0),
          ((i & 2 ? 1 : -1) * BODY.width) / 2,
          ((i & 4 ? 1 : -1) * BODY.height) / 2,
        ),
      ),
    )
  }

  /** Height of the tilt axis at which the camera looks at the weld. Only the tilt is measured. */
  private heightFor(tilt: number): number {
    return this.toe * clamp(-tilt / 20, -1, 1) - this.reach * Math.tan(rad(tilt))
  }

  private buildCamera(m: ReturnType<typeof makeMaterials>) {
    const { width, height, depth } = BODY
    const camera = new Group()
    camera.position.x = this.lens
    const body = new Mesh(new RoundedBoxGeometry(depth, width, height, 4, 7), m.dark)
    body.position.x = depth / 2
    const front = new Mesh(new RoundedBoxGeometry(2, width - 12, height * 0.6, 3, 1), m.glass)
    front.position.x = -0.6
    camera.add(body, front)
    for (let i = -4; i <= 4; i++) {
      const fin = new Mesh(new BoxGeometry(9, 3, height - 12), m.dark)
      fin.position.set(depth + 3, i * 12, 0)
      camera.add(fin)
    }
    for (const [y, radius] of [[0, 10], [-38, 8], [38, 8]]) {
      const barrel = new Mesh(new CylinderGeometry(radius, radius, 5, 32), m.bright)
      const lens = new Mesh(new CylinderGeometry(radius * 0.72, radius * 0.72, 5.6, 32), m.lens)
      barrel.rotation.z = lens.rotation.z = Math.PI / 2
      barrel.position.set(-2.4, y, 0)
      lens.position.copy(barrel.position)
      camera.add(barrel, lens)
    }
    const lamp = new Mesh(new CylinderGeometry(2.6, 2.6, 3, 16), this.lamp)
    lamp.rotation.z = Math.PI / 2
    lamp.position.set(-1.2, 19, 14)
    camera.add(lamp)
    this.swing.add(camera)
  }

  /** Runs on the ring and carries the camera. */
  private buildCarriage(m: ReturnType<typeof makeMaterials>) {
    const inner = this.lens + BODY.depth + 6
    const outer = ROLLERS.at + 16
    const plate = new Mesh(new RoundedBoxGeometry(outer - inner, 9, 74, 2, 3), m.frame)
    plate.position.set((inner + outer) / 2, -24, 0)
    const bracket = new Mesh(new RoundedBoxGeometry(14, 40, 54, 2, 3), m.frame)
    bracket.position.set(inner + 5, -8, 0)
    const motor = new Mesh(new RoundedBoxGeometry(42, 44, 42, 3, 4), m.dark)
    motor.position.set(PINION.at, -51, 0)
    const pinion = new Mesh(new CylinderGeometry(PINION.radius, PINION.radius, 18, 16), m.bright)
    pinion.position.x = PINION.at
    this.swing.add(plate, bracket, motor, pinion)
    for (const spread of [ROLLERS.spread, -ROLLERS.spread]) {
      const roller = new Mesh(new CylinderGeometry(ROLLERS.radius, ROLLERS.radius, 24, 28), m.dark)
      roller.position.set(ROLLERS.at * Math.cos(rad(spread)), 0, ROLLERS.at * Math.sin(rad(spread)))
      this.swing.add(roller)
    }
  }
}

// ---------------------- shapes ----------------------

/** A flat outline made solid. `plane` says which axes the outline is drawn in. */
function extrude(
  outline: Shape,
  depth: number,
  plane: 'xy' | 'yz' | 'xz',
  bevel = 0,
): ExtrudeGeometry {
  const geometry = new ExtrudeGeometry(outline, {
    depth: depth - 2 * bevel,
    bevelEnabled: bevel > 0,
    bevelSize: bevel,
    bevelOffset: -bevel,
    bevelThickness: bevel,
    bevelSegments: 2,
  })
  geometry.translate(0, 0, -(depth - 2 * bevel) / 2)
  const [x, y, z] = [new Vector3(1, 0, 0), new Vector3(0, 1, 0), new Vector3(0, 0, 1)]
  if (plane === 'yz') geometry.applyMatrix4(new Matrix4().makeBasis(y, z, x))
  if (plane === 'xz') geometry.applyMatrix4(new Matrix4().makeBasis(x, z, y.negate()))
  return geometry
}

/** Aluminium profile, 40 mm wide, with a slot in each side. */
function slottedProfile(): Shape {
  const quarter = [[20, -20], [20, -4], [14, -4], [14, 4], [20, 4]]
  const points = [0, 1, 2, 3].flatMap((turns) =>
    quarter.map(([x, y]) => new Vector2(x, y).rotateAround(new Vector2(), (turns * Math.PI) / 2)),
  )
  return new Shape(points)
}

function sector(inner: number, outer: number, half: number): Shape {
  const shape = new Shape()
  shape.absarc(0, 0, outer, rad(-half), rad(half), false)
  shape.absarc(0, 0, inner, rad(half), rad(-half), true)
  return shape
}

/** Ring with teeth on the inside, for the pinion of the tilt drive. */
function toothedSector(): Shape {
  const { tip, root, outer, half, pitch } = GEAR
  const shape = new Shape()
  shape.absarc(0, 0, outer, rad(-half), rad(half), false)
  const at = (radius: number, deg: number) =>
    shape.lineTo(radius * Math.cos(rad(deg)), radius * Math.sin(rad(deg)))
  for (let deg = half; deg > -half; deg -= pitch) {
    at(root, deg)
    at(root, deg - 0.28 * pitch)
    at(tip, deg - 0.45 * pitch)
    at(tip, deg - 0.72 * pitch)
  }
  at(root, -half)
  return shape
}

/** Weld from the plate to the bar, as in the drawing: almost straight, slightly hollow. */
function beadProfile(leg: number): ShapeGeometry {
  const path = new Path()
  path.moveTo(0, leg)
  path.quadraticCurveTo(0.52 * leg, 0.52 * leg, leg, 0)
  return new ShapeGeometry(new Shape([...path.getPoints(8), new Vector2(0, 0)]))
}

/** Surface of the weld with the ripples that the welder left. */
function beadSurface(width: number, leg: number): BufferGeometry {
  const [along, across] = [300, 10]
  const positions: number[] = []
  const index: number[] = []
  for (let i = 0; i <= along; i++) {
    const y = (i / along - 0.5) * width
    for (let j = 0; j <= across; j++) {
      const u = j / across
      const wave = Math.sin((2 * Math.PI * (y + 9 * (u - 0.5) ** 2)) / 5) - 1
      const ripple = 0.15 * wave * Math.sin(Math.PI * u) // only valleys, the outline stays
      const a = 2 * u * (1 - u) * 0.52 * leg + u * u * leg // distance from the plate
      const b = (1 - u) ** 2 * leg + 2 * u * (1 - u) * 0.52 * leg // from the bar
      positions.push(a + ripple * 0.7, y, b + ripple * 0.7)
      if (i < along && j < across) {
        const k = i * (across + 1) + j
        index.push(k, k + 1, k + across + 1, k + 1, k + across + 2, k + across + 1)
      }
    }
  }
  const geometry = new BufferGeometry()
  geometry.setAttribute('position', new BufferAttribute(new Float32Array(positions), 3))
  geometry.setIndex(index)
  geometry.computeVertexNormals()
  return geometry
}

/** What a camera looks at: a pyramid of length 1 from the lens to the weld. */
function beamGeometry(width: number) {
  const [w, h] = [width * 0.485, width * 0.275] // inside of the plate edges
  const corners = [[w, h], [-w, h], [-w, -h], [w, -h]]
  const solid = new BufferGeometry()
  const positions: number[] = []
  const colors: number[] = []
  corners.forEach(([y, z], i) => {
    const [y2, z2] = corners[(i + 1) % 4]
    positions.push(0, 0, 0, -1, y, z, -1, y2, z2)
    for (const alpha of [0.5, 0.1, 0.1]) colors.push(0.62, 0.55, 1, alpha)
  })
  solid.setAttribute('position', new BufferAttribute(new Float32Array(positions), 3))
  solid.setAttribute('color', new BufferAttribute(new Float32Array(colors), 4))
  const lines = new BufferGeometry()
  const ends = corners.flatMap(([y, z], i) => {
    const [y2, z2] = corners[(i + 1) % 4]
    return [0, 0, 0, -1, y, z, -1, y, z, -1, y2, z2]
  })
  lines.setAttribute('position', new BufferAttribute(new Float32Array(ends), 3))
  return { solid, lines }
}

function outlineOf(geometry: BufferGeometry, material: Material): Object3D {
  return new LineSegments(new EdgesGeometry(geometry, 30), material)
}

/** Hatching of a box in mm, with the same scale and direction as on the plate. */
function cutUv(geometry: BoxGeometry) {
  const { position, uv } = geometry.attributes
  for (let i = 0; i < position.count; i++) uv.setXY(i, -position.getX(i), position.getZ(i))
}

// ---------------------- materials ----------------------

const colors = new Map<string, Color>()

function css(name: string): Color {
  let color = colors.get(name)
  if (!color) {
    color = new Color(getComputedStyle(document.documentElement).getPropertyValue(name).trim())
    colors.set(name, color)
  }
  return color
}

function makeMaterials(scale: number) {
  const flat = { toneMapped: false }
  const cut = new MeshBasicMaterial({ ...flat, map: hatching(scale) })
  const brushed = brushedSteel()
  return {
    steel: new MeshStandardMaterial({
      color: 0x9fb0b7, metalness: 0.72, roughness: 0.62, roughnessMap: brushed,
      bumpMap: brushed, bumpScale: 0.6,
    }),
    bead: new MeshStandardMaterial({ color: 0xb4c1c6, metalness: 0.6, roughness: 0.4, side: DoubleSide }),
    cut,
    weldCut: new MeshBasicMaterial({ ...flat, color: css('--weld'), side: DoubleSide }),
    edge: new LineBasicMaterial({ ...flat, color: css('--edge'), transparent: true, opacity: 0.75 }),
    machine: new MeshStandardMaterial({ color: 0x3a4f58, metalness: 0.45, roughness: 0.5 }),
    frame: new MeshStandardMaterial({ color: 0x8fa3ab, metalness: 0.7, roughness: 0.42 }),
    bright: new MeshStandardMaterial({ color: 0xd3dde0, metalness: 0.85, roughness: 0.28 }),
    dark: new MeshStandardMaterial({ color: 0x34444b, metalness: 0.55, roughness: 0.45 }),
    glass: new MeshStandardMaterial({
      color: 0x06090b, metalness: 0, roughness: 0.3, envMapIntensity: 0.25,
    }),
    lens: new MeshStandardMaterial({ color: 0x120c33, metalness: 0.4, roughness: 0.05 }),
    crack: new MeshBasicMaterial({ ...flat, color: css('--crack'), transparent: true }),
    crackGlow: new MeshBasicMaterial({
      ...flat, color: css('--crack'), transparent: true, depthWrite: false,
    }),
    arrow: new MeshBasicMaterial({ ...flat, color: css('--ink'), transparent: true }),
    beam: new MeshBasicMaterial({
      ...flat, vertexColors: true, transparent: true, depthWrite: false, side: DoubleSide,
      blending: AdditiveBlending,
    }),
    beamEdge: new LineBasicMaterial({ ...flat, color: 0xc9c2ff, transparent: true, depthWrite: false }),
  }
}

/** Fine grinding marks along the plate. One picture is 60 mm wide. */
function brushedSteel(): CanvasTexture {
  const [width, height] = [256, 64]
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  const draw = canvas.getContext('2d')!
  draw.fillStyle = '#b0b0b0'
  draw.fillRect(0, 0, width, height)
  for (let i = 0; i < 900; i++) {
    const light = Math.round(120 + 135 * Math.random())
    draw.fillStyle = `rgb(${light} ${light} ${light} / 0.35)`
    draw.fillRect(Math.random() * width, Math.random() * height - 10, 1, 8 + 40 * Math.random())
  }
  const texture = new CanvasTexture(canvas)
  texture.wrapS = texture.wrapT = RepeatWrapping
  texture.repeat.set(1 / 60, 1 / 240)
  texture.anisotropy = 8
  return texture
}

/** The same hatching as in display.css: lines of 0.12 rem every 0.9 rem, at 45 degrees. */
function hatching(scale: number): CanvasTexture {
  const size = 128
  const canvas = document.createElement('canvas')
  canvas.width = canvas.height = size
  const draw = canvas.getContext('2d')!
  draw.fillStyle = `#${css('--steel').getHexString()}`
  draw.fillRect(0, 0, size, size)
  draw.strokeStyle = `#${css('--hatch').getHexString()}`
  draw.lineWidth = (size / Math.SQRT2) * (0.12 / 0.9)
  for (const shift of [-size, 0, size]) {
    draw.moveTo(shift - 8, size + 8)
    draw.lineTo(shift + size + 8, -8)
  }
  draw.stroke()
  const texture = new CanvasTexture(canvas)
  texture.colorSpace = SRGBColorSpace
  texture.wrapS = texture.wrapT = RepeatWrapping
  const period = 0.9 * scale * Math.SQRT2 // mm
  texture.repeat.set(1 / period, 1 / period)
  texture.anisotropy = 8
  return texture
}
