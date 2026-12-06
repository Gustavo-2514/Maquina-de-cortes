import { gameplayBoxes, manualCx, trackAt, type FrameLayout } from '@/lib/crop'
import { TITLE_DEFAULT_Y, useEditor } from '@/stores/editor'
import { useEditorCtx } from './context'

export type LayoutAt = (t: number) => FrameLayout | 'blur'

/** Layout de cada frame (tempo relativo ao corte) conforme o rascunho — usado pelo preview e pela fonte. */
export function useLayoutAt(): LayoutAt {
  const { track, project } = useEditorCtx()
  const mode = useEditor((s) => s.draft?.reframe_mode ?? 'center')
  const keyframes = useEditor((s) => s.draft?.keyframes ?? [])
  const layout = useEditor((s) => s.draft?.layout ?? {})
  const liveX = useEditor((s) => s.liveX)
  const srcW = project.width || 16
  const srcH = project.height || 9
  return (t: number) => {
    if (mode === 'blur_fit') return 'blur'
    if (mode === 'manual') return { kind: 'single', cx: liveX ?? manualCx(keyframes, t) }
    if (mode === 'gameplay') {
      // recalculado aqui com os ajustes do rascunho → arrastar a webcam/jogo reflete na hora
      const g = gameplayBoxes(srcW, srcH, track?.gameplay?.cam_face, layout)
      return g.cam ? { kind: 'gameplay', g } : 'blur' // sem webcam: jogo inteiro com fundo borrado
    }
    if ((mode === 'auto' || mode === 'split' || mode === 'speaker') && track) return trackAt(track, t)
    return { kind: 'single', cx: 0.5 }
  }
}

/** Centro vertical padrão do título: na divisão webcam/jogo (igual a captions.title_default_y). */
export function useTitleDefaultY(): number {
  const layoutAt = useLayoutAt()
  const l = layoutAt(0)
  return l !== 'blur' && l.kind === 'gameplay' && l.g.cam ? l.g.top_ratio : TITLE_DEFAULT_Y
}
