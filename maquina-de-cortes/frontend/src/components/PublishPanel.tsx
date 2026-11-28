import { AlertTriangle, Ban, Check, ExternalLink, Inbox, Loader2, RefreshCw, Send, Upload } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Checkbox, NativeSelect, Progress, Textarea } from '@/components/ui/input'
import { clipFileUrl, parsePost, platformText } from '@/api/clips'
import { useJobActions } from '@/api/jobs'
import {
  parsePublish,
  PRIVACY_LABELS,
  TIKTOK_STATUS_LABELS,
  useCreatorInfo,
  usePublish,
  usePublishTikTok,
  useRefreshTikTok,
  useSocialAccounts,
  type PublishState,
  type TikTokAccount,
} from '@/api/social'
import type { Clip, Job, Privacy } from '@/api/types'
import { cn } from '@/lib/utils'

const onError = (e: Error) => toast.error(e.message)

export function JobLine({ job, waiting }: { job: Job; waiting: string }) {
  const { cancel } = useJobActions()
  return (
    <div className="flex items-center gap-3 text-xs">
      <Loader2 className="size-4 shrink-0 animate-spin text-primary" />
      <div className="min-w-0 flex-1">
        <div className="text-muted-foreground">{job.status === 'queued' ? waiting : job.message}</div>
        {job.status === 'running' && <Progress value={job.progress} className="mt-1" />}
      </div>
      <Button size="sm" variant="ghost" className="h-7" onClick={() => cancel.mutate(job.id)}>
        <Ban /> Cancelar
      </Button>
    </div>
  )
}

function ErrorLine({ text }: { text?: string }) {
  if (!text) return null
  return (
    <div className="flex items-start gap-2 text-xs text-destructive">
      <AlertTriangle className="mt-0.5 size-3.5 shrink-0" /> {text}
    </div>
  )
}

function Note({ children }: { children: React.ReactNode }) {
  return <p className="text-[11px] text-muted-foreground">{children}</p>
}

function ConnectHint({ label, expired }: { label: string; expired?: boolean }) {
  return (
    <p className="text-xs text-muted-foreground">
      {expired ? `A conexão com o ${label} expirou: ` : `${label}: `}
      <Link to="/configuracoes" className="underline hover:text-foreground">
        {expired ? 'reconecte' : 'conecte a conta'} em Configurações
      </Link>
      .
    </p>
  )
}

/** YouTube: MP4 final + textos da aba Shorts. */
function YouTubeRow({ c, job, error }: { c: Clip; job?: Job; error?: string }) {
  const { data } = useSocialAccounts()
  const publish = usePublish()
  const [privacy, setPrivacy] = useState<Privacy>('private')
  const yt = data?.youtube
  const info = parsePublish(c).youtube
  const stale = !!info && info.rendered_at !== c.rendered_at
  const send = (force = false) => publish.mutate({ id: c.id, privacy, force }, { onError })

  if (job) return <JobLine job={job} waiting="Na fila para enviar ao YouTube…" />
  if (!yt?.connected || yt.expired) return <ConnectHint label="YouTube" expired={yt?.expired} />
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2">
        <span className="w-16 shrink-0 text-xs font-medium">YouTube</span>
        {info ? (
          <div className="mr-auto flex min-w-0 items-center gap-1.5 text-xs">
            <Check className="size-3.5 shrink-0 text-success" />
            <span className="truncate">Enviado ({PRIVACY_LABELS[info.privacy] ?? info.privacy})</span>
            <a href={info.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-0.5 text-muted-foreground hover:text-foreground">
              Abrir <ExternalLink className="size-3" />
            </a>
          </div>
        ) : (
          <span className="mr-auto truncate text-xs text-muted-foreground">
            canal <b className="font-medium text-foreground">{yt.channel_title}</b>
          </span>
        )}
        {(!info || stale) && (
          <>
            <NativeSelect
              aria-label="Visibilidade no YouTube"
              value={privacy}
              onChange={(e) => setPrivacy(e.target.value as Privacy)}
              className="h-7 w-auto text-xs"
            >
              {(Object.keys(PRIVACY_LABELS) as Privacy[]).map((k) => (
                <option key={k} value={k}>
                  {PRIVACY_LABELS[k]}
                </option>
              ))}
            </NativeSelect>
            <Button
              size="sm"
              className="h-7"
              disabled={publish.isPending}
              onClick={() =>
                (!stale || window.confirm('Este corte já está no YouTube. Enviar a versão nova como outro vídeo?')) && send(stale)
              }
            >
              {publish.isPending ? <Loader2 className="animate-spin" /> : <Upload />} {stale ? 'Enviar versão nova' : 'Publicar'}
            </Button>
          </>
        )}
      </div>
      <ErrorLine text={error} />
      {info && stale && <Note>O MP4 mudou depois do envio ao YouTube.</Note>}
      {info?.privacy === 'private' && info.requested_privacy !== 'private' && (
        <Note>O YouTube deixa privado o que chega por apps sem auditoria: mude a visibilidade no YouTube Studio.</Note>
      )}
      {!info && privacy !== 'private' && (
        <Note>Sem a auditoria do app no Google, o YouTube pode travar o vídeo como privado mesmo assim.</Note>
      )}
    </div>
  )
}

/** TikTok: rascunho no inbox do app ou postagem direta (com as regras de UX do TikTok). */
function TikTokRow({ c, job, error }: { c: Clip; job?: Job; error?: string }) {
  const { data } = useSocialAccounts()
  const refresh = useRefreshTikTok(c.project_id)
  const [open, setOpen] = useState(false)
  const tt = data?.tiktok
  const info = parsePublish(c).tiktok
  const stale = !!info && info.rendered_at !== c.rendered_at
  const processing = info?.status?.startsWith('PROCESSING')

  if (job) return <JobLine job={job} waiting="Na fila para enviar ao TikTok…" />
  if (!tt?.connected || tt.expired) return <ConnectHint label="TikTok" expired={tt?.expired} />
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-2">
        <span className="w-16 shrink-0 text-xs font-medium">TikTok</span>
        {info ? (
          <div className="mr-auto flex min-w-0 items-center gap-1.5 text-xs">
            {processing ? (
              <Loader2 className="size-3.5 shrink-0 text-muted-foreground" />
            ) : info.status === 'FAILED' ? (
              <AlertTriangle className="size-3.5 shrink-0 text-destructive" />
            ) : (
              <Check className="size-3.5 shrink-0 text-success" />
            )}
            <span className="truncate">
              {info.mode === 'inbox' && info.status === 'SEND_TO_USER_INBOX'
                ? 'Rascunho no app do TikTok'
                : TIKTOK_STATUS_LABELS[info.status] ?? info.status}
            </span>
            {info.url && (
              <a href={info.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-0.5 text-muted-foreground hover:text-foreground">
                Abrir <ExternalLink className="size-3" />
              </a>
            )}
            {info.status !== 'FAILED' && !info.url && (
              <button
                aria-label="Atualizar status do TikTok"
                title="Atualizar status"
                className="text-muted-foreground hover:text-foreground"
                disabled={refresh.isPending}
                onClick={() => refresh.mutate(c.id, { onError })}
              >
                <RefreshCw className={cn('size-3.5', refresh.isPending && 'animate-spin')} />
              </button>
            )}
          </div>
        ) : (
          <span className="mr-auto truncate text-xs text-muted-foreground">
            conta <b className="font-medium text-foreground">{tt.display_name || (tt.username && `@${tt.username}`) || 'TikTok'}</b>
          </span>
        )}
        {(!info || stale || info.status === 'FAILED') && (
          <Button size="sm" className="h-7" onClick={() => setOpen(true)}>
            <Send /> {info ? 'Enviar de novo' : 'Enviar ao TikTok'}
          </Button>
        )}
      </div>
      <ErrorLine text={error || (info?.status === 'FAILED' ? info.error : undefined)} />
      {info?.mode === 'inbox' && info.status === 'SEND_TO_USER_INBOX' && !stale && (
        <Note>Abra as notificações do app do TikTok no celular para colocar a legenda e publicar.</Note>
      )}
      {info && stale && <Note>O MP4 mudou depois do envio ao TikTok.</Note>}
      {open && (
        <TikTokDialog c={c} tt={tt} force={!!info} onClose={() => setOpen(false)} />
      )}
    </div>
  )
}

const MUSIC_URL = 'https://www.tiktok.com/legal/page/global/music-usage-confirmation/en'
const BRANDED_URL = 'https://www.tiktok.com/legal/page/global/bc-policy/en'

function Interaction({ label, value, set, off }: { label: string; value: boolean; set: (v: boolean) => void; off?: boolean }) {
  return (
    <label className={cn('flex items-center gap-2 text-sm', off && 'opacity-50')}>
      <Checkbox checked={value && !off} disabled={off} onChange={(e) => set(e.target.checked)} />
      {label}
      {off && <span className="text-xs text-muted-foreground">(desativado na conta)</span>}
    </label>
  )
}

function TikTokDialog({ c, tt, force, onClose }: { c: Clip; tt: TikTokAccount; force: boolean; onClose: () => void }) {
  const canDirect = tt.scopes.includes('video.publish')
  const canDraft = tt.scopes.includes('video.upload')
  const [mode, setMode] = useState<'inbox' | 'direct'>(canDraft ? 'inbox' : 'direct')
  const [caption, setCaption] = useState(() => platformText(parsePost(c), 'tiktok'))
  const [privacy, setPrivacy] = useState('') // sem padrão: exigência do TikTok
  const [comment, setComment] = useState(false)
  const [duet, setDuet] = useState(false)
  const [stitch, setStitch] = useState(false)
  const [commercial, setCommercial] = useState(false)
  const [ownBrand, setOwnBrand] = useState(false)
  const [branded, setBranded] = useState(false)
  const creator = useCreatorInfo(mode === 'direct')
  const publish = usePublishTikTok(c.project_id)
  const ci = creator.data
  const duration = c.end_s - c.start_s
  const tooLong = !!ci?.max_video_post_duration_sec && duration > ci.max_video_post_duration_sec + 0.5
  const brandedPrivate = commercial && branded && privacy === 'SELF_ONLY'

  let blocker = ''
  if (mode === 'direct') {
    if (creator.isError) blocker = creator.error.message
    else if (!ci) blocker = 'Consultando a conta…'
    else if (tooLong) blocker = `O corte tem ${Math.round(duration)} s e esta conta só posta até ${ci.max_video_post_duration_sec} s.`
    else if (!privacy) blocker = 'Escolha quem pode ver o post.'
    else if (commercial && !ownBrand && !branded) blocker = 'Escolha o tipo de conteúdo comercial.'
    else if (brandedPrivate) blocker = 'Conteúdo de marca não pode ser "Só eu".'
    else if (caption.length > 2200) blocker = 'A legenda passa de 2200 caracteres.'
  }

  const send = () => {
    const body =
      mode === 'inbox'
        ? { mode }
        : {
            mode,
            caption,
            privacy_level: privacy,
            allow_comment: comment,
            allow_duet: duet,
            allow_stitch: stitch,
            brand_organic: commercial && ownBrand,
            brand_content: commercial && branded,
          }
    publish.mutate(
      { id: c.id, force, ...body },
      {
        onSuccess: () => {
          if (mode === 'inbox' && caption)
            navigator.clipboard.writeText(caption).then(
              () => toast.success('Enviando ao TikTok. A legenda foi copiada: cole no app ao finalizar.'),
              () => toast.success('Enviando ao TikTok'),
            )
          else toast.success('Enviando ao TikTok')
          onClose()
        },
        onError,
      },
    )
  }

  return (
    <Dialog open onClose={onClose} title="Enviar ao TikTok" className="max-w-2xl">
      <div className="flex flex-col gap-5 sm:flex-row">
        <video src={clipFileUrl(c.id)} controls preload="metadata" className="aspect-[9/16] w-40 shrink-0 self-start rounded-md bg-black" />
        <div className="min-w-0 flex-1 space-y-4">
          <div className="grid grid-cols-2 gap-2">
            {([
              ['inbox', 'Rascunho', 'Vai para as notificações do app. Você finaliza no celular (som, legenda, publicar).', canDraft],
              ['direct', 'Postar direto', 'Posta com a legenda e as opções daqui. Sem auditoria: só conta privada.', canDirect],
            ] as const).map(([k, label, desc, ok]) => (
              <button
                key={k}
                disabled={!ok}
                onClick={() => setMode(k)}
                className={cn(
                  'rounded-md border p-2.5 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-50',
                  mode === k ? 'border-foreground' : 'hover:border-foreground/40',
                )}
              >
                <div className="flex items-center gap-1.5 text-sm font-medium">
                  {k === 'inbox' ? <Inbox className="size-4" /> : <Send className="size-4" />} {label}
                </div>
                <div className="mt-1 text-xs text-muted-foreground">{ok ? desc : 'A conta não autorizou este modo.'}</div>
              </button>
            ))}
          </div>

          {mode === 'direct' && ci && (
            <div className="flex items-center gap-2 text-sm">
              {ci.creator_avatar_url && <img src={ci.creator_avatar_url} alt="" className="size-6 rounded-full" referrerPolicy="no-referrer" />}
              Postando como <b className="font-medium">{ci.creator_nickname}</b>
              {ci.creator_username && <span className="text-muted-foreground">@{ci.creator_username}</span>}
            </div>
          )}

          <label className="block space-y-1">
            <span className="flex justify-between text-xs font-medium">
              {mode === 'inbox' ? 'Legenda (vai para a área de transferência)' : 'Legenda'}
              <span className={cn('tabular-nums', caption.length > 2200 ? 'text-destructive' : 'text-muted-foreground')}>
                {caption.length}/2200
              </span>
            </span>
            <Textarea rows={3} value={caption} onChange={(e) => setCaption(e.target.value)} />
          </label>

          {mode === 'direct' && ci && (
            <>
              <label className="block space-y-1">
                <span className="text-xs font-medium">Quem pode ver</span>
                <NativeSelect value={privacy} onChange={(e) => setPrivacy(e.target.value)}>
                  <option value="" disabled>
                    Escolha…
                  </option>
                  {ci.privacy_level_options.map((k) => (
                    <option key={k} value={k} disabled={commercial && branded && k === 'SELF_ONLY'}>
                      {ci.privacy_labels[k] ?? k}
                    </option>
                  ))}
                </NativeSelect>
              </label>
              <div className="space-y-1.5">
                <span className="text-xs font-medium">Permitir</span>
                <Interaction label="Comentários" value={comment} set={setComment} off={ci.comment_disabled} />
                <Interaction label="Dueto" value={duet} set={setDuet} off={ci.duet_disabled} />
                <Interaction label="Stitch" value={stitch} set={setStitch} off={ci.stitch_disabled} />
              </div>
              <div className="space-y-1.5 rounded-md border p-2.5">
                <label className="flex items-center gap-2 text-sm">
                  <Checkbox checked={commercial} onChange={(e) => setCommercial(e.target.checked)} />
                  Divulgar conteúdo comercial
                </label>
                {commercial && (
                  <div className="space-y-1.5 pl-6">
                    <label className="flex items-center gap-2 text-sm">
                      <Checkbox checked={ownBrand} onChange={(e) => setOwnBrand(e.target.checked)} />
                      Sua marca <span className="text-xs text-muted-foreground">(rótulo "Conteúdo promocional")</span>
                    </label>
                    <label className="flex items-center gap-2 text-sm">
                      <Checkbox checked={branded} onChange={(e) => setBranded(e.target.checked)} />
                      Conteúdo de marca <span className="text-xs text-muted-foreground">(rótulo "Parceria paga")</span>
                    </label>
                  </div>
                )}
              </div>
            </>
          )}

          {mode === 'direct' && creator.isLoading && (
            <p className="flex items-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin" /> Consultando a conta no TikTok…
            </p>
          )}
          {blocker && !(mode === 'direct' && creator.isLoading) && <ErrorLine text={blocker} />}

          {mode === 'direct' && (
            <p className="text-xs text-muted-foreground">
              Ao postar, você concorda com a{' '}
              <a href={MUSIC_URL} target="_blank" rel="noreferrer" className="underline hover:text-foreground">
                Confirmação de Uso de Música
              </a>
              {commercial && branded && (
                <>
                  {' '}e a{' '}
                  <a href={BRANDED_URL} target="_blank" rel="noreferrer" className="underline hover:text-foreground">
                    Política de Conteúdo de Marca
                  </a>
                </>
              )}{' '}
              do TikTok. O post pode levar alguns minutos para aparecer no perfil.
            </p>
          )}

          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={onClose}>
              Cancelar
            </Button>
            <Button disabled={!!blocker || publish.isPending} onClick={send}>
              {publish.isPending ? <Loader2 className="animate-spin" /> : mode === 'inbox' ? <Inbox /> : <Send />}
              {mode === 'inbox' ? 'Enviar rascunho' : 'Postar'}
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  )
}

/** Publicação direta nas redes (fim do painel Postar). */
export function PublishBar({ c, state }: { c: Clip; state: PublishState }) {
  const rendered = c.status === 'rendered' && !!c.output_path
  return (
    <div className="mt-3 space-y-3 border-t pt-3">
      {!rendered ? (
        <p className="text-xs text-muted-foreground">Renderize o corte para publicar direto no YouTube e no TikTok.</p>
      ) : (
        <>
          <YouTubeRow c={c} job={state.jobs.youtube} error={state.errors.youtube} />
          <TikTokRow c={c} job={state.jobs.tiktok} error={state.errors.tiktok} />
        </>
      )}
    </div>
  )
}
