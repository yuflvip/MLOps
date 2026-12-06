<template>
  <el-drawer v-model="visible" title="导出昇腾 310P" size="640px" :close-on-click-modal="false">
    <el-form label-width="150px" :disabled="submitting">
      <el-form-item label="源 ONNX">{{ artifact?.relative_path }}</el-form-item>
      <el-form-item label="芯片型号" required>
        <el-select v-model="form.soc_version">
          <el-option label="Ascend310P3" value="Ascend310P3" />
          <el-option label="Ascend310P1" value="Ascend310P1" />
        </el-select>
      </el-form-item>
      <el-form-item label="输入 Shape" required>
        <div class="shape-field">
          <el-input v-model="form.input_shape" :disabled="loading || unsupported" placeholder="例如 images:1,3,640,640" />
          <p v-if="loading">正在读取 ONNX 输入信息…</p>
          <el-alert v-if="shapeNotice" :title="shapeNotice" type="warning" :closable="false" />
        </div>
      </el-form-item>
      <el-form-item label="编译精度">
        <el-select v-model="form.precision_mode_v2">
          <el-option label="混合精度（mixed_float16）" value="mixed_float16" />
          <el-option label="FP16（fp16）" value="fp16" />
        </el-select>
      </el-form-item>
      <el-form-item label="AIPP 配置文件">
        <el-select v-model="form.insert_op_conf">
          <el-option label="不插入（输入已预处理的浮点张量）" value="none" />
          <el-option label="insert_op_yolo.cfg（YOLO）" value="insert_op_yolo.cfg" />
          <el-option label="insert_op_hgnet.cfg（HGNetV2）" value="insert_op_hgnet.cfg" />
        </el-select>
      </el-form-item>
      <el-alert :title="aippNotice" type="info" :closable="false" show-icon />
      <el-form-item label="输出数据类型">
        <el-select v-model="form.output_type" :empty-values="[null, undefined]">
          <el-option label="保持模型原类型" value="" />
          <el-option label="FP32" value="FP32" />
          <el-option label="FP16" value="FP16" />
        </el-select>
      </el-form-item>
      <el-form-item label="单流优化（single stream）">
        <el-switch v-model="form.enable_single_stream" />
      </el-form-item>
      <el-form-item label="小通道优化（small channel）">
        <el-switch v-model="form.enable_small_channel" :active-value="1" :inactive-value="0" />
      </el-form-item>
      <el-form-item label="输出 OM 文件" required>
        <el-input v-model="form.output_file" placeholder="ascend310p_output/best_310p.om" />
      </el-form-item>
      <el-form-item label="覆盖同名文件"><el-switch v-model="form.overwrite" /></el-form-item>
      <el-alert title="请选择实际部署的芯片型号。当前支持单输入、四维 NCHW 的浮点模型，无需校准数据集。编译精度与输出数据类型分别设置；AIPP 开启后输入为已解码、已缩放到目标尺寸的 uint8 HWC 图片，不是 JPEG 文件。模型已包含归一化时请选择不插入，避免重复处理。" type="info" :closable="false" show-icon />
      <el-alert v-if="error" :title="error" type="error" :closable="false" show-icon />
    </el-form>
    <template #footer>
      <el-button :disabled="submitting" @click="visible = false">取消</el-button>
      <el-button :disabled="loading || submitting || unsupported" @click="submit(true)">预览命令</el-button>
      <el-button type="primary" :disabled="loading || unsupported" :loading="submitting" @click="submit(false)">开始转换</el-button>
    </template>
  </el-drawer>
  <el-dialog v-model="previewVisible" title="310P 转换命令预览" width="min(900px, 90vw)" append-to-body>
    <pre class="command-preview">{{ preview }}</pre>
  </el-dialog>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import { createModelConversion, getOnnxInputMetadata, type ExpModelArtifactItem } from '@/shared/api/modules/exps'

const props = defineProps<{ expId: number; artifact?: ExpModelArtifactItem; expRoot: string }>()
const visible = defineModel<boolean>({ required: true })
const emit = defineEmits<{ (event: 'submitted'): void }>()
const submitting = ref(false)
const loading = ref(false)
const unsupported = ref(false)
const error = ref('')
const shapeNotice = ref('')
const previewVisible = ref(false)
const preview = ref('')
const defaults = () => ({ output_file: '', input_shape: '',
  soc_version: 'Ascend310P3' as 'Ascend310P1' | 'Ascend310P3',
  precision_mode_v2: 'mixed_float16' as 'mixed_float16' | 'fp16',
  insert_op_conf: 'none' as 'none' | 'insert_op_yolo.cfg' | 'insert_op_hgnet.cfg',
  output_type: '' as '' | 'FP32' | 'FP16', enable_single_stream: true,
  enable_small_channel: 1 as 0 | 1, overwrite: false })
const form = reactive(defaults())
const aippNotice = computed(() => form.insert_op_conf === 'none'
  ? '不插入 AIPP：部署端按训练约定完成预处理，输入 NCHW 浮点张量。'
  : `原样使用 configs/${form.insert_op_conf}，不改写通道顺序、均值或归一化系数。未开启 crop/padding 时，宽高省略或为 0 表示采用输入 Shape 的尺寸；显式填写非零尺寸时须与输入 Shape 一致。部署端提供已解码、已完成缩放/letterbox/裁剪的 uint8 HWC 图片，避免重复归一化。`)

let generation = 0
watch(visible, async open => {
  const current = ++generation
  if (!open) { loading.value = false; previewVisible.value = false; return }
  Object.assign(form, defaults(), {
    output_file: `ascend310p_output/${props.artifact?.name.replace(/\.onnx$/i, '_310p.om') || 'model_310p.om'}`,
  })
  error.value = ''; shapeNotice.value = ''; unsupported.value = false
  loading.value = true
  try {
    const metadata = await getOnnxInputMetadata(props.expId, props.artifact?.relative_path || '')
    if (current !== generation) return
    const input = metadata.inputs[0]
    unsupported.value = metadata.inputs.length !== 1 || input?.dimensions.length !== 4
    form.input_shape = metadata.input_shape || (unsupported.value ? '' : metadata.shape_template || '')
    shapeNotice.value = unsupported.value ? '当前仅支持单个四维输入，请先导出符合要求的 ONNX。'
      : metadata.warnings.join(' ')
  } catch {
    if (current === generation) shapeNotice.value = '读取输入信息失败，请填写实际输入名和静态维度；提交时会再次校验模型。'
  } finally { if (current === generation) loading.value = false }
})
function quote(value: string) { return `'${value.replace(/'/g, `'\\''`)}'` }
async function submit(dryRun: boolean) {
  if (!props.artifact || submitting.value || loading.value || unsupported.value) return
  error.value = ''
  const output = form.output_file.trim()
  const shape = form.input_shape.trim()
  if (!output.toLowerCase().endsWith('.om') || output.startsWith('/') || output.includes('\\') || output.split('/').includes('..')) {
    error.value = '输出文件必须为实验目录内的 .om 相对路径'; return
  }
  if (!/^[^:,;\s]+:[1-9]\d*,[1-9]\d*,[1-9]\d*,[1-9]\d*$/.test(shape)) {
    error.value = '请输入 input_name:n,c,h,w，动态维度须改为正整数'; return
  }
  if (form.insert_op_conf !== 'none' && !/^[^:]+:1,3,[1-9]\d*,[1-9]\d*$/.test(shape)) {
    error.value = '当前 AIPP 仅支持 batch=1、三通道输入'; return
  }
  if (dryRun) {
    const root = props.expRoot.replace(/\/+$/, '')
    const args = ['bash', quote('backend/scripts/model_conversion/ascend310p3/export_om.sh'),
      '--model', quote(`${root}/${props.artifact.relative_path}`), '--input_shape', quote(shape),
      '--soc_version', form.soc_version, '--precision_mode_v2', form.precision_mode_v2,
      '--enable_single_stream', String(form.enable_single_stream),
      '--enable_small_channel', String(form.enable_small_channel),
      '--output', quote(`${root}/${output.replace(/\.om$/i, '')}`)]
    if (form.insert_op_conf !== 'none') args.push('--insert_op_conf', quote(`backend/scripts/model_conversion/ascend310p3/configs/${form.insert_op_conf}`))
    if (form.output_type) args.push('--output_type', form.output_type)
    args.push('--dry-run')
    preview.value = args.join(' '); previewVisible.value = true; return
  }
  submitting.value = true
  try {
    try {
      await ElMessageBox.confirm(`源文件：${props.artifact.relative_path}；芯片：${form.soc_version}；精度：${form.precision_mode_v2}；AIPP 配置文件：${form.insert_op_conf}；输出：${output}；覆盖：${form.overwrite ? '是' : '否'}`, '昇腾 310P 导出确认', { confirmButtonText: '开始转换', cancelButtonText: '取消' })
    } catch { return }
    const { output_file: _, ...params } = form
    await createModelConversion(props.expId, { converter_code: 'onnx_to_ascend310p',
      source_file: props.artifact.relative_path, output_file: output,
      params: { ...params, input_shape: shape } })
    ElMessage.success('310P 转换任务已创建')
    visible.value = false; emit('submitted')
  } catch (e) { error.value = e instanceof Error ? e.message : '创建转换任务失败' }
  finally { submitting.value = false }
}
</script>

<style scoped>
.shape-field { width: 100%; }
.shape-field p { color: var(--el-text-color-secondary); font-size: 12px; }
.command-preview { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 60vh; overflow: auto; }
</style>
