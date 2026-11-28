import { describe, expect, it } from 'vitest'
import { parsePublish, publishPlatform } from './social'
import type { Clip, Job } from './types'

describe('publicação direta', () => {
  it('identifica a rede do job publish', () => {
    expect(publishPlatform({ params_json: '{"platform":"tiktok","mode":"inbox"}' } as Job)).toBe('tiktok')
    expect(publishPlatform({ params_json: '{"platform":"youtube"}' } as Job)).toBe('youtube')
    expect(publishPlatform({ params_json: 'quebrado' } as Job)).toBe('youtube')
    expect(publishPlatform({} as Job)).toBe('youtube')
  })

  it('lê o publish_json do corte com segurança', () => {
    const info = { tiktok: { publish_id: 'p', status: 'SEND_TO_USER_INBOX' } }
    expect(parsePublish({ publish_json: JSON.stringify(info) } as Clip).tiktok?.publish_id).toBe('p')
    expect(parsePublish({ publish_json: '' } as Clip)).toEqual({})
    expect(parsePublish({ publish_json: '{' } as Clip)).toEqual({})
  })
})
