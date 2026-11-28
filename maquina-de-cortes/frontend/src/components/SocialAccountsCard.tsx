import { AlertTriangle, ChevronDown, Copy, ExternalLink, Link2, Loader2, Save, Share2, Unlink2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { toast } from 'sonner'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Input, Textarea } from '@/components/ui/input'
import { useSocialAccounts, useSocialActions, type TikTokAccount, type YouTubeAccount } from '@/api/social'
import { cn } from '@/lib/utils'

const onError = (e: Error) => toast.error(e.message)

/** Volta do OAuth: ?social=youtube|tiktok&status=ok|error&channel=…&message=… */
function useOAuthReturn() {
  const [params, setParams] = useSearchParams()
  useEffect(() => {
    const net = params.get('social')
    if (net !== 'youtube' && net !== 'tiktok') return
    const label = net === 'youtube' ? 'YouTube' : 'TikTok'
    if (params.get('status') === 'ok') toast.success(`Conta conectada: ${params.get('channel') || label}`)
    else toast.error(params.get('message') || `Não foi possível conectar o ${label}`)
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

function CopyCode({ text }: { text: string }) {
  return (
    <span className="inline-flex max-w-full items-center gap-1.5">
      <code className="truncate rounded bg-muted px-1.5 py-0.5 select-all">{text}</code>
      <button
        aria-label="Copiar"
        className="shrink-0 hover:text-foreground"
        onClick={() => navigator.clipboard.writeText(text).then(() => toast.success('Copiado'))}
      >
        <Copy className="size-3.5" />
      </button>
    </span>
  )
}

function TikTokSteps({ redirectUri }: { redirectUri: string }) {
  return (
    <ol className="list-decimal space-y-1.5 pl-4 text-xs text-muted-foreground">
      <li>
        Entre no{' '}
        <a className="underline hover:text-foreground" href="https://developers.tiktok.com/apps" target="_blank" rel="noreferrer">
          TikTok for Developers
        </a>{' '}
        e crie um app (<b>Connect an app</b>). Plataforma: <b>Desktop</b>.
      </li>
      <li>
        Adicione os produtos <b>Login Kit</b> e <b>Content Posting API</b> (ligue o <b>Direct Post</b> se quiser postar
        direto) e os escopos <b>user.info.basic</b>, <b>video.upload</b> e <b>video.publish</b>.
      </li>
      <li>
        No Login Kit, cadastre exatamente este endereço de retorno:
        <div className="mt-1">
          <CopyCode text={redirectUri} />
        </div>
      </li>
      <li>
        Em <b>Sandbox</b>, crie um sandbox e adicione sua conta do TikTok como <b>usuário de teste</b> (ou envie o app
        para revisão).
      </li>
      <li>Copie o <b>Client key</b> e o <b>Client secret</b> do app (ou do sandbox) para os campos abaixo.</li>
    </ol>
  )
}

function TikTokCredentialsForm({ tt, onDone }: { tt: TikTokAccount; onDone?: () => void }) {
  const { saveTikTok } = useSocialActions()
  const [key, setKey] = useState(tt.client_key)
  const [secret, setSecret] = useState(tt.client_secret)
  const save = () =>
    saveTikTok.mutate(
      { client_key: key, client_secret: secret },
      { onSuccess: () => (toast.success('Credenciais salvas'), onDone?.()), onError },
    )
  return (
    <div className="space-y-3">
      <div className="grid gap-2 sm:grid-cols-2">
        <label className="block space-y-1">
          <span className="text-xs font-medium">Client key</span>
          <Input value={key} onChange={(e) => setKey(e.target.value)} className="font-mono text-xs" />
        </label>
        <label className="block space-y-1">
          <span className="text-xs font-medium">Client secret</span>
          <Input value={secret} onChange={(e) => setSecret(e.target.value)} className="font-mono text-xs" type="password" />
        </label>
      </div>
      <div className="flex justify-end gap-2">
        {onDone && (
          <Button size="sm" variant="ghost" onClick={onDone}>
            Cancelar
          </Button>
        )}
        <Button size="sm" variant="outline" disabled={saveTikTok.isPending} onClick={save}>
          {saveTikTok.isPending ? <Loader2 className="animate-spin" /> : <Save />} Salvar
        </Button>
      </div>
    </div>
  )
}

function TikTokSection({ tt }: { tt: TikTokAccount }) {
  const { connectTikTok, disconnectTikTok } = useSocialActions()
  const [editing, setEditing] = useState(false)
  const [help, setHelp] = useState(!tt.configured)
  const connect = () => connectTikTok.mutate(undefined, { onError })
  const disconnect = () =>
    window.confirm('Desconectar a conta do TikTok?') &&
    disconnectTikTok.mutate(undefined, { onSuccess: () => toast.success('Conta desconectada'), onError })
  const canDirect = tt.scopes.includes('video.publish')
  const canDraft = tt.scopes.includes('video.upload')

  return (
    <section className="space-y-3">
      <div className="flex items-center gap-2">
        <h3 className="text-sm font-medium">TikTok</h3>
        {tt.connected && !tt.expired && <Badge variant="success">Conectado</Badge>}
        {tt.expired && <Badge variant="destructive">Conexão expirada</Badge>}
      </div>

      {tt.connected ? (
        <div className="flex items-center gap-3 rounded-md border p-3">
          {tt.avatar_url ? (
            <img src={tt.avatar_url} alt="" className="size-9 rounded-full" referrerPolicy="no-referrer" />
          ) : (
            <div className="size-9 rounded-full bg-muted" />
          )}
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm font-medium">
              {tt.display_name || 'Conta do TikTok'}
              {tt.username && <span className="ml-1.5 font-normal text-muted-foreground">@{tt.username}</span>}
            </div>
            <div className="text-xs text-muted-foreground">
              {canDraft && canDirect ? 'Rascunho e postagem direta' : canDirect ? 'Só postagem direta' : 'Só rascunho'}
            </div>
          </div>
          {tt.expired && (
            <Button size="sm" disabled={connectTikTok.isPending} onClick={connect}>
              <Link2 /> Reconectar
            </Button>
          )}
          <Button size="sm" variant="ghost" disabled={disconnectTikTok.isPending} onClick={disconnect}>
            <Unlink2 /> Desconectar
          </Button>
        </div>
      ) : tt.configured && !editing ? (
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" disabled={connectTikTok.isPending} onClick={connect}>
            {connectTikTok.isPending ? <Loader2 className="animate-spin" /> : <Link2 />} Conectar conta
          </Button>
          <Button size="sm" variant="ghost" onClick={() => setEditing(true)}>
            Trocar credenciais
          </Button>
          <span className="font-mono text-[11px] text-muted-foreground">{tt.client_key.slice(0, 12)}…</span>
        </div>
      ) : (
        <TikTokCredentialsForm tt={tt} onDone={tt.configured ? () => setEditing(false) : undefined} />
      )}

      <p className="flex gap-2 text-xs text-muted-foreground">
        <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-warning" />
        <span>
          Sem a auditoria do TikTok, o <b>Rascunho</b> funciona normalmente (o vídeo chega nas notificações do app e você
          finaliza pelo celular). <b>Postar direto</b> só funciona com a conta <b>privada</b> e o post fica visível só para você.
        </span>
      </p>

      <button
        onClick={() => setHelp((h) => !h)}
        className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
      >
        Como criar o app no TikTok (uns 10 min) <ChevronDown className={cn('size-3.5 transition-transform', help && 'rotate-180')} />
      </button>
      {help && (
        <div className="rounded-md bg-muted/40 p-3">
          <TikTokSteps redirectUri={tt.redirect_uri} />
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
      <CardContent>
        {data ? (
          <div className="space-y-6 divide-y [&>*:not(:first-child)]:pt-6">
            <YouTubeSection yt={data.youtube} />
            <TikTokSection tt={data.tiktok} />
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">Carregando…</p>
        )}
      </CardContent>
    </Card>
  )
}
