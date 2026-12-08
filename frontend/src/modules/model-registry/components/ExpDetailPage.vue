<template>
  <div class="exp-detail-page">
    <PageHeader :title="exp?.name || '实验详情'" subtitle="训练产物实时读取自实验目录">
      <template #actions>
        <el-button :icon="ArrowLeft" @click="router.push(route.query.from === 'weight-packages' ? '/weight-packages' : '/model-registry')">返回</el-button>
        <el-button :icon="Refresh" circle title="刷新产物" @click="loadPage" />
      </template>
    </PageHeader>

    <div v-if="exp" class="summary-band">
      <div><span>模型族</span><strong>{{ project?.name || `模型族 #${exp.project_id}` }}</strong></div>
      <div><span>正式版本</span><strong class="font-mono">{{ exp.version || '-' }}</strong></div>
      <div>
        <span>状态</span>
        <strong :class="['status-text', exp.review_status]">
          {{ statusLabel(exp.review_status) }}
        </strong>
      </div>
      <div>
        <span>mAP/Acc</span>
        <strong class="font-mono">{{ formatValidationMetric(exp.validation_metric_value) }}</strong>
      </div>
      <div><span>训练开始</span><strong class="font-mono">{{ formatTime(exp.training_started_at) }}</strong></div>
      <div><span>训练结束</span><strong class="font-mono">{{ formatTime(exp.training_finished_at) }}</strong></div>
      <div class="path-summary"><span>实验路径</span><code>{{ exp.resolved_path }}</code></div>
      <div v-if="exp.review_comment" class="review-comment"><span>审核意见</span><strong>{{ exp.review_comment }}</strong></div>
    </div>

    <el-tabs v-model="activeTab" class="detail-tabs">
      <el-tab-pane label="模型产物" name="models">
        <div class="section-heading">
          <p>共 {{ modelArtifacts.length }} 个模型文件</p>
        </div>

        <el-table :data="modelArtifacts" v-loading="loading" stripe>
          <el-table-column label="序号" type="index" width="72" />
          <el-table-column prop="name" label="模型名称" min-width="180" show-overflow-tooltip />
          <el-table-column prop="md5" label="Hash (MD5)" min-width="220" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="font-mono hash-text">{{ row.md5 }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="relative_path" label="相对路径" min-width="260" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="font-mono path-text">{{ row.relative_path }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="size_bytes" label="大小" width="120">
            <template #default="{ row }">{{ formatBytes(row.size_bytes) }}</template>
          </el-table-column>
          <el-table-column prop="modified_at" label="修改时间" width="170">
            <template #default="{ row }">
              <span class="font-mono">{{ formatTime(row.modified_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="360" fixed="right">
            <template #default="{ row }">
              <div class="model-actions">
                <el-button link type="primary" size="small" @click="downloadModel(row as ExpModelArtifactItem)">
                  下载
                </el-button>
                <el-button
                  v-if="isPtArtifact(row as ExpModelArtifactItem)"
                  type="primary"
                  size="small"
                  :disabled="!canExportOnnx(row as ExpModelArtifactItem)"
                  @click="openOnnxExport(row as ExpModelArtifactItem)"
                >
                  导出ONNX
                </el-button>
                <el-dropdown
                  v-if="isOnnxArtifact(row as ExpModelArtifactItem)"
                  trigger="hover"
                  :show-timeout="100"
                  size="large"
                  popper-class="model-export-dropdown"
                  @command="handlePlatformConversion($event, row as ExpModelArtifactItem)"
                >
                  <el-button type="primary" size="small">
                    导出模型<el-icon class="export-arrow"><ArrowDown /></el-icon>
                  </el-button>
                  <template #dropdown>
                    <el-dropdown-menu>
                      <el-dropdown-item command="ascend310p">昇腾 310P</el-dropdown-item>
                      <el-dropdown-item command="hisi3403">海思3403</el-dropdown-item>
                      <el-dropdown-item command="novatek692">联咏692</el-dropdown-item>
                      <el-dropdown-item command="rk3588">RK3588</el-dropdown-item>
                    </el-dropdown-menu>
                  </template>
                </el-dropdown>
                <el-button v-if="['onnx','engine','om','bin','rknn'].includes(row.extension.toLowerCase())" type="primary" size="small" @click="openPackage(row as ExpModelArtifactItem)">打包</el-button>
              </div>
            </template>
          </el-table-column>
          <template #empty>
            <EmptyState description="暂无模型产物" />
          </template>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="训练产物" name="artifacts">
        <div class="section-heading">
          <p>共 {{ artifacts.length }} 个文件，点击文件名称查看原始内容</p>
        </div>

        <el-table :data="artifacts" v-loading="loading" stripe>
          <el-table-column label="序号" type="index" width="72" />
          <el-table-column label="文件名称" min-width="220" show-overflow-tooltip>
            <template #default="{ row }">
              <el-button link type="primary" @click="openPreview(row as ExpArtifactItem)">
                {{ row.name }}
              </el-button>
            </template>
          </el-table-column>
          <el-table-column prop="relative_path" label="相对路径" min-width="300" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="font-mono path-text">{{ row.relative_path }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="size_bytes" label="大小" width="120">
            <template #default="{ row }">{{ formatBytes(row.size_bytes) }}</template>
          </el-table-column>
          <el-table-column prop="modified_at" label="修改时间" width="170">
            <template #default="{ row }">
              <span class="font-mono">{{ formatTime(row.modified_at) }}</span>
            </template>
          </el-table-column>
        </el-table>
      </el-tab-pane>

      <el-tab-pane label="转换记录" name="exports">
        <el-table :data="conversionRecords" stripe>
          <el-table-column label="序号" type="index" width="72" />
          <el-table-column prop="source_file" label="源文件" min-width="190" show-overflow-tooltip />
          <el-table-column label="转换类型" width="150">
            <template #default="{ row }">{{ conversionTypeLabel(row.converter_code) }}</template>
          </el-table-column>
          <el-table-column prop="output_file" label="输出文件" min-width="220" show-overflow-tooltip />
          <el-table-column label="参数" min-width="220" show-overflow-tooltip>
            <template #default="{ row }">{{ conversionParamsLabel(row as ModelConversionItem) }}</template>
          </el-table-column>
          <el-table-column label="状态" width="110">
            <template #default="{ row }">
              <el-tag :type="conversionStatusType(row.status)" size="small">
                {{ conversionStatusLabel(row.status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="创建时间" width="170">
            <template #default="{ row }">{{ formatTime(row.created_at) }}</template>
          </el-table-column>
          <el-table-column label="完成时间" width="170">
            <template #default="{ row }">{{ formatTime(row.finished_at) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="170" fixed="right">
            <template #default="{ row }">
              <el-button
                v-if="['onnx_to_ascend310p', 'onnx_to_hisi3403', 'onnx_to_hisi3403_ascend_nnn', 'onnx_to_novatek692', 'onnx_to_rk3588'].includes(row.converter_code)"
                link
                type="primary"
                size="small"
                @click="openConversionLog(row as ModelConversionItem)"
              >
                查看日志
              </el-button>
              <el-button
                v-if="row.error_message"
                link
                type="danger"
                size="small"
                @click="showConversionError(row as ModelConversionItem)"
              >
                失败原因
              </el-button>
            </template>
          </el-table-column>
          <template #empty>
            <EmptyState description="暂无转换记录" />
          </template>
        </el-table>
      </el-tab-pane>
    </el-tabs>

    <el-dialog
      v-model="previewVisible"
      :title="previewArtifact?.relative_path || '产物预览'"
      width="min(1120px, 92vw)"
      top="5vh"
      destroy-on-close
      @closed="clearBlobUrl"
    >
      <div v-loading="previewLoading" class="preview-body">
        <el-image
          v-if="previewArtifact?.preview_kind === 'image' && blobUrl"
          :src="blobUrl"
          :preview-src-list="[blobUrl]"
          fit="contain"
          class="image-preview"
        />
        <iframe
          v-else-if="previewArtifact?.preview_kind === 'pdf' && blobUrl"
          :src="blobUrl"
          class="pdf-preview"
          title="PDF preview"
        />
        <pre v-else-if="previewData?.content != null" class="text-preview"><code>{{ previewData.content }}</code></pre>
        <template v-else-if="previewData && ['table', 'xlsx'].includes(previewData.preview_kind)">
          <div v-if="previewData.preview_kind === 'xlsx' && previewData.sheet_names.length" class="sheet-bar">
            <span>工作表</span>
            <el-select v-model="selectedSheet" size="small" @change="loadStructuredPreview(1)">
              <el-option v-for="name in previewData.sheet_names" :key="name" :label="name" :value="name" />
            </el-select>
          </div>
          <el-table :data="previewData.rows" border max-height="58vh">
            <el-table-column
              v-for="(column, index) in previewData.columns"
              :key="`${column}-${index}`"
              :label="column || `列 ${index + 1}`"
              min-width="150"
              show-overflow-tooltip
            >
              <template #default="{ row }">{{ row[index] }}</template>
            </el-table-column>
          </el-table>
          <div class="preview-pagination">
            <el-button :disabled="previewPage <= 1" @click="loadStructuredPreview(previewPage - 1)">上一页</el-button>
            <span>第 {{ previewPage }} 页</span>
            <el-button :disabled="!previewData.has_more" @click="loadStructuredPreview(previewPage + 1)">下一页</el-button>
          </div>
        </template>
        <div v-else-if="!previewLoading" class="no-preview">
          该文件为二进制或暂不支持在线预览，可查看文件大小、类型和修改时间。
        </div>
        <el-alert
          v-if="previewData?.truncated"
          title="文件内容较大，当前仅显示前 1 MB。"
          type="warning"
          :closable="false"
          show-icon
          class="preview-alert"
        />
      </div>
    </el-dialog>

    <el-dialog
      v-model="logVisible"
      title="模型转换日志"
      width="min(1120px, 92vw)"
      top="5vh"
      destroy-on-close
      @closed="stopLogPolling"
    >
      <template #header>
        <div class="log-dialog-header">
          <span>模型转换日志</span>
          <el-button size="small" :loading="logLoading" @click="refreshConversionLog">
            刷新
          </el-button>
        </div>
      </template>
      <div v-loading="logLoading" class="preview-body">
        <pre ref="logConsoleRef" class="text-preview log-console"><code>{{ logContent }}</code></pre>
        <el-alert
          v-if="logTruncated"
          title="日志内容较大，当前显示最后 1 MB。"
          type="warning"
          :closable="false"
          show-icon
          class="preview-alert"
        />
      </div>
    </el-dialog>

    <OnnxExportDrawer
      v-if="exp"
      v-model="exportVisible"
      :exp-id="exp.id"
      :artifact="exportArtifact"
      :training-finished-at="exp.training_finished_at"
      :model-architecture="project?.model_architecture"
      @submitted="handleConversionSubmitted"
    />
    <WeightPackageDrawer v-if="exp" v-model="packageVisible" :exp-id="exp.id" :source-file="packageSource" />
    <Rknn3588ExportDrawer
      v-if="exp"
      v-model="rknnExportVisible"
      :exp-id="exp.id"
      :artifact="rknnExportArtifact"
      :model-family="project?.project"
      :model-architecture="project?.model_architecture"
      @submitted="handleConversionSubmitted"
    />
    <Novatek692ExportDrawer
      v-if="exp"
      v-model="novatekExportVisible"
      :exp-id="exp.id"
      :artifact="novatekExportArtifact"
      :model-family="project?.project"
      @submitted="handleConversionSubmitted"
    />
    <Ascend310pExportDrawer v-if="exp" v-model="ascend310pVisible"
      :exp-id="exp.id" :artifact="ascend310pArtifact" :exp-root="exp.resolved_path"
      @submitted="handleConversionSubmitted" />
    <Hisi3403ExportDrawer
      v-if="exp"
      v-model="hisiExportVisible"
      :exp-id="exp.id"
      :artifact="hisiExportArtifact"
      :model-architecture="project?.model_architecture"
      :exp-root="exp.resolved_path"
      @submitted="handleConversionSubmitted"
    />
  </div>
</template>

<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage, ElMessageBox } from 'element-plus'
import { ArrowDown, ArrowLeft, Refresh } from '@element-plus/icons-vue'
import PageHeader from '@/shared/components/PageHeader.vue'
import EmptyState from '@/shared/components/EmptyState.vue'
import OnnxExportDrawer from './OnnxExportDrawer.vue'
import WeightPackageDrawer from '@/modules/weight-package/components/WeightPackageDrawer.vue'
import Rknn3588ExportDrawer from './Rknn3588ExportDrawer.vue'
import Novatek692ExportDrawer from './Novatek692ExportDrawer.vue'
import Hisi3403ExportDrawer from './Hisi3403ExportDrawer.vue'
import Ascend310pExportDrawer from './Ascend310pExportDrawer.vue'
import { getProjectDetail, type ProjectItem } from '@/shared/api/modules/projects'
import {
  getExpArtifactBlob,
  getExpArtifactPreview,
  getExpArtifacts,
  getExpDetail,
  getExpModelArtifacts,
  getModelConversions,
  type ExpArtifactItem,
  type ExpArtifactPreviewData,
  type ExpItem,
  type ExpModelArtifactItem,
  type ExpReviewStatus,
  type ModelConversionItem,
  type ModelConversionStatus,
} from '@/shared/api/modules/exps'
import { formatBytes, formatTime } from '@/shared/utils/format'

const props = defineProps<{ id: string }>()
const router = useRouter()
const route = useRoute()
const exp = ref<ExpItem>()
const project = ref<ProjectItem>()
const artifacts = ref<ExpArtifactItem[]>([])
const modelArtifacts = ref<ExpModelArtifactItem[]>([])
const activeTab = ref('models')
const conversionRecords = ref<ModelConversionItem[]>([])
const loading = ref(false)
const packageVisible = ref(false)
const packageSource = ref('')
function openPackage(artifact: ExpModelArtifactItem) { packageSource.value = artifact.relative_path; packageVisible.value = true }
const exportVisible = ref(false)
const exportArtifact = ref<ExpArtifactItem>()
const rknnExportVisible = ref(false)
const rknnExportArtifact = ref<ExpModelArtifactItem>()
const novatekExportVisible = ref(false)
const novatekExportArtifact = ref<ExpModelArtifactItem>()
const ascend310pVisible = ref(false)
const ascend310pArtifact = ref<ExpModelArtifactItem>()
const hisiExportVisible = ref(false)
const hisiExportArtifact = ref<ExpModelArtifactItem>()
const previewVisible = ref(false)
const previewLoading = ref(false)
const previewArtifact = ref<ExpArtifactItem>()
const previewData = ref<ExpArtifactPreviewData>()
const previewPage = ref(1)
const selectedSheet = ref<string>()
const blobUrl = ref('')
let pollTimer: ReturnType<typeof setInterval> | undefined
const logVisible = ref(false)
const logLoading = ref(false)
const logContent = ref('')
const logTruncated = ref(false)
const logConversionId = ref<number>()
const logConsoleRef = ref<HTMLElement>()
let logPollTimer: ReturnType<typeof setInterval> | undefined

function statusLabel(status: ExpReviewStatus) {
  if (status === 'approved') return '已审核'
  if (status === 'rejected') return '审核不通过'
  return '待审核'
}

function formatValidationMetric(value: number | null) {
  return value == null ? '-' : String(value)
}

function isPtArtifact(artifact: ExpArtifactItem) {
  return ['pt', 'pth'].includes(artifact.extension.toLowerCase())
}

function isOnnxArtifact(artifact: ExpArtifactItem) {
  return artifact.extension.toLowerCase() === 'onnx'
}

function canExportOnnx(artifact: ExpArtifactItem) {
  const architecture = project.value?.model_architecture
  if (architecture === 'HGNetV2') return isPtArtifact(artifact)
  return ['YOLOv8', 'YOLOv26'].includes(architecture || '')
    && artifact.extension.toLowerCase() === 'pt'
}

function openOnnxExport(artifact: ExpModelArtifactItem) {
  exportArtifact.value = artifact
  exportVisible.value = true
}

async function downloadModel(artifact: ExpModelArtifactItem) {
  try {
    await ElMessageBox.confirm(
      `确认下载模型「${artifact.name}」吗？`,
      '下载确认',
      {
        confirmButtonText: '下载',
        cancelButtonText: '取消',
        type: 'info',
      },
    )
  } catch {
    return
  }
  const blob = await getExpArtifactBlob(Number(props.id), artifact.relative_path)
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = artifact.name
  anchor.click()
  URL.revokeObjectURL(url)
}

function handlePlatformConversion(command: string, artifact: ExpModelArtifactItem) {
  if (command === 'ascend310p') {
    ascend310pArtifact.value = artifact
    ascend310pVisible.value = true
    return
  }
  if (command === 'rk3588') {
    rknnExportArtifact.value = artifact
    rknnExportVisible.value = true
    return
  }
  if (command === 'novatek692') {
    novatekExportArtifact.value = artifact
    novatekExportVisible.value = true
    return
  }
  if (command === 'hisi3403') {
    hisiExportArtifact.value = artifact
    hisiExportVisible.value = true
    return
  }
  const labels: Record<string, string> = {
    hisi3403: '海思3403',
    novatek692: '联咏692',
    rk3588: 'RK3588',
  }
  ElMessage.info(`${artifact.name} 的${labels[command] || command}转换功能待接入`)
}

async function loadPage() {
  const expId = Number(props.id)
  loading.value = true
  try {
    const [detail, artifactData, modelArtifactData, conversionData] = await Promise.all([
      getExpDetail(expId),
      getExpArtifacts(expId),
      getExpModelArtifacts(expId),
      getModelConversions(expId),
    ])
    exp.value = detail
    artifacts.value = artifactData.items
    modelArtifacts.value = modelArtifactData.items
    conversionRecords.value = conversionData.items
    project.value = await getProjectDetail(detail.project_id)
    updatePolling()
  } finally {
    loading.value = false
  }
}

async function loadConversions() {
  const hadActive = conversionRecords.value.some(item =>
    ['queued', 'running'].includes(item.status),
  )
  const data = await getModelConversions(Number(props.id))
  conversionRecords.value = data.items
  const hasActive = data.items.some(item => ['queued', 'running'].includes(item.status))
  if (hadActive && !hasActive) {
    const [artifactData, modelArtifactData] = await Promise.all([
      getExpArtifacts(Number(props.id)),
      getExpModelArtifacts(Number(props.id)),
    ])
    artifacts.value = artifactData.items
    modelArtifacts.value = modelArtifactData.items
  }
  updatePolling()
}

function updatePolling() {
  const hasActive = conversionRecords.value.some(item =>
    ['queued', 'running'].includes(item.status),
  )
  if (hasActive && !pollTimer) {
    pollTimer = setInterval(loadConversions, 2000)
  } else if (!hasActive && pollTimer) {
    clearInterval(pollTimer)
    pollTimer = undefined
  }
}

async function handleConversionSubmitted() {
  activeTab.value = 'exports'
  await loadConversions()
}

function conversionTypeLabel(converterCode: string) {
  if (converterCode === 'onnx_to_ascend310p') return 'ONNX → 昇腾 310P'
  if (converterCode === 'onnx_to_rk3588') return 'ONNX → RK3588'
  if (converterCode === 'onnx_to_novatek692') return 'ONNX → 联咏692'
  if (converterCode === 'hgnet_to_onnx') return 'HGNet → ONNX'
  if (converterCode === 'yolo_to_onnx') return 'YOLO → ONNX'
  if (converterCode === 'onnx_to_hisi3403') return 'ONNX → 海思 SVP_NNN'
  if (converterCode === 'onnx_to_hisi3403_ascend_nnn') return 'ONNX → 昇腾 NNN'
  return converterCode
}

function conversionParamsLabel(item: ModelConversionItem) {
  const params = item.params
  if (item.converter_code === 'onnx_to_ascend310p') {
    return `${params.soc_version} / ${params.precision_mode_v2} / 输出 ${params.output_type || '保持原类型'} / ${params.input_shape}`
  }
  if (item.converter_code === 'onnx_to_rk3588') {
    return `${params.precision?.toUpperCase()} / ${params.profile === 'yolov8' ? 'YOLOv8 九输出' : '原始输出'} / ${params.color_order?.toUpperCase()} / ${params.quantization_dataset_name || '无需量化数据'}`
  }
  if (item.converter_code === 'onnx_to_novatek692') {
    return `${params.quantization_dataset_name || params.model_family || '-'} / chip ${params.chip} / op-mode ${params.op_mode} / VLC ${params.vlc_en}`
  }
  if (item.converter_code === 'onnx_to_hisi3403') {
    return `${params.quantization_dataset_name || '-'} / ${params.soc_version || '-'} / 量化模式 ${params.quant_mode || '-'}`
  }
  if (item.converter_code === 'onnx_to_hisi3403_ascend_nnn') {
    return `${params.soc_version || '-'} / 单流 ${params.enable_single_stream ? '启用' : '禁用'} / 小通道 ${params.enable_small_channel ?? '-'}`
  }
  if (item.converter_code === 'yolo_to_onnx') {
    const opset = item.params.opset == null ? '默认' : item.params.opset
    return `${item.params.imgsz || '-'} / end2end ${item.params.end2end ? '开启' : '关闭'} / opset ${opset}`
  }
  return `${params.device?.toUpperCase() || '-'} / ${params.imgsz || '-'} / opset ${params.opset || '-'}`
}

function conversionStatusLabel(status: ModelConversionStatus) {
  if (status === 'queued') return '排队中'
  if (status === 'running') return '导出中'
  if (status === 'succeeded') return '成功'
  return '失败'
}

function conversionStatusType(status: ModelConversionStatus) {
  if (status === 'succeeded') return 'success'
  if (status === 'failed') return 'danger'
  if (status === 'running') return 'warning'
  return 'info'
}

function showConversionError(item: ModelConversionItem) {
  ElMessageBox.alert(item.error_message || '未知错误', '转换失败', {
    confirmButtonText: '关闭',
  })
}

async function openConversionLog(item: ModelConversionItem) {
  logConversionId.value = item.id
  logContent.value = '任务排队中，暂无日志。'
  logTruncated.value = false
  logVisible.value = true
  await loadConversionLog()
}

async function loadConversionLog() {
  if (!logVisible.value || logConversionId.value == null) return
  const item = conversionRecords.value.find(
    conversion => conversion.id === logConversionId.value,
  )
  if (!item) return
  if (!item.log_path) {
    logContent.value = item.status === 'queued'
      ? '任务排队中，暂无日志。'
      : item.error_message || '日志文件尚未生成。'
    updateLogPolling(item.status)
    return
  }
  logLoading.value = true
  try {
    const data = await getExpArtifactPreview(Number(props.id), {
      path: item.log_path,
      tail: true,
    })
    logContent.value = data.content || '日志文件暂无内容。'
    logTruncated.value = data.truncated
    await nextTick()
    if (logConsoleRef.value) {
      logConsoleRef.value.scrollTop = logConsoleRef.value.scrollHeight
    }
  } finally {
    logLoading.value = false
  }
  updateLogPolling(item.status)
}

async function refreshConversionLog() {
  await loadConversions()
  await loadConversionLog()
}

function updateLogPolling(status: ModelConversionStatus) {
  const active = ['queued', 'running'].includes(status)
  if (active && !logPollTimer) {
    logPollTimer = setInterval(loadConversionLog, 2000)
  } else if (!active) {
    stopLogPolling()
  }
}

function stopLogPolling() {
  if (logPollTimer) clearInterval(logPollTimer)
  logPollTimer = undefined
}

async function openPreview(artifact: ExpArtifactItem) {
  clearBlobUrl()
  previewArtifact.value = artifact
  previewData.value = undefined
  previewPage.value = 1
  selectedSheet.value = undefined
  previewVisible.value = true
  previewLoading.value = true
  try {
    if (artifact.preview_kind === 'image' || artifact.preview_kind === 'pdf') {
      const blob = await getExpArtifactBlob(Number(props.id), artifact.relative_path)
      blobUrl.value = URL.createObjectURL(blob)
    } else if (!['binary', 'unsupported'].includes(artifact.preview_kind)) {
      await loadStructuredPreview(1)
    }
  } finally {
    previewLoading.value = false
  }
}

async function loadStructuredPreview(page: number) {
  if (!previewArtifact.value) return
  previewLoading.value = true
  try {
    const data = await getExpArtifactPreview(Number(props.id), {
      path: previewArtifact.value.relative_path,
      page,
      page_size: 100,
      sheet_name: selectedSheet.value,
    })
    previewData.value = data
    previewPage.value = page
    selectedSheet.value = data.sheet_name || undefined
  } finally {
    previewLoading.value = false
  }
}

function clearBlobUrl() {
  if (blobUrl.value) URL.revokeObjectURL(blobUrl.value)
  blobUrl.value = ''
}

onMounted(loadPage)
onBeforeUnmount(() => {
  if (pollTimer) clearInterval(pollTimer)
  stopLogPolling()
})
</script>

<style scoped>
.summary-band { display: grid; grid-template-columns: 1.2fr .7fr .7fr 2fr; gap: 18px; padding: 16px 18px; margin-bottom: 22px; border: 1px solid var(--line); border-radius: 8px; background: var(--panel); }
.summary-band > div { display: grid; gap: 6px; min-width: 0; }
.summary-band span, .section-heading p { color: var(--txt2); font-size: 12px; }
.summary-band strong { font-size: 14px; }
.status-text.approved { color: #67c23a; }
.status-text.pending_review { color: #e6a23c; }
.status-text.rejected { color: #f56c6c; }
.summary-band code { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--txt); }
.review-comment { grid-column: 1 / -1; }
.detail-tabs { margin-top: 2px; }
:deep(.detail-tabs > .el-tabs__header) { margin-bottom: 16px; }
:deep(.detail-tabs .el-tabs__item) { height: 42px; font-size: 14px; }
.section-heading { display: flex; justify-content: space-between; align-items: end; margin-bottom: 12px; }
.section-heading p { margin: 0; }
.path-text { color: var(--txt2); font-size: 12px; }
.hash-text { font-size: 12px; color: var(--txt2); }
.model-actions { display: flex; align-items: center; gap: 8px; }
.export-arrow { margin-left: 6px; }
:global(.model-export-dropdown .el-dropdown-menu) { min-width: 180px; padding: 8px 0; }
:global(.model-export-dropdown .el-dropdown-menu__item) { min-height: 44px; padding: 0 22px; font-size: 16px; }
.preview-body { min-height: 240px; }
.image-preview { width: 100%; height: min(68vh, 760px); background: #071127; }
:deep(.image-preview img) { max-width: 100%; max-height: 100%; }
.pdf-preview { width: 100%; height: 70vh; border: 1px solid var(--line); }
.text-preview { max-height: 68vh; margin: 0; padding: 14px; overflow: auto; border: 1px solid var(--line); border-radius: 6px; background: #071127; color: var(--txt); font-size: 12.5px; line-height: 1.6; white-space: pre; }
.sheet-bar { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; }
.sheet-bar span { color: var(--txt2); font-size: 12px; }
.sheet-bar .el-select { width: 220px; }
.preview-pagination { display: flex; justify-content: center; align-items: center; gap: 14px; margin-top: 12px; }
.preview-pagination span { color: var(--txt2); font-size: 12px; }
.no-preview { display: grid; place-items: center; min-height: 240px; color: var(--txt2); }
.preview-alert { margin-top: 12px; }
.log-dialog-header { display: flex; align-items: center; justify-content: space-between; padding-right: 34px; font-size: 16px; }
.log-console { min-height: 55vh; max-height: 68vh; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; }
@media (max-width: 900px) {
  .summary-band { grid-template-columns: 1fr 1fr; }
  .path-summary { grid-column: 1 / -1; }
}
</style>
