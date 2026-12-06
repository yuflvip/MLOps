<template>
  <el-drawer
    v-model="visible"
    title="导出海思3403"
    direction="rtl"
    size="900px"
    :close-on-click-modal="false"
  >
    <el-form
      ref="formRef"
      :model="form"
      :rules="rules"
      label-position="right"
      label-width="410px"
      class="export-form"
    >
      <div class="form-section-title">模型与转换类型</div>
      <el-form-item label="源ONNX模型">
        <el-input :model-value="artifact?.relative_path" disabled />
      </el-form-item>
      <el-form-item label="转换类型" prop="conversion_type">
        <el-select v-model="form.conversion_type" style="width: 100%">
          <el-option label="海思 SVP_NNN" value="svp_nnn" />
          <el-option label="昇腾 NNN" value="ascend_nnn" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="form.conversion_type === 'svp_nnn'" label="量化方式">
        <el-select v-model="form.quantization_method">
          <el-option label="PTQ（普通 ONNX + 校准图片）" value="ptq" />
          <el-option label="QAT（已训练的 SVP AMCT 部署模型）" value="qat" />
        </el-select>
      </el-form-item>
      <el-form-item v-if="form.conversion_type === 'svp_nnn' && form.quantization_method === 'qat'"
        label="QAT 量化参数文件" prop="gfpq_param_file">
        <div class="shape-field">
          <el-input v-model="form.gfpq_param_file" placeholder="实验目录内路径，例如 weights/model_quant_param_record.txt" />
          <p class="shape-hint">源文件请选择 SVP AMCT 导出的 deploy_model.onnx，参数文件须与模型配套。此处编译已有 QAT 产物，不执行训练或重新校准。</p>
        </div>
      </el-form-item>
      <el-form-item v-if="form.conversion_type === 'ascend_nnn'" label="精度模式">
        <el-select v-model="form.quantize">
          <el-option label="不量化" :value="false" />
          <el-option label="PTQ 量化（AMCT）" :value="true" />
        </el-select>
      </el-form-item>
      <el-form-item
        v-if="needsDataset"
        label="量化数据集"
        prop="quantization_dataset_id"
      >
        <template #label>
          <span class="dataset-label">量化数据集
            <el-popover v-if="form.conversion_type === 'ascend_nnn'" trigger="click" :width="320"
              content="HGNET 校准使用 RGB、直接拉伸及所选 AIPP 的归一化参数，使用所选量化数据集的全部图片。">
              <template #reference>
                <el-button link aria-label="查看量化数据集校准说明" :icon="QuestionFilled" @click.stop />
              </template>
            </el-popover>
          </span>
        </template>
        <el-select
          v-model="form.quantization_dataset_id"
          filterable
          placeholder="请选择量化数据集"
          :loading="datasetLoading"
          style="width: 100%"
        >
          <el-option
            v-for="item in datasets"
            :key="item.id"
            :value="item.id"
            :label="`${item.name}（${item.image_count}张）`"
            :disabled="item.image_count <= 0"
          />
        </el-select>
      </el-form-item>
      <el-form-item label="输出OM文件" prop="output_file">
        <el-input v-model="form.output_file" placeholder="例如 weights/best.om" />
      </el-form-item>

      <div class="form-section-title">转换参数</div>
      <el-form-item label="输入Shape（--input_shape）" prop="input_shape">
        <div class="shape-field">
          <el-input v-model="form.input_shape" :disabled="shapeLoading" clearable placeholder="从ONNX读取；可手动修改，例如 input:1,3,224,224" />
          <p v-if="shapeLoading" class="shape-hint">正在读取所选ONNX的输入名与维度…</p>
          <el-alert v-if="shapeNotice" :title="shapeNotice" type="warning" :closable="false" show-icon />
        </div>
      </el-form-item>
      <el-form-item label="AIPP配置（--insert_op_conf）">
        <el-select v-model="form.insert_op_conf" style="width: 100%">
          <template v-if="form.conversion_type === 'svp_nnn'">
            <el-option v-if="form.quantization_method === 'qat'" label="不插入 AIPP（预处理后的模型输入）" value="none" />
            <el-option label="insert_op.cfg（YOLO）" value="insert_op.cfg" />
            <el-option label="insert_op_hgnet.cfg（HGNet）" value="insert_op_hgnet.cfg" />
          </template>
          <el-option
            v-else
            label="insert_op_nnn_hgnet.cfg（HGNet NNN）"
            value="insert_op_nnn_hgnet.cfg"
          />
        </el-select>
      </el-form-item>

      <div v-if="form.conversion_type === 'svp_nnn'" class="two-column">
        <el-form-item label="芯片版本（--soc_version）" prop="soc_version">
          <el-input v-model="form.soc_version" />
        </el-form-item>
        <el-form-item v-if="form.quantization_method === 'ptq'" label="编译精度" prop="compile_mode">
          <el-select v-model="form.compile_mode">
            <el-option label="6（原转换默认模式）" value="6" />
            <el-option label="INT8" value="0" />
            <el-option label="INT16" value="1" />
          </el-select>
        </el-form-item>
        <el-form-item label="输出类型（--output_type）">
          <el-input v-model="form.output_type" clearable />
        </el-form-item>
        <el-form-item v-if="form.quantization_method === 'ptq'" label="量化模式（--quant_mode）" prop="quant_mode">
          <el-select v-model="form.quant_mode" style="width: 100%">
            <el-option label="0（速度优先）" value="0" />
            <el-option label="1（精度优先）" value="1" />
          </el-select>
        </el-form-item>
        <el-form-item label="在线模型类型（--online_model_type）" prop="online_model_type">
          <el-input v-model="form.online_model_type" />
        </el-form-item>
        <el-form-item v-if="form.quantization_method === 'ptq'" label="权重量化分通道（--weight_quant_per_channel）">
          <el-select v-model="form.weight_quant_per_channel" style="width: 100%">
            <el-option label="1（启用）" :value="1" />
            <el-option label="0（禁用）" :value="0" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.quantization_method === 'ptq'" label="矩阵乘分通道（--matmul_per_channel_enable）">
          <el-select v-model="form.matmul_per_channel_enable" style="width: 100%">
            <el-option label="1（启用）" :value="1" />
            <el-option label="0（禁用）" :value="0" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.quantization_method === 'ptq'" label="批次联合量化（--all_batch_quant_together_enable）">
          <el-select v-model="form.all_batch_quant_together_enable" style="width: 100%">
            <el-option label="1（启用）" :value="1" />
            <el-option label="0（禁用）" :value="0" />
          </el-select>
        </el-form-item>
        <el-form-item v-if="form.quantization_method === 'ptq'" label="Softmax优化（--softmax_optimize_enable）">
          <el-select v-model="form.softmax_optimize_enable" style="width: 100%">
            <el-option label="1（启用）" :value="1" />
            <el-option label="0（禁用）" :value="0" />
          </el-select>
        </el-form-item>
      </div>

      <el-form-item
        v-if="form.conversion_type === 'svp_nnn'"
        label="高精度层（--high_precision_layer）"
      >
        <el-input
          :disabled="form.quantization_method === 'qat'"
          v-model="form.high_precision_layer"
          clearable
          placeholder="选填，例如 /model.22/Concat_5"
        />
      </el-form-item>
      <template v-else>
        <el-form-item label="芯片版本（--soc_version）" prop="soc_version">
          <el-input v-model="form.soc_version" />
        </el-form-item>
        <el-form-item label="单流模式（--enable_single_stream）">
          <el-switch v-model="form.enable_single_stream" />
        </el-form-item>
        <el-form-item label="小通道优化（--enable_small_channel）">
          <el-select v-model="form.enable_small_channel" style="width: 100%">
            <el-option label="1（启用）" :value="1" />
            <el-option label="0（禁用）" :value="0" />
          </el-select>
        </el-form-item>
      </template>
      <el-form-item>
        <el-checkbox v-model="form.dry_run">
          仅预览命令（不创建转换任务）
        </el-checkbox>
      </el-form-item>
      <el-form-item>
        <el-checkbox v-model="form.overwrite">
          覆盖已存在的同名OM文件
        </el-checkbox>
      </el-form-item>
    </el-form>

    <template #footer>
      <el-button @click="visible = false">取消</el-button>
      <el-button type="primary" :loading="submitting" :disabled="shapeLoading" @click="handleSubmit">
        {{ form.dry_run ? '预览命令' : '开始转换' }}
      </el-button>
    </template>
  </el-drawer>

  <el-dialog
    v-model="commandPreviewVisible"
    title="海思3403命令预览"
    width="min(960px, 90vw)"
    append-to-body
  >
    <pre class="command-preview"><code>{{ commandPreview }}</code></pre>
    <template #footer>
      <el-button type="primary" @click="commandPreviewVisible = false">关闭</el-button>
    </template>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { QuestionFilled } from '@element-plus/icons-vue'
import {
  ElMessage,
  ElMessageBox,
  type FormInstance,
  type FormRules,
} from 'element-plus'
import {
  createModelConversion,
  getOnnxInputMetadata,
  type ExpModelArtifactItem,
} from '@/shared/api/modules/exps'
import {
  getQuantizationDatasetList,
  type QuantizationDatasetItem,
} from '@/shared/api/modules/quantization-datasets'

const props = defineProps<{
  expId: number
  artifact?: ExpModelArtifactItem
  modelArchitecture?: string | null
  expRoot: string
}>()

const visible = defineModel<boolean>({ required: true })
const emit = defineEmits<{ (event: 'submitted'): void }>()
const formRef = ref<FormInstance>()
const submitting = ref(false)
const datasetLoading = ref(false)
const shapeLoading = ref(false)
const shapeRequiresManual = ref(false)
const shapeNotice = ref('')
let shapeRequestId = 0
const datasets = ref<QuantizationDatasetItem[]>([])
const commandPreviewVisible = ref(false)
const commandPreview = ref('')
const form = reactive({
  conversion_type: 'svp_nnn' as 'svp_nnn' | 'ascend_nnn',
  output_file: '',
  quantization_dataset_id: undefined as number | undefined,
  quantize: true,
  quantization_method: 'ptq' as 'ptq' | 'qat',
  gfpq_param_file: '',
  input_shape: '',
  insert_op_conf: 'insert_op.cfg' as
    | 'none'
    | 'insert_op.cfg'
    | 'insert_op_hgnet.cfg'
    | 'insert_op_nnn_hgnet.cfg',
  soc_version: 'SS928V100',
  compile_mode: '6',
  output_type: 'FP32',
  quant_mode: '1',
  high_precision_layer: '',
  online_model_type: '0',
  weight_quant_per_channel: 1 as 0 | 1,
  matmul_per_channel_enable: 1 as 0 | 1,
  all_batch_quant_together_enable: 1 as 0 | 1,
  softmax_optimize_enable: 1 as 0 | 1,
  enable_single_stream: true,
  enable_small_channel: 1 as 0 | 1,
  dry_run: false,
  overwrite: true,
})

const needsDataset = computed(() => form.conversion_type === 'svp_nnn'
  ? form.quantization_method === 'ptq' : form.quantize)

watch(() => form.quantization_method, method => {
  if (method === 'qat') {
    form.gfpq_param_file = props.artifact?.relative_path.replace(/_deploy_model\.onnx$/i, '_quant_param_record.txt') || ''
    if (form.gfpq_param_file === props.artifact?.relative_path) form.gfpq_param_file = ''
    form.insert_op_conf = 'none'
  } else {
    form.insert_op_conf = props.modelArchitecture?.toLowerCase().includes('hgnet') ? 'insert_op_hgnet.cfg' : 'insert_op.cfg'
  }
  formRef.value?.clearValidate()
})

const rules: FormRules<typeof form> = {
  gfpq_param_file: [{
    validator: (_rule, value: string, callback) => {
      if (form.conversion_type === 'svp_nnn' && form.quantization_method === 'qat'
        && (!value.trim() || value.startsWith('/') || value.split('/').includes('..') || !value.endsWith('.txt'))) {
        callback(new Error('请填写实验目录内的量化参数 .txt 相对路径'))
      } else callback()
    }, trigger: 'blur',
  }],
  conversion_type: [
    { required: true, message: '请选择转换类型', trigger: 'change' },
  ],
  quantization_dataset_id: [
    {
      validator: (_rule, value, callback) => {
        if (needsDataset.value && value == null) {
          callback(new Error('请选择量化数据集'))
          return
        }
        callback()
      },
      trigger: 'change',
    },
  ],
  output_file: [
    { required: true, message: '请输入输出文件', trigger: 'blur' },
    {
      validator: (_rule, value: string, callback) => {
        if (value.startsWith('/') || !value.toLowerCase().endsWith('.om')) {
          callback(new Error('请输入实验目录内的 .om 相对路径'))
          return
        }
        callback()
      },
      trigger: 'blur',
    },
  ],
  input_shape: [
    {
      validator: (_rule, value: string, callback) => {
        if ((form.conversion_type === 'ascend_nnn' || shapeRequiresManual.value) && !value.trim()) {
          callback(new Error('请填写具体输入Shape，动态维度需改为正整数'))
          return
        }
        if (value && !/^[^:,;\s]+:[1-9]\d*,[1-9]\d*,[1-9]\d*,[1-9]\d*$/.test(value.trim())) {
          callback(new Error('格式应为 input_name:n,c,h,w，所有维度须为正整数'))
          return
        }
        callback()
      },
      trigger: 'blur',
    },
  ],
  soc_version: [{ required: true, message: '请输入芯片版本', trigger: 'blur' }],
  compile_mode: [{ required: true, message: '请输入编译模式', trigger: 'blur' }],
  quant_mode: [{ required: true, message: '请选择量化模式', trigger: 'change' }],
  online_model_type: [
    { required: true, message: '请输入在线模型类型', trigger: 'blur' },
  ],
}

watch(visible, async (value) => {
  const requestId = ++shapeRequestId
  if (!value || !props.artifact) { shapeLoading.value = false; return }
  resetForm()
  const expId = props.expId
  const relativePath = props.artifact.relative_path
  shapeLoading.value = true
  datasetLoading.value = true
  await Promise.allSettled([
    loadInputShape(requestId, expId, relativePath),
    (async () => {
      try {
        const data = await getQuantizationDatasetList({ page: 1, page_size: 200 })
        if (requestId !== shapeRequestId || !visible.value) return
        datasets.value = data.items
        if (datasets.value.length === 1 && datasets.value[0].image_count > 0) {
          form.quantization_dataset_id = datasets.value[0].id
        }
      } finally { if (requestId === shapeRequestId) datasetLoading.value = false }
    })(),
  ])
}, { immediate: true })

async function loadInputShape(requestId: number, expId: number, path: string) {
  try {
    const data = await getOnnxInputMetadata(expId, path)
    if (requestId !== shapeRequestId || !visible.value) return
    form.input_shape = data.input_shape || (data.inputs.length === 1 && data.inputs[0]?.dimensions.length === 4 ? data.shape_template : '')
    shapeRequiresManual.value = !data.input_shape
    shapeNotice.value = data.warnings.join(' ')
  } catch {
    if (requestId !== shapeRequestId || !visible.value) return
    shapeRequiresManual.value = true
    shapeNotice.value = '读取ONNX输入失败，请手动填写实际输入名及形状；未使用模型族imgsz推测。'
  } finally { if (requestId === shapeRequestId) shapeLoading.value = false }
}

function resetForm() {
  form.conversion_type = 'svp_nnn'
  const modelName = props.artifact?.name.replace(/\.onnx$/i, '.om') || 'model.om'
  form.output_file = `hisi_atc_output_svp_nnn/${modelName}`
  form.quantization_dataset_id = undefined
  form.quantize = true
  form.quantization_method = 'ptq'
  form.gfpq_param_file = ''
  form.input_shape = ''
  shapeNotice.value = ''
  shapeRequiresManual.value = false
  form.insert_op_conf = props.modelArchitecture?.toLowerCase().includes('hgnet')
    ? 'insert_op_hgnet.cfg'
    : 'insert_op.cfg'
  form.soc_version = 'SS928V100'
  form.compile_mode = '6'
  form.output_type = 'FP32'
  form.quant_mode = '1'
  form.high_precision_layer = ''
  form.online_model_type = '0'
  form.weight_quant_per_channel = 1
  form.matmul_per_channel_enable = 1
  form.all_batch_quant_together_enable = 1
  form.softmax_optimize_enable = 1
  form.enable_single_stream = true
  form.enable_small_channel = 1
  form.dry_run = false
  form.overwrite = true
  formRef.value?.clearValidate()
}

watch(
  () => form.conversion_type,
  type => {
    if (type === 'ascend_nnn') {
      const modelName = props.artifact?.name.replace(/\.onnx$/i, '.om') || 'model.om'
      form.output_file = `hisi_atc_output_nnn/${modelName}`
      form.insert_op_conf = 'insert_op_nnn_hgnet.cfg'
      form.soc_version = 'OPTG'
      form.quantize = true
    } else {
      const modelName = props.artifact?.name.replace(/\.onnx$/i, '.om') || 'model.om'
      form.output_file = `hisi_atc_output_svp_nnn/${modelName}`
      form.insert_op_conf = props.modelArchitecture?.toLowerCase().includes('hgnet')
        ? 'insert_op_hgnet.cfg'
        : 'insert_op.cfg'
      form.soc_version = 'SS928V100'
      if (form.quantization_method === 'qat') form.insert_op_conf = 'none'
    }
    formRef.value?.clearValidate()
  },
)

async function handleSubmit() {
  if (!props.artifact || !formRef.value || shapeLoading.value) return
  await formRef.value.validate()
  if (
    needsDataset.value
    && form.quantization_dataset_id == null
  ) return
  if (form.dry_run) {
    commandPreview.value = buildCommandPreview()
    commandPreviewVisible.value = true
    return
  }
  const dataset = datasets.value.find(
    item => item.id === form.quantization_dataset_id,
  )
  const typeLabel = form.conversion_type === 'svp_nnn'
    ? `海思 SVP_NNN ${form.quantization_method.toUpperCase()}`
    : '昇腾 NNN'
  try {
    await ElMessageBox.confirm(
      `确认开始转换海思3403吗？转换类型：${typeLabel}；源文件：${props.artifact.relative_path}；目标文件：${form.output_file.trim()}；量化数据集：${needsDataset.value ? dataset?.name || '-' : '无需校准数据集'}；覆盖同名文件：${form.overwrite ? '是' : '否'}`,
      '海思3403转换确认',
      {
        type: 'warning',
        confirmButtonText: '开始转换',
        cancelButtonText: '取消',
      },
    )
  } catch {
    return
  }
  submitting.value = true
  try {
    if (form.conversion_type === 'svp_nnn') {
      await createModelConversion(props.expId, {
        converter_code: 'onnx_to_hisi3403',
        source_file: props.artifact.relative_path,
        output_file: form.output_file.trim(),
        params: {
          quantization_method: form.quantization_method,
          ...(form.quantization_method === 'ptq'
            ? { quantization_dataset_id: form.quantization_dataset_id! }
            : { gfpq_param_file: form.gfpq_param_file.trim() }),
          input_shape: form.input_shape.trim(),
          insert_op_conf: form.insert_op_conf as 'insert_op.cfg' | 'insert_op_hgnet.cfg' | 'none',
          soc_version: form.soc_version.trim(),
          compile_mode: form.compile_mode.trim(),
          output_type: form.output_type.trim(),
          quant_mode: form.quant_mode,
          high_precision_layer: form.high_precision_layer.trim(),
          online_model_type: form.online_model_type.trim(),
          weight_quant_per_channel: form.weight_quant_per_channel,
          matmul_per_channel_enable: form.matmul_per_channel_enable,
          all_batch_quant_together_enable: form.all_batch_quant_together_enable,
          softmax_optimize_enable: form.softmax_optimize_enable,
          dry_run: false,
          overwrite: form.overwrite,
        },
      })
    } else {
      await createModelConversion(props.expId, {
        converter_code: 'onnx_to_hisi3403_ascend_nnn',
        source_file: props.artifact.relative_path,
        output_file: form.output_file.trim(),
        params: {
          input_shape: form.input_shape.trim(),
          insert_op_conf: 'insert_op_nnn_hgnet.cfg',
          quantize: form.quantize,
          ...(form.quantize ? { quantization_dataset_id: form.quantization_dataset_id! } : {}),
          soc_version: form.soc_version.trim(),
          enable_single_stream: form.enable_single_stream,
          enable_small_channel: form.enable_small_channel,
          dry_run: false,
          overwrite: form.overwrite,
        },
      })
    }
    ElMessage.success('海思3403转换任务已创建')
    visible.value = false
    emit('submitted')
  } finally {
    submitting.value = false
  }
}

function shellQuote(value: string) {
  return `'${value.replace(/'/g, `'\\''`)}'`
}

function buildCommandPreview() {
  const dataset = datasets.value.find(
    item => item.id === form.quantization_dataset_id,
  )
  const expRoot = props.expRoot.replace(/\/+$/, '')
  const sourcePath = `${expRoot}/${props.artifact?.relative_path || ''}`
  const outputPath = `${expRoot}/${form.output_file.trim()}`.replace(/\.om$/i, '')
  const isSvp = form.conversion_type === 'svp_nnn'
  const scriptRoot = isSvp
    ? 'backend/scripts/model_conversion/hisi3403/svp_nnn'
    : 'backend/scripts/model_conversion/hisi3403/ascend_nnn'
  if (!isSvp) {
    const args = [
      'bash', shellQuote(`${scriptRoot}/export_nnn_om.sh`),
      '--model', shellQuote(sourcePath), '--input_shape', shellQuote(form.input_shape.trim()),
      '--insert_op_conf', shellQuote(`${scriptRoot}/configs/${form.insert_op_conf}`),
      '--output', shellQuote(outputPath), '--soc_version', shellQuote(form.soc_version.trim()),
      '--enable_single_stream', String(form.enable_single_stream),
      '--enable_small_channel', String(form.enable_small_channel),
    ]
    if (form.quantize) args.push('--quantize', 'true', '--dataset-dir',
      shellQuote(`${dataset?.storage_path.replace(/\/+$/, '') || ''}/images`))
    return args.join(' ')
  }
  const args = [
    'bash', shellQuote(`${scriptRoot}/export_svpnnn_om.sh`),
    '--model', shellQuote(sourcePath), '--input_shape', shellQuote(form.input_shape.trim()),
    '--quantization_method', form.quantization_method,
    '--insert_op_conf', shellQuote(form.insert_op_conf === 'none' ? 'none' : `${scriptRoot}/configs/${form.insert_op_conf}`),
    '--output', shellQuote(outputPath), '--soc_version', shellQuote(form.soc_version.trim()),
    '--online_model_type', shellQuote(form.online_model_type.trim()),
  ]
  if (form.quantization_method === 'qat') {
    args.push('--gfpq_param_file', shellQuote(`${expRoot}/${form.gfpq_param_file.trim()}`))
  } else {
    args.push('--image_list', shellQuote(dataset?.image_list_path || ''),
      '--compile_mode', shellQuote(form.compile_mode), '--quant_mode', shellQuote(form.quant_mode),
      '--weight_quant_per_channel', String(form.weight_quant_per_channel),
      '--matmul_per_channel_enable', String(form.matmul_per_channel_enable),
      '--all_batch_quant_together_enable', String(form.all_batch_quant_together_enable),
      '--softmax_optimize_enable', String(form.softmax_optimize_enable))
    if (form.high_precision_layer.trim()) args.push('--high_precision_layer', shellQuote(form.high_precision_layer.trim()))
  }
  args.push('--output_type', shellQuote(form.output_type.trim()))
  return args.join(' ')

}
</script>

<style scoped>
.dataset-label { display: inline-flex; align-items: center; gap: 6px; }
.shape-field { width: 100%; }
.shape-hint { margin: 6px 0; color: var(--el-text-color-secondary); font-size: 12px; overflow-wrap: anywhere; }
.form-section-title {
  margin: 4px 0 14px;
  padding-left: 9px;
  border-left: 3px solid var(--cyan);
  color: var(--txt);
  font-weight: 600;
}
:deep(.export-form .el-form-item__content > .el-input),
:deep(.export-form .el-form-item__content > .el-select) {
  width: 100%;
}

:deep(.export-form .el-form-item__label) {
  white-space: nowrap;
}

.two-column {
  display: block;
}

.command-preview {
  min-height: 280px;
  max-height: 65vh;
  margin: 0;
  padding: 16px;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: #071127;
  color: var(--txt);
  font-size: 12.5px;
  line-height: 1.7;
  white-space: pre-wrap;
}

@media (max-width: 700px) {
  :deep(.export-form .el-form-item) {
    display: block;
  }
  :deep(.export-form .el-form-item__label) {
    display: block;
    width: 100% !important;
    height: auto;
    margin-bottom: 6px;
    text-align: left;
  }
  :deep(.export-form .el-form-item__content) {
    margin-left: 0 !important;
  }
}
</style>
