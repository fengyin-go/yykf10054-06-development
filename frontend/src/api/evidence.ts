/** 预测证据复查文件接口：导出、打开复验、签收与移交追溯。 */
import { request } from './client'
import type { ActionResult } from '@/data/types'

export type VerificationCheck = {
  name: string
  ok: boolean
  detail: string
}

export type ReplayResult = {
  source: string
  model_version: string
  input_evidence: string
  category: string
  confidence: number
  recorded_category: string
  recorded_confidence: number
  disposal_frozen: string
}

export type VerificationReport = {
  ok: boolean
  checks: VerificationCheck[]
  replay: ReplayResult
}

export type EvidencePack = {
  pack_type: string
  schema_version: number
  handover_id: string
  exported_at: string
  exported_by: string
  model: { version: string; fingerprint: string }
  inference: {
    audit_no: string
    prediction_no: string
    device_no: string
    input_evidence: string
    evidence_complete: boolean
    category: string
    confidence: number
    diagnosed_at: string
  }
  disposal: {
    review_no: string
    review_opinion: string
    final_conclusion: string
    repair_no: string
    repair_fault: string
    repair_status: string
    digest: string
    [field: string]: string | number | null
  }
  frozen_digest: string
  frozen: Record<string, unknown>
}

export type PackOpenResult = {
  pack: EvidencePack
  verification: VerificationReport
  replay: ReplayResult
}

export type SignOffOutcome = {
  receipt: Record<string, string | number | boolean>
  freshness: { fresh: boolean; reasons: string[]; handover_id: string }
  verification: VerificationReport
  frozen_disposal: EvidencePack['disposal']
}

async function postJson<T>(path: string, body: unknown): Promise<ActionResult & { entry: T | null }> {
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify(body),
  })
  return (await response.json()) as ActionResult & { entry: T | null }
}

/** 从已确认诊断审计导出复查文件，返回结构化 JSON。 */
export async function exportEvidence(auditId: number): Promise<ActionResult & { entry: EvidencePack | null }> {
  return postJson(`/api/evidence/audit/${auditId}/export`, {})
}

/** 导出并直接下载 .review.json 复查文件。 */
export async function downloadEvidence(auditId: number): Promise<void> {
  const response = await request(`/api/evidence/audit/${auditId}/export/download`, {
    method: 'POST',
  })
  if (!response.ok) {
    const payload = await response.json().catch(() => null)
    throw new Error(payload?.message ?? '复查文件导出失败')
  }
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `evidence-audit-${auditId}.review.json`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

/** 打开复查文件：完整性/一致性校验并附带一次只读复验。 */
export function openPack(pack: EvidencePack) {
  return postJson<PackOpenResult>('/api/evidence/open', { pack })
}

/** 用文件实际包含的证据再复验一次，不产生任何已确认预测。 */
export function replayPack(pack: EvidencePack) {
  return postJson<VerificationReport>('/api/evidence/replay', { pack })
}

/** 签收处置复核；force 用于迟到纠错后仍按冻结版处置签收。 */
export function signOffPack(pack: EvidencePack, reviewer: string, force = false) {
  return postJson<SignOffOutcome>('/api/evidence/signoff', { pack, reviewer, force })
}

/** 按移交编号查回关联的诊断审计记录。 */
export async function findHandover(handoverId: string) {
  const response = await request(`/api/evidence/handover/${encodeURIComponent(handoverId)}`)
  return (await response.json()) as ActionResult & {
    entry: { handover: Record<string, string>; audit: Record<string, unknown> } | null
  }
}
