<template>
  <el-drawer v-model="visible" title="发布到 CORENOC" size="min(1020px, 100vw)" :close-on-click-modal="false" :close-on-press-escape="!busy" :show-close="!busy">
    <div v-if="item" v-loading="loading">
      <el-alert title="向所选项目登记权重目录，文件交付继续通过 FTP 等渠道完成。目录登记成功不代表设备已更新。" type="info" :closable="false" />
      <el-descriptions :column="1" border class="section">
        <el-descriptions-item label="来源权重包">{{ item.package_name }}</el-descriptions-item>
        <el-descriptions-item label="端侧平台 / 运行时">{{ item.platform }} / {{ item.runtime }}</el-descriptions-item>
        <el-descriptions-item label="FTP 状态">{{ item.ftp_uploaded ? '已上传' : '未上传' }}</el-descriptions-item>
      </el-descriptions>
      <el-tabs v-model="tab">
        <el-tab-pane label="人工确认发布" name="publish">
          <template v-if="options">
            <el-alert v-if="!options.enabled" title="CORENOC 发布未启用，请配置 corenoc.yaml 和令牌后重启后端。" type="warning" :closable="false" />
            <el-alert v-else-if="options.reason || !options.targets.length" :title="options.reason || '没有适用于此权重包的目标项目，请检查 CORENOC 项目平台配置。'" type="warning" :closable="false" />
            <el-form label-position="top" class="section" :disabled="busy || !options.enabled || !!options.reason">
              <el-form-item label="目标项目与设备平台（只选择已验证适用的平台）">
                <div class="target-list">
                  <div v-for="target in options.targets" :key="target.project_key" class="target">
                    <strong>{{ target.name }}</strong> <span class="muted">{{ target.base_url }}</span>
                    <el-checkbox-group v-model="selected[target.project_key]">
                      <el-checkbox v-for="platform in target.platforms" :key="platform" :value="platform">{{ platform }}</el-checkbox>
                    </el-checkbox-group>
                  </div>
                </div>
              </el-form-item>
              <div class="form-grid">
                <el-form-item label="稳定模型标识"><el-input v-model="form.model_key" maxlength="80" placeholder="小写字母、数字、下划线或连字符" /></el-form-item>
                <el-form-item label="模型中文名称"><el-input v-model="form.model_name" maxlength="100" /></el-form-item>
                <el-form-item label="模型类型"><el-input :model-value="options.model_type" readonly /></el-form-item>
                <el-form-item label="设备实际入口名"><el-input :model-value="options.entry_name" readonly /></el-form-item>
                <el-form-item label="实际训练日期（北京时间）"><el-date-picker v-model="form.trained_date" type="date" value-format="YYYY-MM-DD" placeholder="YYYY-MM-DD" /></el-form-item>
                <el-form-item label="实际训练时间（北京时间，精确到秒）"><el-time-picker v-model="form.trained_time" value-format="HH:mm:ss" format="HH:mm:ss" placeholder="HH:mm:ss" /></el-form-item>
              </div>
              <el-form-item label="FTP 发布路径（可选）">
                <el-input v-model="form.ftp_path" maxlength="1024" clearable placeholder="例如 /models/weights/model.weights，只填写路径" />
                <div class="muted">默认取已上传权重包的 FTP 路径，可改填实际发布文件路径。留空保留 CORENOC 已登记的路径；已登记的非空路径不能修改。</div>
              </el-form-item>
              <el-alert :title="options.training_time_source" type="warning" :closable="false" />
              <el-form-item label="确认备注 / 时间修正说明" class="section"><el-input v-model="form.note" type="textarea" maxlength="1000" show-word-limit /></el-form-item>
              <el-button :loading="busy" :disabled="!canPreview" @click="preview">校验并预览发布内容</el-button>
            </el-form>
            <template v-if="draft">
              <el-descriptions title="待确认内容" :column="1" border class="section">
                <el-descriptions-item label="包 SHA256"><code>{{ draft.package_sha256 }}</code></el-descriptions-item>
                <el-descriptions-item label="预览有效期至">{{ formatTime(draft.expires_at) }}</el-descriptions-item>
              </el-descriptions>
              <div v-for="target in draft.targets" :key="target.project_key" class="section">
                <strong>{{ target.name }}</strong> · {{ target.base_url }}
                <div class="muted">请求 ID：{{ target.payload.request_id }}</div>
                <el-table :data="target.payload.items" border class="section">
                  <el-table-column prop="model_key" label="模型标识" min-width="160" />
                  <el-table-column prop="platform" label="设备平台" min-width="150" />
                  <el-table-column prop="entry_name" label="实际入口" min-width="160" />
                  <el-table-column prop="md5" label="包内权重 MD5" min-width="285" />
                  <el-table-column label="FTP 发布路径" min-width="260"><template #default="{ row }">{{ row.ftp_path || '未填写（保留已登记路径）' }}</template></el-table-column>
                  <el-table-column label="实际训练时间（北京时间）" min-width="200"><template #default="{ row }">{{ row.trained_date }} {{ row.trained_time }}</template></el-table-column>
                </el-table>
              </div>
              <el-checkbox v-model="confirmed" :disabled="busy" class="section">我已核对目标项目、平台、模型信息、入口名、权重 MD5、FTP 发布路径和实际训练时间</el-checkbox>
              <div class="section"><el-button type="primary" :loading="busy" :disabled="!confirmed" @click="publish">确认发布</el-button></div>
            </template>
          </template>
        </el-tab-pane>
        <el-tab-pane label="发布记录" name="history">
          <div class="history-toolbar"><el-select v-model="statusFilter" clearable placeholder="全部发布状态" style="width: 190px"><el-option v-for="(label, state) in historyLabels" :key="state" :label="label" :value="state" /></el-select><el-button :loading="historyLoading" @click="loadHistory">刷新</el-button></div>
          <el-empty v-if="!filteredHistory.length" description="暂无对应发布记录" />
          <el-card v-for="release in filteredHistory" :key="release.id" class="section" shadow="never">
            <template #header><div class="release-header"><strong>{{ release.target_name }}</strong><el-tag :type="tagType(release.status)">{{ releaseLabels[release.status] || release.status }}</el-tag><el-button v-if="release.can_retry" link type="primary" :disabled="busy" @click="retry(release)">重试原批次</el-button></div></template>
            <el-descriptions :column="1" border>
              <el-descriptions-item label="目标地址">{{ release.base_url }}</el-descriptions-item>
              <el-descriptions-item label="请求 ID">{{ release.request_id }}</el-descriptions-item>
              <el-descriptions-item label="确认时间 / 发送次数">{{ formatTime(release.created_at) }} / {{ release.attempt_count }}</el-descriptions-item>
              <el-descriptions-item label="确认备注">{{ release.confirmation.note || '-' }}</el-descriptions-item>
              <el-descriptions-item v-if="release.next_attempt_at" label="下次重试">{{ formatTime(release.next_attempt_at) }}</el-descriptions-item>
              <el-descriptions-item v-if="release.error_message" label="处理提示">{{ release.error_code }}：{{ release.error_message }}</el-descriptions-item>
              <el-descriptions-item v-if="release.response" label="CORENOC 接收结果">{{ formatTime(release.response.received_at) }}；新增 {{ release.response.inserted_count }} 项，已存在 {{ release.response.existing_count }} 项{{ release.response.replayed ? '（幂等回执）' : '' }}</el-descriptions-item>
            </el-descriptions>
            <el-collapse class="section">
              <el-collapse-item title="查看冻结请求与发送记录" :name="release.id">
                <pre>{{ JSON.stringify(release.payload, null, 2) }}</pre>
                <el-table :data="release.attempts || []" size="small">
                  <el-table-column prop="attempt_number" label="次数" width="65" />
                  <el-table-column label="发送时间" width="170"><template #default="{ row }">{{ formatTime(row.started_at) }}</template></el-table-column>
                  <el-table-column label="HTTP" width="80"><template #default="{ row }">{{ row.http_status || '-' }}</template></el-table-column>
                  <el-table-column label="结果"><template #default="{ row }">{{ row.error_message || (row.finished_at ? '目录登记成功' : '发送中') }}</template></el-table-column>
                </el-table>
              </el-collapse-item>
            </el-collapse>
          </el-card>
        </el-tab-pane>
      </el-tabs>
    </div>
  </el-drawer>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import type { WeightPackage } from '@/shared/api/modules/weightPackages'
import { corenocOptions, previewRelease, confirmRelease, releaseHistory, retryRelease, releaseLabels, type CorenocOptions, type ReleaseInput, type ReleasePreview, type CorenocRelease } from '@/shared/api/modules/corenoc'
import { formatTime } from '@/shared/utils/format'

const visible = defineModel<boolean>({ required: true })
const props = defineProps<{ item?: WeightPackage; initialTab?: 'publish' | 'history' }>()
const emit = defineEmits<{ (event: 'changed'): void }>()
const loading = ref(false); const historyLoading = ref(false); const busy = ref(false)
const tab = ref('publish'); const statusFilter = ref('')
const options = ref<CorenocOptions>(); const draft = ref<ReleasePreview>(); const confirmed = ref(false)
const selected = reactive<Record<string, string[]>>({})
const form = reactive<Omit<ReleaseInput, 'targets' | 'ftp_path'> & { ftp_path: string }>({ model_key: '', model_name: '', trained_date: '', trained_time: '', ftp_path: '', note: '' })
const history = ref<CorenocRelease[]>([])
const historyLabels = Object.fromEntries(Object.entries(releaseLabels).filter(([key]) => !['unpublished', 'mixed'].includes(key)))
const filteredHistory = computed(() => history.value.filter(row => !statusFilter.value || row.status === statusFilter.value))
const canPreview = computed(() => options.value?.enabled && !options.value.reason && /^[a-z0-9][a-z0-9_-]{0,79}$/.test(form.model_key) && form.model_name.trim() && form.trained_date && form.trained_time && Object.values(selected).some(values => values.length))
let generation = 0
let timer: ReturnType<typeof setInterval> | undefined

watch([form, selected], () => { draft.value = undefined; confirmed.value = false }, { deep: true, flush: 'sync' })
watch(visible, async (open) => {
  const current = ++generation
  if (timer) clearInterval(timer)
  timer = undefined
  draft.value = undefined; confirmed.value = false; options.value = undefined; history.value = []
  if (!open || !props.item) return
  tab.value = props.initialTab || 'publish'; statusFilter.value = ''; loading.value = true
  Object.keys(selected).forEach(key => delete selected[key])
  try {
    const data = await corenocOptions(props.item.id)
    if (current !== generation) return
    options.value = data
    Object.assign(form, { model_key: data.model_key, model_name: data.model_name, trained_date: data.trained_date, trained_time: data.trained_time, ftp_path: data.ftp_path || '', note: '' })
    data.targets.forEach(target => { selected[target.project_key] = [] })
    await loadHistory()
    if (current === generation) timer = setInterval(() => { if (!busy.value) void loadHistory() }, 5000)
  } catch { /* Shared interceptor reports errors. */ } finally { if (current === generation) loading.value = false }
})
onBeforeUnmount(() => { generation++; if (timer) clearInterval(timer) })

async function loadHistory() {
  if (!props.item || historyLoading.value) return
  const id = props.item.id; const current = generation; historyLoading.value = true
  try {
    const data = await releaseHistory(id)
    if (current === generation && visible.value) history.value = data
  } catch { /* Shared interceptor reports errors. */ } finally { historyLoading.value = false }
}
async function preview() {
  if (!props.item || !canPreview.value) return
  const current = generation; busy.value = true; draft.value = undefined; confirmed.value = false
  const input = { ...form, targets: Object.entries(selected).filter(([, platforms]) => platforms.length).map(([project_key, platforms]) => ({ project_key, platforms: [...platforms] })) }
  try {
    const data = await previewRelease(props.item.id, input)
    if (current === generation && visible.value) draft.value = data
  } catch { /* Shared interceptor reports errors. */ } finally { busy.value = false }
}
async function publish() {
  if (!props.item || !draft.value || !confirmed.value) return
  busy.value = true
  try {
    await confirmRelease(props.item.id, draft.value.preview_token)
    ElMessage.success('发布任务已保存，可在发布记录中查看 CORENOC 接收结果')
    draft.value = undefined; confirmed.value = false; tab.value = 'history'
    emit('changed'); await loadHistory()
  } catch { /* Preserve the preview for an idempotent retry after network interruption. */ } finally { busy.value = false }
}
async function retry(release: CorenocRelease) {
  if (!props.item) return
  busy.value = true
  try { await retryRelease(props.item.id, release.id); ElMessage.success('原批次已加入重试队列'); emit('changed'); await loadHistory() }
  catch { /* Shared interceptor reports errors. */ } finally { busy.value = false }
}
function tagType(status: string): 'success' | 'danger' | 'warning' | 'info' {
  return status === 'succeeded' ? 'success' : status === 'failed' ? 'danger' : ['unknown', 'paused', 'retry_wait'].includes(status) ? 'warning' : 'info'
}
</script>

<style scoped>
.section { margin-top: 16px; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 16px; }
.target-list { width: 100%; }
.target { border: 1px solid var(--el-border-color); border-radius: 6px; padding: 12px; margin-bottom: 10px; }
.muted { color: var(--el-text-color-secondary); font-size: 12px; overflow-wrap: anywhere; }
.history-toolbar, .release-header { display: flex; align-items: center; gap: 12px; }
code, pre { overflow-wrap: anywhere; white-space: pre-wrap; }
@media (max-width: 600px) { .form-grid { grid-template-columns: 1fr; } }
</style>
