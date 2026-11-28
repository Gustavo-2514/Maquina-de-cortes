import { AlertTriangle, ChevronDown, Copy, ExternalLink, Link2, Loader2, Save, Share2, Unlink2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { toast } from 'sonner'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input, Textarea } from '@/components/ui/input'
import { useSocialAccounts, useSocialActions, type YouTubeAccount } from '@/api/social'
import { cn } from '@/lib/utils'

const onError = (e: Error) => toast.error(e.message)

/** Volta do Google (callback do OAuth): ?social=youtube&status=ok|error&channel=…&message=… */
function useOAuthReturn() {
  const [params, setParams] = useSearchParams()
  useEffect(() => {
    if (params.get('social') !== 'youtube') return
    if (params.get('status') === 'ok') toast.success(`Canal conectado: ${params.get('channel') || 'YouTube'}`)
    else toast.error(params.get('message') || 'Não foi possível conectar o YouTube')
    setParams({}, { replace: true })
  }, [params, setParams])
}

function SetupSteps() {
  return (
    <ol className="list-decimal space-y-1.5 pl-4 text-xs text-muted-foreground">
      <li>
        Abra o{' '}
        <a className="underline hover:text-foreground" href="https://console.cloud.google.com/projectcreate" target="_blank" rel="noreferrer">
          Google Cloud Console
        </a>{' '}
        e crie um projeto (grátis).
      </li>
      <li>
        Em <b>APIs e serviços → Biblioteca</b>, ative a <b>YouTube Data API v3</b>.
      </li>
      <li>
        Em <b>Google Auth Platform</b> (tela de consentimento), escolha o público <b>Externo</b>, preencha nome e e-mail e,
        em <b>Público-alvo</b>, clique em <b>Publicar app</b>. Assim a conexão não expira a cada 7 dias. O Google vai
        avisar que o app não foi verificado: na hora de conectar, clique em <i>Avançado → Acessar</i>.
      </li>
      <li>
        Em <b>Clientes → Criar cliente</b>, escolha o tipo <b>App para computador</b> e baixe o JSON.
      </li>
      <li>Cole o JSON abaixo (ou o Client ID e o Client secret) e clique em Salvar.</li>
    </ol>
  )
}

function CredentialsForm({ yt, onDone }: { yt: YouTubeAccount; onDone?: () => void }) {
  const { saveYouTube } = useSocialActions()
  const [json, setJson] = useState('')
  const [cid, setCid] = useState(yt.client_id)
  const [secret, setSecret] = useState(yt.client_secret)
  const save = () =>
    saveYouTube.mutate(json.trim() ? { client_json: json } : { client_id: cid, client_secret: secret }, {
      onSuccess: () => (setJson(''), toast.success('Credenciais salvas'), onDone?.()),
      onError,
    })
  return (
    <div className="space-y-3">
      <label className="block space-y-1">
        <span className="text-xs font-medium">JSON do cliente OAuth</span>
        <Textarea
          rows={3}
          value={json}
          onChange={(e) => setJson(e.target.value)}
          placeholder='{"installed": {"client_id": "…", "client_secret": "…"}}'
          className="font-mono text-xs"
        />
      </label>
      {!json.trim() && (
        <div className="grid gap-2 sm:grid-cols-2">
          <label className="block space-y-1">
            <span className="text-xs font-medium">ou Client ID</span>
            <Input value={cid} onChange={(e) => setCid(e.target.value)} className="font-mono text-xs" />
          </label>
          <label className="block space-y-1">
            <span className="text-xs font-medium">Client secret</span>
            <Input value={secret} onChange={(e) => setSecret(e.target.value)} className="font-mono text-xs" type="password" />
          </label>
        </div>
      )}
      <div className="flex justify-end gap-2">
        {onDone && (
          <Button size="sm" variant="ghost" onClick={onDone}>
            Cancelar
          </Button>
        )}
        <Button size="sm" variant="outline" disabled={saveYouTube.isPending} onClick={save}>
          {saveYouTube.isPending ? <Loader2 className="animate-spin" /> : <Save />} Salvar
        </Button>
      </div>
    </div>
  )
}

function YouTubeSection({ yt }: { yt: YouTubeAccount }) {
  const { connectYouTube, disconnectYouTube } = useSocialActions()
  const [editing, setEditing] = useState(false)
  const [help, setHelp] = useState(!yt.configured)
  const connect = () => connectYouTube.mutate(undefined, { onError })
  const disconnect = () =>
    window.confirm('Desconectar o canal? O app deixa de poder publicar até você conectar de novo.') &&
    disconnectYouTube.mutate(undefined, { onSuccess: () => toast.success('Canal desconectado'), onError })

  return (
    <section className="space-y-3">
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-medium">YouTube Shorts</h3>
        {yt.connected && !yt.expired && <Badge variant="success">Conectado</Badge>}
        {yt.expired && <Badge variant="destructive">Conexão expirada</Badge>}
      </div>

      {yt.connected ? (
        <div className="flex items-center gap-3 rounded-md border p-3">
          {yt.thumbnail ? (
            <img src={yt.thumbnail} alt="" className="size-9 rounded-full" referrerPolicy="no-referrer" />
          ) : (
            <div className="size-9 rounded-full bg-muted" />
          )}
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm font-medium">{yt.channel_title || 'Canal do YouTube'}</div>
            {yt.channel_id && (
              <a
                href={`https://studio.youtube.com/channel/${yt.channel_id}`}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
              >
                YouTube Studio <ExternalLink className="size-3" />
              </a>
            )}
          </div>
          {yt.expired && (
            <Button size="sm" disabled={connectYouTube.isPending} onClick={connect}>
              <Link2 /> Reconectar
            </Button>
          )}
          <Button size="sm" variant="ghost" disabled={disconnectYouTube.isPending} onClick={disconnect}>
            <Unlink2 /> Desconectar
          </Button>
        </div>
      ) : yt.configured && !editing ? (
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" disabled={connectYouTube.isPending} onClick={connect}>
            {connectYouTube.isPending ? <Loader2 className="animate-spin" /> : <Link2 />} Conectar canal
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setEditing(true)}>
            Trocar credenciais
          </Button>
          <span className="font-mono text-[11px] text-muted-foreground">{yt.client_id.slice(0, 18)}…</span>
        </div>
      ) : (
        <CredentialsForm yt={yt} onDone={yt.configured ? () => setEditing(false) : undefined} />
      )}

      <p className="flex gap-2 text-xs text-muted-foreground">
        <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" />
        <span>
          Enquanto o app do Google não passa pela auditoria do YouTube, todo vídeo enviado pela API fica <b>privado</b>.
          Depois do envio, mude para público no YouTube Studio. A cota grátis dá uns 6 envios por dia.
        </span>
      </p>

      <button
        onClick={() => setHelp((h) => !h)}
        className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
      >
        Como criar as credenciais (uns 5 min) <ChevronDown className={cn('size-3.5 transition-transform', help && 'rotate-180')} />
      </button>
      {help && (
        <div className="space-y-2 rounded-md bg-muted/40 p-3">
          <SetupSteps />
          <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
            Endereço de retorno (só precisa cadastrar se o cliente for do tipo Aplicativo da Web):
            <code className="truncate rounded bg-muted px-1.5 py-0.5">{yt.redirect_uri}</code>
            <button
              aria-label="Copiar endereço de retorno"
              className="hover:text-foreground"
              onClick={() => navigator.clipboard.writeText(yt.redirect_uri).then(() => toast.success('Copiado'))}
            >
              <Copy className="size-3.5" />
            </button>
          </div>
        </div>
      )}
    </section>
  )
}

export function SocialAccountsCard() {
  useOAuthReturn()
  const { data } = useSocialAccounts()
  return (
    <Card className="h-fit">
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <Share2 className="size-4" /> Redes sociais
        </CardTitle>
        <CardDescription>
          Conecte seus canais para publicar os cortes direto do app. As credenciais e o acesso ficam só neste computador
          (data/social.json).
        </CardDescription>
      </CardHeader>
      <CardContent>{data ? <YouTubeSection yt={data.youtube} /> : <p className="text-sm text-muted-foreground">Carregando…</p>}</CardContent>
    </Card>
  )
}
