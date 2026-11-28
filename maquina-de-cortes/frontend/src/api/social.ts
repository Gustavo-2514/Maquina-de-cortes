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

export interface SocialAccounts {
  youtube: YouTubeAccount
}

export const socialKey = ['social', 'accounts'] as const

export const useSocialAccounts = () => useQuery({ queryKey: socialKey, queryFn: () => api<SocialAccounts>('/social/accounts') })

export function useSocialActions() {
  const qc = useQueryClient()
  const setYt = (youtube: YouTubeAccount) => qc.setQueryData<SocialAccounts>(socialKey, (old) => ({ ...old, youtube }))
  return {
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
