<template>
  <div v-if="open" class="modal-backdrop" data-testid="evidence-console" @click.self="emit('update:open', false)">
    <section class="modal evidence-modal">
      <header class="evidence-head">
        <h3>预测证据复查文件</h3>
        <button class="btn ghost" type="button" @click="emit('update:open', false)">关闭</button>
      </header>

      <p v-if="errorMessage" class="error-text" data-testid="evidence-error">{{ errorMessage }}</p>

      <!-- 载入区：从审计导出或打开本地复查文件 -->
      <div v-if="!pack" class="evidence-load">
        <label class="btn" data-testid="pick-pack">
          打开复查文件（.review.json）
          <input type="file" accept=".json,application/json" hidden @change="onFilePicked" />
        </label>
        <span v-if="loading" class="hint">正在载入…</span>
      </div>

      <template v-else>
        <!-- 文件身份与同一次推断信息 -->
        <dl class="evidence-grid" data-testid="pack-summary">
          <dt>移交编号</dt><dd>{{ pack.handover_id }}</dd>
          <dt>审计编号</dt><dd>{{ pack.inference.audit_no }}</dd>
          <dt>预测编号</dt><dd>{{ pack.inference.prediction_no }}</dd>
          <dt>设备编号</dt><dd>{{ pack.inference.device_no }}</dd>
          <dt>模型版本</dt><dd>{{ pack.model.version }}（指纹 {{ pack.model.fingerprint }}）</dd>
          <dt>诊断时间</dt><dd>{{ pack.inference.diagnosed_at }}</dd>
        </dl>

        <div class="evidence-block">
          <h4>输入证据（复验依据）</h4>
          <p class="evidence-text">{{ pack.inference.input_evidence || '（文件未包含输入证据）' }}</p>
          <p v-if="!pack.inference.evidence_complete" class="error-text">
            该文件只拿到一部分证据，不能签收处置复核。
          </p>
        </div>

        <div class="evidence-cols">
          <div class="evidence-block" data-testid="original-classification">
            <h4>原分类（复验目标）</h4>
            <p>故障类别：<strong>{{ pack.inference.category }}</strong></p>
            <p>置信度：<strong>{{ pack.inference.confidence }}</strong></p>
          </div>
          <div class="evidence-block" data-testid="frozen-disposal">
            <h4>当时附带的人工处置（冻结版）</h4>
            <p>研判意见：{{ pack.disposal.review_opinion || '—' }}</p>
            <p>最终结论：<strong>{{ pack.disposal.final_conclusion || '—' }}</strong></p>
            <p>维修处置：{{ pack.disposal.repair_status || '—' }}</p>
          </div>
        </div>

        <!-- 校验结论 -->
        <div class="evidence-block">
          <h4>文件校验</h4>
          <ul class="check-list">
            <li v-for="check in verification?.checks ?? []" :key="check.name" :class="check.ok ? 'check-ok' : 'check-bad'">
              <span>{{ check.ok ? '✓' : '✕' }}</span>
              <div>
                <strong>{{ check.name }}</strong>
                <p>{{ check.detail }}</p>
              </div>
            </li>
          </ul>
        </div>

        <!-- 复验区：只跑分类器，不落库 -->
        <div class="evidence-block">
          <h4>复验（用文件实际包含的证据，运行不写入日常诊断）</h4>
          <button class="btn" type="button" data-testid="run-replay" :disabled="replaying" @click="runReplay">
            {{ replaying ? '复验中…' : '运行一次复验' }}
          </button>
          <div v-if="replay" class="replay-box" data-testid="replay-result">
            <p class="hint">{{ replay.source }}</p>
            <p>
              复验结果：<strong>{{ replay.category }}</strong>
              ，置信度 <strong>{{ replay.confidence }}</strong>
            </p>
            <p>文件所载原分类：{{ replay.recorded_category }}（{{ replay.recorded_confidence }}）</p>
            <p>人工处置（独立字段，复验不改写）：{{ replay.disposal_frozen || '—' }}</p>
          </div>
        </div>

        <!-- 签收区 -->
        <div class="evidence-block signoff-box" data-testid="signoff-box">
          <h4>处置复核签收</h4>
          <label class="signoff-field">
            <span>复查人</span>
            <input v-model="reviewer" data-testid="reviewer-input" placeholder="输入签收人" />
          </label>
          <div class="page-actions">
            <button
              class="btn primary"
              type="button"
              data-testid="submit-signoff"
              :disabled="!canSign || signing"
              @click="submitSignOff(false)"
            >
              {{ signing ? '提交中…' : '签收已核对的处置' }}
            </button>
            <button
              v-if="blockedByLateCorrection"
              class="btn"
              type="button"
              data-testid="force-signoff"
              :disabled="!reviewer.trim() || signing"
              @click="submitSignOff(true)"
            >
              仍按冻结版处置签收
            </button>
            <button
              v-if="blockedByLateCorrection"
              class="btn ghost"
              type="button"
              data-testid="trace-handover"
              @click="traceHandover"
            >
              查回移交关联的审计
            </button>
          </div>
          <p v-if="!verification?.ok" class="error-text">
            原材料已不能提交核对结论，请先补全或更换复查文件。
          </p>
        </div>

        <!-- 回执 / 追溯结果 -->
        <div v-if="receipt" class="evidence-block receipt-box" data-testid="signoff-receipt">
          <h4>审计回执</h4>
          <p>回执编号：{{ receipt['研判编号'] }}</p>
          <p>回执处置结论：<strong>{{ receipt['最终结论'] }}</strong></p>
          <p>关联移交：{{ receipt['移交编号'] }} ｜ 关联审计：{{ receipt['关联审计编号'] }}</p>
          <p class="hint">{{ receipt['附注'] }}</p>
        </div>
        <div v-if="trace" class="evidence-block receipt-box" data-testid="handover-trace">
          <h4>移交关联的诊断审计</h4>
          <p>审计编号：{{ trace.audit['审计编号'] }} ｜ 当前状态：{{ trace.audit['status'] }}</p>
          <p>模型版本：{{ trace.audit['模型版本'] }} ｜ 诊断时间：{{ trace.audit['诊断时间'] }}</p>
          <p>移交状态：{{ trace.handover['状态'] }} ｜ 导出时间：{{ trace.handover['导出时间'] }}</p>
        </div>
      </template>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import {
  downloadEvidence,
  exportEvidence,
  findHandover,
  openPack,
  signOffPack,
  replayPack,
  type EvidencePack,
  type ReplayResult,
  type SignOffOutcome,
  type VerificationReport,
} from '@/api/evidence'

const props = defineProps<{ open: boolean; auditId?: number | null }>()
const emit = defineEmits<{ (event: 'update:open', value: boolean): void }>()

const loading = ref(false)
const replaying = ref(false)
const signing = ref(false)
const errorMessage = ref('')
const pack = ref<EvidencePack | null>(null)
const verification = ref<VerificationReport | null>(null)
const replay = ref<ReplayResult | null>(null)
const reviewer = ref('')
const receipt = ref<SignOffOutcome['receipt'] | null>(null)
const trace = ref<Awaited<ReturnType<typeof findHandover>>['entry'] | null>(null)
const blockedByLateCorrection = ref(false)

const canSign = computed(
  () => !!pack.value && !!verification.value?.ok && !!reviewer.value.trim() && !signing.value,
)

watch(
  () => props.open,
  async (isOpen) => {
    if (!isOpen) return
    resetState()
    if (props.auditId != null) {
      await loadFromAudit(props.auditId)
    }
  },
)

function resetState() {
  loading.value = false
  replaying.value = false
  signing.value = false
  errorMessage.value = ''
  pack.value = null
  verification.value = null
  replay.value = null
  reviewer.value = ''
  receipt.value = null
  trace.value = null
  blockedByLateCorrection.value = false
}

async function loadFromAudit(auditId: number) {
  loading.value = true
  errorMessage.value = ''
  try {
    const result = await exportEvidence(auditId)
    if (!result.ok || !result.entry) throw new Error(result.message)
    await applyPack(result.entry)
    // 同时保存一份文件到本地，便于随案移交
    await downloadEvidence(auditId)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '复查文件导出失败'
  } finally {
    loading.value = false
  }
}

async function onFilePicked(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  loading.value = true
  errorMessage.value = ''
  try {
    const text = await file.text()
    const parsed = JSON.parse(text) as EvidencePack
    if (parsed.pack_type !== 'workbench-evidence-pack') {
      throw new Error('文件不是故障诊断台复查文件，拒绝打开')
    }
    await applyPack(parsed)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '复查文件解析失败'
  } finally {
    loading.value = false
    input.value = ''
  }
}

async function applyPack(nextPack: EvidencePack) {
  const result = await openPack(nextPack)
  pack.value = nextPack
  verification.value = result.entry?.verification ?? null
  replay.value = result.entry?.replay ?? null
  if (!result.ok) errorMessage.value = result.message
}

async function runReplay() {
  if (!pack.value) return
  replaying.value = true
  errorMessage.value = ''
  try {
    const result = await replayPack(pack.value)
    if (!result.ok || !result.entry) throw new Error(result.message)
    replay.value = result.entry.replay
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '复验失败'
  } finally {
    replaying.value = false
  }
}

async function submitSignOff(force: boolean) {
  if (!pack.value) return
  signing.value = true
  errorMessage.value = ''
  blockedByLateCorrection.value = false
  try {
    const result = await signOffPack(pack.value, reviewer.value.trim(), force)
    if (!result.ok || !result.entry) {
      // 迟到纠错：原材料已不能提交，但允许复查人查回审计或按冻结版处置签收
      if (force === false && result.message.includes('迟到')) {
        blockedByLateCorrection.value = true
      }
      throw new Error(result.message)
    }
    receipt.value = result.entry.receipt
    blockedByLateCorrection.value = false
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '签收失败'
  } finally {
    signing.value = false
  }
}

async function traceHandover() {
  if (!pack.value) return
  errorMessage.value = ''
  try {
    const result = await findHandover(pack.value.handover_id)
    if (!result.ok || !result.entry) throw new Error(result.message)
    trace.value = result.entry
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '审计追溯失败'
  }
}
</script>

<style scoped>
.evidence-modal { width: min(720px, 100%); }
.evidence-head { display: flex; justify-content: space-between; align-items: center; }
.evidence-load { display: flex; gap: 12px; align-items: center; padding: 12px 0; }
.hint { color: var(--muted); font-size: 12px; }
.evidence-grid {
  display: grid;
  grid-template-columns: 90px 1fr 90px 1fr;
  gap: 6px 10px;
  background: #fafbfc;
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  font-size: 13px;
  margin: 12px 0;
}
.evidence-grid dt { color: var(--muted); }
.evidence-grid dd { margin: 0; }
.evidence-block {
  border: 1px solid var(--border);
  border-radius: 8px;
  padding: 10px 12px;
  margin: 10px 0;
  background: #fff;
}
.evidence-block h4 { margin: 0 0 8px; font-size: 13px; }
.evidence-block p { margin: 4px 0; font-size: 13px; }
.evidence-text { white-space: pre-wrap; background: #f8fafc; padding: 8px; border-radius: 6px; }
.evidence-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
.check-list { list-style: none; padding: 0; margin: 0; display: flex; flex-direction: column; gap: 8px; }
.check-list li { display: flex; gap: 8px; font-size: 13px; }
.check-list li p { margin: 2px 0 0; color: var(--muted); }
.check-ok > span { color: #15803d; }
.check-bad > span { color: #b42318; }
.replay-box { margin-top: 8px; background: #f8fafc; border-radius: 6px; padding: 8px 10px; }
.signoff-field { display: flex; flex-direction: column; gap: 4px; margin-bottom: 10px; }
.signoff-field span { font-size: 12px; color: var(--muted); }
.signoff-field input { padding: 6px 10px; border: 1px solid var(--border); border-radius: 6px; }
.receipt-box { background: #f6fef9; }
</style>
