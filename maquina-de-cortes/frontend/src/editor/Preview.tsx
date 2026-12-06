import { useEffect, useMemo, useRef, useState } from 'react'
import { captionSpans, clipWords, spanAt } from '@/lib/captions'
import { assFontPx } from '@/lib/fonts'
import { OUT_H, OUT_W, singleCrop, splitBox } from '@/lib/crop'
import { TITLE_DEFAULTS, useEditor } from '@/stores/editor'
import { useEditorCtx, useVideoTime } from './context'
import { useLayoutAt, useTitleDefaultY } from './layout'

const PREVIEW_W = 324
const PREVIEW_H = (PREVIEW_W * OUT_H) / OUT_W // 576
const SCALE = PREVIEW_W / OUT_W
const SNAP = 0.015

function PreviewCanvas() {
  const { videoRef } = useEditorCtx()
  const start = useEditor((s) => s.draft?.start_s ?? 0)
  const layoutAt = useLayoutAt()
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const layoutRef = useRef(layoutAt)
  const startRef = useRef(start)
  useEffect(() => {
    layoutRef.current = layoutAt
    startRef.current = start
  })

  useEffect(() => {
    const canvas = canvasRef.current
    const ctx = canvas?.getContext('2d')
    if (!canvas || !ctx) return
    const dpr = Math.min(2, window.devicePixelRatio || 1)
    canvas.width = PREVIEW_W * dpr
    canvas.height = PREVIEW_H * dpr
    const W = canvas.width
    const H = canvas.height
    let raf = 0
    const draw = () => {
      raf = requestAnimationFrame(draw)
      const v = videoRef.current
      if (!v || v.readyState < 2 || !v.videoWidth) return
      const vw = v.videoWidth
      const vh = v.videoHeight
      const layout = layoutRef.current(v.currentTime - startRef.current)
      ctx.imageSmoothingQuality = 'high'
      if (layout === 'blur') {
        // fundo: vídeo ampliado e borrado; frente: vídeo inteiro centralizado
        const cover = Math.max(W / vw, H / vh)
        ctx.filter = 'blur(14px) brightness(0.92)'
        ctx.drawImage(v, (W - vw * cover) / 2, (H - vh * cover) / 2, vw * cover, vh * cover)
        ctx.filter = 'none'
        const fit = Math.min(W / vw, H / vh)
        ctx.drawImage(v, (W - vw * fit) / 2, (H - vh * fit) / 2, vw * fit, vh * fit)
        return
      }
      if (layout.kind === 'gameplay') {
        const { cam, game, top_ratio } = layout.g
        const topH = Math.round(H * top_ratio)
        if (cam) ctx.drawImage(v, cam[0] * vw, cam[1] * vh, cam[2] * vw, cam[3] * vh, 0, 0, W, topH)
        ctx.drawImage(v, game[0] * vw, game[1] * vh, game[2] * vw, game[3] * vh, 0, topH, W, H - topH)
        return
      }
      if (layout.kind === 'split') {
        for (const [k, [fx, fy]] of [layout.a, layout.b].entries()) {
          const r = splitBox(vw, vh, fx, fy)
          ctx.drawImage(v, r.x, r.y, r.w, r.h, 0, (k * H) / 2, W, H / 2)
        }
        return
      }
      const r = singleCrop(vw, vh, layout.cx)
      ctx.drawImage(v, r.x, r.y, r.w, r.h, 0, 0, W, H)
    }
    raf = requestAnimationFrame(draw)
    return () => cancelAnimationFrame(raf)
  }, [videoRef])

  return <canvas ref={canvasRef} style={{ width: PREVIEW_W, height: PREVIEW_H }} className="absolute inset-0" />
}

/** Título fixo: caixa arrastável no preview (mesmas unidades e alinhamento do .ass: \an5\pos). */
function TitleOverlay({ boxRef }: { boxRef: React.RefObject<HTMLDivElement | null> }) {
  const start = useEditor((s) => s.draft?.start_s ?? 0)
  const end = useEditor((s) => s.draft?.end_s ?? 0)
  const text = useEditor((s) => s.draft?.title_overlay ?? '')
  const until = useEditor((s) => s.draft?.title_until ?? null)
  const ts = useEditor((s) => s.draft?.title_style ?? {})
  const setDraft = useEditor((s) => s.set)
  const checkpoint = useEditor((s) => s.checkpoint)
  const defaultY = useTitleDefaultY()
  const [drag, setDrag] = useState<{ dx: number; dy: number } | null>(null)
  const t = useVideoTime(30) - start
  if (!text.trim()) return null

  const st = { ...TITLE_DEFAULTS, ...ts }
  const x = st.x
  const y = ts.y ?? defaultY
  const visible = t >= 0 && t <= end - start && (until === null || t < until)

  const toNorm = (e: React.PointerEvent) => {
    const r = boxRef.current!.getBoundingClientRect()
    return { nx: (e.clientX - r.left) / r.width, ny: (e.clientY - r.top) / r.height }
  }
  const onDown = (e: React.PointerEvent) => {
    e.preventDefault()
    e.currentTarget.setPointerCapture(e.pointerId)
    const { nx, ny } = toNorm(e)
    checkpoint()
    setDrag({ dx: nx - x, dy: ny - y })
  }
  const onMove = (e: React.PointerEvent) => {
    if (!drag) return
    const { nx, ny } = toNorm(e)
    let px = Math.min(0.95, Math.max(0.05, nx - drag.dx))
    let py = Math.min(0.97, Math.max(0.03, ny - drag.dy))
    if (Math.abs(px - 0.5) < SNAP) px = 0.5 // ímã: centro horizontal
    if (Math.abs(py - defaultY) < SNAP) py = defaultY // ímã: divisão webcam/jogo
    setDraft({ title_style: { ...ts, x: Math.round(px * 1000) / 1000, y: Math.round(py * 1000) / 1000 } }, 'gesture')
  }
  const onUp = () => setDrag(null)

  const hexA = (hex: string, a: number) =>
    `${hex}${Math.round(Math.min(1, Math.max(0, a)) * 255).toString(16).padStart(2, '0')}`

  return (
    <>
      {drag && (
        <>
          {x === 0.5 && <div className="absolute inset-y-0 left-1/2 w-[3px] -translate-x-1/2 bg-primary/70" />}
          {y === defaultY && (
            <div className="absolute inset-x-0 h-[3px] -translate-y-1/2 bg-primary/70" style={{ top: defaultY * OUT_H }} />
          )}
        </>
      )}
      <div
        className="absolute w-max max-w-[960px] text-center"
        style={{ left: x * OUT_W, top: y * OUT_H, transform: 'translate(-50%, -50%)' }}
      >
        <span
          onPointerDown={onDown}
          onPointerMove={onMove}
          onPointerUp={onUp}
          onPointerCancel={onUp}
          title="Arraste para mudar a posição do título"
          className={`pointer-events-auto cursor-move leading-tight select-none [box-decoration-break:clone] ${
            drag ? 'outline-[6px] outline-primary outline-dashed' : 'hover:outline-[6px] hover:outline-primary/60 hover:outline-dashed'
          }`}
          style={{
            fontFamily: 'Montserrat ExtraBold',
            fontSize: assFontPx('Montserrat ExtraBold', st.font_size),
            padding: `${st.padding * 0.55}px ${st.padding}px`,
            color: st.text_color,
            backgroundColor: hexA(st.bg_color, st.bg_opacity),
            opacity: visible || drag ? 1 : 0.35, // fora do tempo dele fica "fantasma", mas continua arrastável
            WebkitBoxDecorationBreak: 'clone',
          }}
        >
          {text.trim()}
        </span>
      </div>
    </>
  )
}

function CaptionOverlay({ boxRef }: { boxRef: React.RefObject<HTMLDivElement | null> }) {
  const { words, style } = useEditorCtx()
  const start = useEditor((s) => s.draft?.start_s ?? 0)
  const end = useEditor((s) => s.draft?.end_s ?? 0)
  const overrides = useEditor((s) => s.draft?.words)
  const t = useVideoTime(60) - start

  const spans = useMemo(
    () => captionSpans(clipWords(words, start, end, overrides ?? {}), style.words_per_line, style.animation, end - start),
    [words, start, end, overrides, style.words_per_line, style.animation],
  )
  const span = t >= 0 && t <= end - start ? spanAt(spans, t) : null

  const upper = (s: string) => (style.uppercase ? s.toLocaleUpperCase('pt-BR') : s)
  const strokeW = style.outline_px * 2 // o contorno do ASS fica todo do lado de fora; o stroke do CSS é centrado

  return (
    // camada lógica 1080×1920 escalada para o tamanho do preview (mesmas unidades do .ass)
    <div
      className="pointer-events-none absolute top-0 left-0 origin-top-left"
      style={{ width: OUT_W, height: OUT_H, transform: `scale(${SCALE})` }}
    >
      <TitleOverlay boxRef={boxRef} />
      {span && (
        <div
          className="absolute inset-x-0 text-center whitespace-nowrap"
          style={{
            top: style.position_y * OUT_H,
            transform: 'translateY(-50%)',
            fontFamily: style.font,
            fontSize: assFontPx(style.font, style.font_size),
            lineHeight: 1.2,
            color: style.primary_color,
            WebkitTextStroke: strokeW > 0 ? `${strokeW}px ${style.outline_color}` : undefined,
            paintOrder: 'stroke fill',
            textShadow: style.shadow_px > 0 ? `${style.shadow_px}px ${style.shadow_px}px 0 rgba(0,0,0,0.5)` : undefined,
          }}
        >
          {span.line.map((w, i) => {
            const cur = span.current
            const highlighted =
              cur !== null && style.animation !== 'none' && (style.animation === 'karaoke' ? i <= cur : i === cur)
            const pop = style.animation === 'pop' && i === cur
            return (
              <span key={pop ? `${i}-${span.s}` : i}>
                {i > 0 && ' '}
                <span
                  className={pop ? 'inline-block animate-[caption-pop_120ms_ease-out]' : undefined}
                  style={highlighted ? { color: style.highlight_color } : undefined}
                >
                  {upper(w)}
                </span>
              </span>
            )
          })}
        </div>
      )}
    </div>
  )
}

export function Preview() {
  const { track, trackStale } = useEditorCtx()
  const mode = useEditor((s) => s.draft?.reframe_mode)
  const boxRef = useRef<HTMLDivElement>(null)
  const waitingFaces = (mode === 'auto' || mode === 'split' || mode === 'speaker' || mode === 'gameplay') && track === null
  return (
    <div className="flex flex-col items-center gap-2">
      <div ref={boxRef} className="relative overflow-hidden rounded-xl bg-black ring-1 ring-border" style={{ width: PREVIEW_W, height: PREVIEW_H }}>
        <PreviewCanvas />
        <CaptionOverlay boxRef={boxRef} />
      </div>
      <p className="h-4 text-center text-[11px] text-muted-foreground">
        {waitingFaces
          ? 'Análise de rostos em andamento — mostrando o centro por enquanto'
          : trackStale && (mode === 'auto' || mode === 'split' || mode === 'speaker')
            ? 'Recalculando o enquadramento…'
            : 'Preview sem render · 1080×1920'}
      </p>
    </div>
  )
}
