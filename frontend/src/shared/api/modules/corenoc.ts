import { apiGet, apiPost } from '../client'

export const releaseLabels: Record<string, string> = {
  unpublished: '未发布', queued: '待发送', sending: '发送中', retry_wait: '等待重试',
  unknown: '结果待确认', succeeded: '目录登记成功', failed: '发布失败', paused: '已暂停', mixed: '多个发布状态',
}
export interface CorenocOptions {
  enabled: boolean; reason: string; model_key: string; model_name: string; model_type: string
  entry_name: string; trained_date: string; trained_time: string; training_time_source: string; ftp_path: string | null
  targets: Array<{ project_key: string; name: string; base_url: string; platforms: string[] }>
}
export interface ReleaseInput {
  targets: Array<{ project_key: string; platforms: string[] }>
  model_key: string; model_name: string; trained_date: string; trained_time: string; note: string
  ftp_path?: string | null
}
export interface CatalogItem {
  model_key: string; model_name: string; model_type: string; platform: string; entry_name: string
  md5: string; trained_date: string; trained_time: string; ftp_path?: string | null
}
export interface CatalogPayload { request_id: string; items: CatalogItem[] }
export interface ReleasePreview {
  preview_token: string; expires_at: string; package_name: string; package_sha256: string
  targets: Array<{ project_key: string; name: string; base_url: string; payload: CatalogPayload }>
}
export interface CorenocRelease {
  id: number; request_id: string; package_id: number; package_name: string; package_sha256: string
  target_key: string; target_name: string; base_url: string; status: string; attempt_count: number
  error_code: string | null; error_message: string | null; can_retry: boolean
  created_at: string; updated_at: string; next_attempt_at: string | null; payload: CatalogPayload
  confirmation: { note: string; source_ip: string; original_training_finished_at: string | null; confirmed_trained_date: string; confirmed_trained_time: string }
  response: { received_at: string; replayed: boolean; inserted_count: number; existing_count: number } | null
  attempts?: Array<{ attempt_number: number; started_at: string; finished_at: string | null; http_status: number | null; error_code: string | null; error_message: string | null }>
}
const prefix = (id: number) => `/mlops/weight-packages/${id}/corenoc`
export const corenocOptions = (id: number) => apiGet<CorenocOptions>(`${prefix(id)}/options`)
export const previewRelease = (id: number, input: ReleaseInput) => apiPost<ReleasePreview, ReleaseInput>(`${prefix(id)}/preview`, input)
export const confirmRelease = (id: number, preview_token: string) => apiPost<CorenocRelease[], { preview_token: string; confirmed: boolean }>(`${prefix(id)}/releases`, { preview_token, confirmed: true })
export const releaseHistory = (id: number) => apiGet<CorenocRelease[]>(`${prefix(id)}/releases`)
export const retryRelease = (id: number, releaseId: number) => apiPost<CorenocRelease>(`${prefix(id)}/releases/${releaseId}/retry`)
