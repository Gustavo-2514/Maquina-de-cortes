import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, post } from './client'
import { jobsKey, upsertJob } from './jobs'
import type { Clip, Job, Privacy, PublishInfo } from './types'

export interface YouTubeAccount {
  configured: boolean
  client_id: string
  client_secret: string // mascarado: "••••abcd"
  connected: boolean
  expired: boolean
  channel_id: string
  channel_title: string
  thumbnail: string
  connected_at: string | null
  redirect_uri: string
}

export interface TikTokAccount {
  configured: boolean
  client_key: string
  client_secret: string // mascarado
  connected: boolean
  expired: boolean
  display_name: string
  username: string
  avatar_url: string
  scopes: string[]
  connected_at: string | null
  redirect_uri: string
}

export interface SocialAccounts {
  youtube: YouTubeAccount
  tiktok: TikTokAccount
}

/** Opções atuais da conta para postar direto (consultadas ao abrir a tela de postar, como o TikTok exige). */
export interface CreatorInfo {
  creator_username: string
  creator_nickname: string
  creator_avatar_url: string
  privacy_level_options: string[]
  comment_disabled: boolean
  duet_disabled: boolean
  stitch_disabled: boolean
  max_video_post_duration_sec: number
  privacy_labels: Record<string, string>
}

export interface TikTokPublish {
  mode: 'inbox' | 'direct'
  privacy_level?: string
  caption?: string
  allow_comment?: boolean
  allow_duet?: boolean
  allow_stitch?: boolean
  brand_organic?: boolean
  brand_content?: boolean
}

export const socialKey = ['social', 'accounts'] as const

export const useSocialAccounts = () => useQuery({ queryKey: socialKey, queryFn: () => api<SocialAccounts>('/social/accounts') })

export function useSocialActions() {
  const qc = useQueryClient()
  const setYt = (youtube: YouTubeAccount) =>
    qc.setQueryData<SocialAccounts>(socialKey, (old) => (old ? { ...old, youtube } : old))
  const setTt = (tiktok: TikTokAccount) =>
    qc.setQueryData<SocialAccounts>(socialKey, (old) => (old ? { ...old, tiktok } : old))
  return {
    saveTikTok: useMutation({
      mutationFn: (body: { client_key: string; client_secret: string }) =>
        api<TikTokAccount>('/social/tiktok/credentials', { method: 'PUT', body: JSON.stringify(body) }),
      onSuccess: setTt,
    }),
    connectTikTok: useMutation({
      mutationFn: () => post<{ url: string }>('/social/tiktok/connect', { return_to: window.location.origin }),
      onSuccess: ({ url }) => window.location.assign(url),
    }),
    disconnectTikTok: useMutation({
      mutationFn: () => api<TikTokAccount>('/social/tiktok', { method: 'DELETE' }),
      onSuccess: setTt,
    }),
    saveYouTube: useMutation({
      mutationFn: (body: { client_id?: string; client_secret?: string; client_json?: string }) =>
        api<YouTubeAccount>('/social/youtube/credentials', { method: 'PUT', body: JSON.stringify(body) }),
      onSuccess: setYt,
    }),
    connectYouTube: useMutation({
      mutationFn: () => post<{ url: string }>('/social/youtube/connect', { return_to: window.location.origin }),
      onSuccess: ({ url }) => window.location.assign(url),
    }),
    disconnectYouTube: useMutation({
      mutationFn: () => api<YouTubeAccount>('/social/youtube', { method: 'DELETE' }),
      onSuccess: setYt,
    }),
  }
}

export const useCreatorInfo = (enabled: boolean) =>
  useQuery({
    queryKey: ['social', 'tiktok', 'creator-info'],
    queryFn: () => api<CreatorInfo>('/social/tiktok/creator-info'),
    enabled,
    retry: false,
    staleTime: 0,
    gcTime: 0,
  })

export function usePublishTikTok(projectId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, force, ...body }: TikTokPublish & { id: number; force?: boolean }) =>
      post<Job>(`/clips/${id}/publish`, { platform: 'tiktok', force: !!force, ...body }),
    onSuccess: (j) => {
      qc.setQueryData<Job[]>(jobsKey, (old) => upsertJob(old, j))
      qc.invalidateQueries({ queryKey: ['clips', projectId] })
    },
  })
}

export function useRefreshTikTok(projectId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (id: number) => post<Clip>(`/clips/${id}/publish/tiktok/refresh`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['clips', projectId] }),
  })
}

export const TIKTOK_STATUS_LABELS: Record<string, string> = {
  PROCESSING_UPLOAD: 'TikTok processando',
  PROCESSING_DOWNLOAD: 'TikTok processando',
  SEND_TO_USER_INBOX: 'Rascunho no app do TikTok',
  PUBLISH_COMPLETE: 'Postado',
  FAILED: 'Falhou',
}

export function usePublish() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, privacy, force }: { id: number; privacy: Privacy; force?: boolean }) =>
      post<Job>(`/clips/${id}/publish`, { platform: 'youtube', privacy, force: !!force }),
    onSuccess: (j) => qc.setQueryData<Job[]>(jobsKey, (old) => upsertJob(old, j)),
  })
}

export function parsePublish(c: Clip): PublishInfo {
  try {
    const p = JSON.parse(c.publish_json || '{}')
    return p && typeof p === 'object' ? p : {}
  } catch {
    return {}
  }
}

export const PRIVACY_LABELS: Record<Privacy, string> = { private: 'Privado', unlisted: 'Não listado', public: 'Público' }

export type PublishPlatform = 'youtube' | 'tiktok'

/** Jobs `publish` ativos e o último erro de cada rede, por corte. */
export interface PublishState {
  jobs: Partial<Record<PublishPlatform, Job>>
  errors: Partial<Record<PublishPlatform, string>>
}

export const NO_PUBLISH: PublishState = { jobs: {}, errors: {} }

export function publishPlatform(j: Job): PublishPlatform {
  try {
    return JSON.parse(j.params_json || '{}').platform === 'tiktok' ? 'tiktok' : 'youtube'
  } catch {
    return 'youtube'
  }
}
