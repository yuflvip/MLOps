# MLOps Backend

本目录是后端服务的运行入口。当前项目约定是：

- 先进入 `backend/` 目录
- 再使用本目录下的 `.venv` 执行代码

这样可以保证配置文件、模板文件和数据库相对路径都按当前代码约定正确解析。

## 运行环境

需要 Python 3.12 或更高版本。首次使用时，在 `backend/` 目录中创建 `.venv` 并安装项目及开发依赖：

```bash
cd backend
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -e '.[dev]'
```

安装完成后可检查虚拟环境中的 Python 版本：

```bash
cd backend
./.venv/bin/python --version
```

## 启动服务

```bash
cd backend
./.venv/bin/uvicorn app.main:app --reload --host 0.0.0.0 --port 18087
./.venv/bin/python -m uvicorn app.main:app --reload --host 0.0.0.0 --port 18087
```

说明：

- 默认配置文件是 [`backend/config/app.yaml`](./config/app.yaml)
- 默认训练模板文件是 [`backend/config/training-templates.yaml`](./config/training-templates.yaml)
- 默认转换模板文件是 [`backend/config/conversion-templates.yaml`](./config/conversion-templates.yaml)

## 运行测试

```bash
cd backend
./.venv/bin/python -m pytest -q
```

当前代码库里，测试是按 `backend/` 目录语义编写和执行的。

### 冒烟测试

```bash
cd backend
./.venv/bin/python -m pytest tests/test_health_smoke.py -q
```

这组测试会覆盖：

- `/mlops/system/health`
- `/mlops/system/runtime`
- `/mlops/datasets`
- `/mlops/training/create-meta`
- `/mlops/training`
- `/mlops/training/{task_id}`
- `/mlops/training`
- `/mlops/conversion/onnx`

## 配置说明

默认配置来自 [`backend/config/app.yaml`](./config/app.yaml)。

如果需要覆盖配置文件路径，可以设置环境变量：

```bash
cd backend
export MLOPS_BACKEND_CONFIG_PATH=./config/app.yaml
```

常见配置项：

- `app.api_prefix`：后端对外暴露的统一 API 前缀，例如 `/mlops`
- `app.root_path`：反向代理/网关挂载路径，直接本地访问时通常留空
- `database.url`：一期 SQLite 数据库地址
- `templates.training`：训练模板 YAML 路径
- `templates.conversion`：转换模板 YAML 路径
- `clearml.mode`：`stub` 或 `http`
- `clearml.api_base_url`：ClearML API 地址
- `clearml.access_key` / `clearml.secret_key`：ClearML REST API 凭据，仅在 `clearml.mode=http` 时需要

## 常见操作

### 查看 API 文档

服务启动后访问：

- `http://127.0.0.1:18087/docs`
- `http://127.0.0.1:18087/openapi.json`

### 数据集管理接口

当前后端已提供数据集管理菜单所需的基础接口：

- `GET /mlops/datasets`
  返回数据集列表
- `GET /mlops/datasets/{dataset_id}`
  返回单条数据集详情
- `POST /mlops/datasets`
  创建数据集
- `PUT /mlops/datasets/{dataset_id}`
  修改数据集
- `DELETE /mlops/datasets/{dataset_id}`
  物理删除数据集

数据集接口的主要字段约定：

- `name`
  数据集名称，唯一
- `path`
  本地绝对路径，唯一
- `task_type`
  任务类型，可空，由前端页面下拉框提交
- `class_names`
  类别名称数组，直接返回给前端，不额外派生 `class_count`
- `description`
  描述/备注，可空
- `created_at` / `updated_at`
  创建时间和修改时间

示例创建请求：

```json
{
  "name": "vehicle-10class",
  "path": "/mnt/datasets/vehicle_cls",
  "task_type": "classification",
  "class_names": ["car", "bus", "truck"],
  "description": "车型分类基线数据集"
}
```

### 执行数据库迁移

如果需要手动跑 Alembic：

```bash
cd backend
./.venv/bin/alembic upgrade head
```

## 当前约定

- 路由层只负责请求和响应，不直接操作数据库
- 训练任务通过 YAML 模板创建
- `PT -> ONNX` 导出任务作为训练任务的 `child task`
- ClearML 负责任务执行、日志、指标和产物
- 自研后端负责统一入口、业务状态和数据展示
- 训练和导出任务统一通过远端挂载目录中的 `entrypoint.py` 启动，脚本在 `convnext-env` 里读取 ClearML 任务的 `Args` 和 `Runtime` 两个 section
- `Runtime.execution_params` 只给 wrapper 用，不会转发给真实训练/导出脚本
- `Runtime.artifacts` 定义需要在任务成功后上传到 ClearML 的产物文件路径、名称和元信息
- `convnext-default` 的真实训练脚本仍然由模板中的 `Runtime.script_path` 决定
- 像 `nproc_per_node`、`cuda_visible_devices` 这类执行参数可以和业务参数一起从页面传入，但会以 `Runtime.execution_params` 的形式下发
- 训练创建请求建议使用 `params` 和 `execution_params` 分组，前者放业务参数，后者放执行参数

## 联咏692模型导出

在实验模型列表中选择 ONNX 的“联咏692”入口，提交后可在转换记录中查看日志、下载生成的 `.bin`，并沿用现有 692 打包功能。

运行配置位于 `config/app.yaml` 的 `model_conversion.converters.onnx_to_novatek692`，包括脚本路径、Docker 镜像和 Novatek 工具目录。后端执行用户需要能够运行本机 Docker，且 Docker 主机必须能访问后端使用的模型和量化路径。

导出页面的“量化数据”提供可搜索的下拉框，默认选中目录名称与模型族标识一致且有图片的数据集，可人工选择其他数据集；空数据集不可选。也可选择“自动匹配模型族目录”，兼容原有目录和未登记的数据。人工选择时请求提交 `quantization_dataset_id`，后端根据数据集记录解析目录，转换任务启动时仍按该 ID 刷新路径，支持数据集目录改名。

自动匹配时量化目录按 `quantization_dataset.storage_root / project.project` 解析，其中 `project.project` 是模型族标识。例如根目录为 `./data/quantization-datasets`，模型族为 `classify_twowheel`，实际目录为 `backend/data/quantization-datasets/classify_twowheel`。相对根目录以配置文件所在目录的上一级（通常为 `backend/`）解析，不从请求接收自定义量化路径。

该目录须准备 `config/cnn25/gen_config.txt`、`config/cnn25/sim_config.txt`、`config/mean_data.txt` 和非空 `ref_img_list.txt`。配置中的模型及输出目录应指向容器内 `/exp/novaic_output`；量化目录按原绝对路径只读挂载，图片列表中的路径须在容器内可访问。平台不自动改写预处理配置和图片列表。

平台默认参数为 `chip=690`、`op_mode=2`、`bit_mode=1`、`quan_scheme=1`、`use_onnx=true`、`stripe_perfmode=1`、`vlc_en=1`。每项任务使用独立临时实验目录调用脚本，仅在退出码正常且 `novaic_output/sdk/nvt_model.bin` 非空时替换目标文件；失败保留原目标文件，日志保存在实验目录。无需数据库迁移。

## RK3588 模型导出

ONNX 模型的“RK3588”入口调用独立脚本 `scripts/model_conversion/rknn/export_rknn.py`。转换器为 `onnx_to_rk3588`，复用转换队列、日志、文件列表和 3588 打包，无需数据库迁移。页面精度默认选中 INT8，可选择 FP16、INT8 或混合量化（INT8 + FP16）。INT8 和混合量化均需选择校准数据集；混合量化使用已验证的 Toolkit 自动混合量化 `auto_hybrid=True`。CLI 使用 `--precision hybrid`；为兼容已有调用，API 和 CLI 省略精度时仍为 FP16。配置在 `config/app.yaml`，默认解释器为 `/mnt/yolo_tool/envs/rknn-env/bin/python`；后端环境不需要安装 RKNN。

可先通过命令行独立导出，例如输入为 RGB、像素除以 255 的 YOLO 模型：

```bash
/mnt/yolo_tool/envs/rknn-env/bin/python -u scripts/model_conversion/rknn/export_rknn.py \
  --onnx /absolute/path/best.onnx \
  --output /absolute/path/best_3588.rknn \
  --precision fp16 --mean 0,0,0 --std 255,255,255 \
  --color-order rgb --resize-mode letterbox
```

INT8 改为 `--precision int8`，并增加 `--dataset-dir /absolute/path/images --max-samples 200`。按文件路径排序选取校准图片，`--max-samples 0` 使用全部图片。脚本重新生成校准清单，不依赖其他平台的 `ref_img_list.txt` 或配置文件。平台仅接收量化数据集 ID，不接收任意服务器目录；旧工作区记录不存在且原数据根目录名称相同时，按数据集目录名映射到当前存储根目录，不修改数据库原记录。

首版支持 float32 ONNX、单输入、NCHW、batch=1、三通道图像。固定输入从 ONNX 读取；动态输入需用 `--input-shape images:1,3,640,640` 指定实际名称和尺寸，不可覆盖模型已固定的维度。多输入及其他布局暂不支持。转换不自动重写 YOLO 输出节点或后处理，部署程序必须匹配导出的输出结构。

预处理公式为 `(pixel - mean) / std`。CLI 默认 mean=0、std=1，分类模型请按实际训练配置填写；界面对未知模型不预填归一化参数。颜色顺序与缩放设置用于生成校准图片，不会把颜色转换或 resize 插入模型；板端必须使用相同的颜色、缩放策略，且避免重复归一化。`letterbox` 为线性插值、居中补边、填充值 114。若业务需要 center crop 等其他预处理，应先准备符合该流程的校准图片。

任务及脚本使用独立临时工作目录，逐步检查工具链返回码；仅成功生成非空 `.rknn` 才发布文件。默认拒绝覆盖，CLI 显式传 `--overwrite` 可覆盖。后端日志位于实验目录，包含工具链版本、参数、输入输出名称、源模型和校准图片 SHA256。转换成功仅表示文件生成成功，板端 Runtime/驱动兼容性和业务精度应另外验证。

安装时使用工具链中匹配 Python 版本的 wheel 与 requirements；ONNX 转换可使用 CPU 版 PyTorch。当前工具目录有 Toolkit2 2.5.0 / CPython 3.12 wheel。板端初始检查发现系统 Runtime 1.6.0、驱动 0.7.2；不要未经验证直接替换生产系统库。

RKNN Toolkit2 2.5.0 初始化仍依赖 `pkg_resources`，需额外安装 `setuptools<81`（约束见 `scripts/model_conversion/rknn/constraints.txt`）；仅 `pip check` 通过不足以确认转换环境可用，需要实际创建 `RKNN()` 并执行转换。

2026-11-12 实测：HGNet 分类模型的 FP16 / INT8 均在系统 Runtime 1.6.0、驱动 0.7.2 上完成推理；单张样本 top-1 与 ONNX 一致，输出余弦相似度分别约 0.99999988 / 0.99949205。这是链路与数值冒烟验证，不代表完整验证集精度验收（INT8 本次仅用 20 张校准图片）。

标准 YOLOv8 `[1,84,8400]` 输出模型在当前 Toolkit2 2.5.0 下触发 `REGTASK ... exceeds the limit`（8191 / 8399），即使 `build()` 返回 0 也会产生错误结果。换 Runtime 2.5.0、关闭优化、改成外部归一化 float32 输入均未解决。脚本现在逐行检查原生编译输出，发现寄存器溢出或 `E RKNN:` 错误即拒绝发布产物，并保留原目标文件。此类模型需使用与板端后处理匹配的 RKNN 专用 ONNX 或另行验证兼容工具链，不能把当前标准 ONNX 直接视为可部署模型。

上述 YOLO 冒烟样本的来源是 `/mnt/yolo_tool/novatek/test_remove_op/yolo/yolov8n.onnx`，输出为 80 类标准检测头；校准图片来自 `detect_6class`。此测试不能替代业务 6 分类 YOLO 的兼容性或精度验证。Toolkit2 2.5.0 在实测正常的 HGNet 模型上也输出 `Unkown op target: 0` 诊断，脚本保留该日志但仅对此条已验证诊断例外处理，其他原生错误仍会拦截。

补测业务 6 分类模型 `.../ultralytics-main-yolov26/runs/detect/detect_6class/yolov8n_20261101_exp/weights/best.onnx`（输出 `[1,10,8400]`）时，Toolkit2 2.5.0 在加载阶段报 `Unsupport onnx opset 20, need <= 19!`。需从原权重重新导出兼容 opset 后继续验证，不能直接改写 ONNX 的版本号。本次未对该业务模型作可部署或精度通过的结论。

### YOLOv8 业务模型适配

RK3588 导出抽屉新增“输出格式”：默认保留原始 ONNX 输出；针对标准 YOLOv8 检测模型，可显式选择“YOLOv8 三尺度检测头（9 输出）”。CLI 对应 `--profile yolov8`，例如：

```bash
/mnt/yolo_tool/envs/rknn-env/bin/python -u scripts/model_conversion/rknn/export_rknn.py \
  --onnx /absolute/path/best.onnx --output /absolute/path/best_3588_fp16.rknn \
  --profile yolov8 --precision fp16 --mean 0,0,0 --std 255,255,255 \
  --color-order rgb --resize-mode letterbox
```

该模式直接读取现有 ONNX，提取 cv2/cv3 三尺度检测头，再用 ONNX 官方版本转换器将提取后的图降至 opset 19（仅在源版本更高时），不直接修改版本号，也不覆盖原模型。模型需固定 NCHW / batch=1，stride 为 8、16、32；不适用于 YOLO26、分割、多输入或无法识别检测头的自定义结构，遇到这些结构明确报错。

每个尺度输出依次为：`boxes`（DFL 分布）、`scores`（类别概率）、`score_sum`（类别概率和，截断到 0～1）。共九个输出，布局为 NCHW。`yolov8_postprocess.py` 的 `decode(outputs)` 将反量化后的浮点输出恢复为原始 `[1,4+类别数,候选框数]` 的 xywh + 类别概率；之后还需业务已有的置信度过滤、按类别 NMS 和 letterbox 坐标还原。INT8 原生输出必须先按各输出张量的 zero-point/scale 反量化，或用 Runtime 的 `want_float=1`。不得把九输出模型直接交给原先单输出模型的后处理。

选择九输出时，脚本拦截 Toolkit 删除常量输出的警告，并在发布前读取最终 `.rknn` 的元数据，检查输出数量、名称、顺序、NCHW 尺寸是否与适配 ONNX 一致。缺少输出或元数据无法验证时，转换失败，保留原目标文件。元数据读取目前支持 Toolkit2 2.5.0 的 RKNN v6 容器，未知版本拒绝通过严格校验。历史九输出转换产物在打包预览和创建时也重新检查输出结构、类别数与 cfg 输入尺寸。保留原始输出模式不增加此约束；这些检查不代替板端推理和精度验证。

训练侧的 P5 分支退化可使用 `scripts/diagnose_yolo_p5.py` 独立诊断，不修改 Ultralytics 源码。用原训练环境的 `python -m torch.distributed.run --standalone --nnodes=1 --nproc_per_node=4` 启动脚本，传入 `--source-root`（训练源码目录）、`--original-args`（原实验 args.yaml）、`--output`（提前创建的新目录）。原训练参数及 600 轮学习率计划保持不变，仅替换输出目录；默认观察 10 轮，或运行满 1 小时后在轮末停止。`--observe-epochs`、`--max-hours` 可调整观察范围；在输出目录创建 `STOP` 文件也会在轮末停止。

诊断记录包括各 rank 的 `rank-*.jsonl`（三尺度正样本分配及目标分数、AMP 是否跳过更新、优化器更新前后的梯度和权重、FP16 转存统计），以及初始化、最佳和最新 FP32 权重快照、逐轮检测头快照。FP32 快照同时保留 live model 和 EMA，保存发生在原训练器的精度转换及非有限值清理之前；这些快照用于取证，不包含完整优化器和随机数状态，不可直接用于 `resume=True`。日志中的目标分配统计按 rank 记录，汇总时将各 rank 的计数及目标分数相加。

针对当前 MuSGD 的分类头三倍学习率，可用 `--cls-lr-multiplier 1` 做单变量对照：仅将分类头参数组的学习率倍率从 3 改为 1，其他组和优化器设置保持不变；省略该参数时完全沿用训练器原行为。实验仍使用原始 `epochs` 调度，观察轮数由 `--observe-epochs` 限制。四卡通信若需禁用 IB，按主机配置在启动前设置 `NCCL_IB_DISABLE=1`；实际环境和诊断脚本哈希会记录到 manifest。

`--disable-amp` 仅将原训练的 `amp` 改为 `False`，可独立验证混合精度的影响；不指定学习率倍率时仍保留原始三倍分类头学习率。`p5_logits` 事件记录 P5 实际输出 dtype、logit 范围，以及同一组 logit 使用 FP32、FP16 计算 sigmoid 的结果；该对比只检查概率表示范围，不等同于重放整个网络的 AMP 计算。

也可先独立执行 `prepare_yolov8_rknn.py --onnx best.onnx --output best_rk3588.onnx`，检查生成的 ONNX 后再以默认 `--profile generic` 转换，避免重复适配。适配方式依据本机 Rockchip YOLOv8 示例的检测头约定，验证记录见 `docs/rknn-business-validation-20261112.json`。

2026-11-12 后续业务验证已完成：直接以 `yolov8n_20261101_exp/weights/best.onnx` 为源，使用 `--profile yolov8` 成功生成 FP16 / INT8，在原有板端 Runtime 1.6.0、驱动 0.7.2 上推理，无需替换系统库。5 张未参与校准的图片上，原 ONNX 有 58 个检测；FP16 的 58 个检测全部匹配，匹配框平均 IoU 0.99424。INT8 用 200 张图片校准后得到 54 个检测，其中 53 个同类别且 IoU≥0.5 的匹配，仍有量化偏差，因此当前优先使用 FP16。上述仅为小样本 ONNX 一致性测试，不是完整验证集 mAP 验收。

验证产物已保存到该实验的 `weights/` 下：`best_rk3588.onnx`、`best_rk3588_fp16.rknn`、`best_rk3588_int8.rknn`、`best_rk3588_postprocess.py`，另有 manifest、validation JSON 和转换日志。原 `best.onnx` 的 SHA256 保持不变。完整记录见仓库 `docs/rknn-business-validation-20261112.json`。


## 海思 3403 昇腾 NNN Docker 转换

`onnx_to_hisi3403_ascend_nnn` 仍调用 `scripts/model_conversion/hisi3403/ascend_nnn/export_nnn_om.sh`，参数、页面和输出路径约定不变。脚本改为使用本机镜像 `hisi3403-nnn-tools:5.20-cpu-gpu-r1` 的 `hisi-tool atc` 入口，宿主机无需 conda。原脚本原样备份为 `export_nnn_om_conda.sh`；本机未安装其 conda 环境，未验证回退。SVP NNN 转换不受此次修改影响。

后端运行用户需要访问 Docker daemon，镜像必须已存在于该 daemon；脚本不会自动拉取镜像。Docker bind mount 要求 daemon 能访问本机模型及临时目录。可通过后端进程环境变量 `HISI3403_DOCKER_IMAGE` 覆盖镜像。配置中的解释器继续为 `/usr/bin/bash`。

每个任务使用独立容器和 `/tmp` 工作目录：模型所在目录与 AIPP 配置只读挂载，容器禁用网络，以宿主机当前 UID/GID 运行，无需设备挂载或 privileged。日志记录镜像 ID、容器名和 ATC 输出；仅编译成功并生成非空 OM 后发布产物。SIGTERM/SIGINT 会移除容器并清理临时目录；后端正常关闭时会发送 SIGTERM。强制 SIGKILL 或主机断电无法执行脚本清理，可通过标签 `mlops.converter=hisi3403-ascend-nnn` 排查遗留容器。

`--dry-run` 只验证输入并打印容器内编译参数，不连接 Docker、不生成 OM。2026-11-15 已使用 HGNET 业务模型实际验证转换成功、错误模型失败不覆盖旧产物，以及编译过程中 SIGTERM 清理容器。记录见 `docs/hisi3403-nnn-docker-validation-20261115.json`。这次验证为编译链路验证，未执行板端精度测试。


### 昇腾 NNN 可选 INT8 校准量化

页面选择“昇腾 NNN”后，可在精度模式选择“不量化”或“INT8 量化（AMCT）”；页面默认选中 INT8 量化，仍可手动选择不量化；API/CLI 省略量化参数时继续保持不量化。INT8 必须选择已上传的量化数据集，使用所选量化数据集的全部图片，按文件名排序，不设置页面校准图片上限。HGNET 预处理说明通过“量化数据集”旁的图标点击查看。CLI 保留 `--max-samples` 兼容历史调用，默认 0 表示全部。

后端通过数据集 ID 解析 `storage_path/images`，校验目录位于配置的量化数据根目录内；不接收用户传入的任意目录。宿主机数据目录只读挂载到 `/calibration`，在容器内依次运行 `prepare_calibration.py`、镜像的 `hisi-tool quantize`（AMCT）和 `hisi-tool atc`。无需 692 专用的 `config/` 或 `ref_img_list.txt`。

当前量化支持 HGNET 单输入 float32 NCHW、batch=1、三通道模型，使用 RGB、Pillow 双线性直接拉伸；归一化读取所选 AIPP 的 `min_chn` 和 `var_reci_chn`。AIPP 尺寸必须与 ONNX 输入尺寸一致，不匹配会失败。AMCT 使用归一化后的输入；ATC 保留 AIPP，部署输入仍按原 AIPP 约定，避免重复归一化。AMCT 不支持量化的算子可能保留浮点，INT8 模式不表示所有算子均为 INT8。

CLI 示例（路径替换为实际值）：
```bash
bash scripts/model_conversion/hisi3403/ascend_nnn/export_nnn_om.sh \
  --model /experiment/best.onnx --input_shape images:1,3,224,224 \
  --quantize true --dataset-dir /datasets/classify_twowheel/images --max-samples 0 \
  --output /experiment/hisi_atc_output_nnn/best
```

最终文件仍为实验目录加页面输入的相对路径。校准 NPZ、量化中间 ONNX 和编译产物都在任务独立临时目录内；成功发布 OM 后清理，失败不覆盖旧产物。任务日志包含图片数量、来源 SHA256 和校准进度。旧 conda 备份保持不变。


### HGNET PTQ 配置与成功实验对齐（任务 121 修复）

量化入口使用项目 `quantize_amct.py`，按 `/opt/hisi3403/experiments/twowheel_b5_20261114_qat/ptq_worker.py` 已成功流程配置：五个 `/stem/` 卷积及一个 Gemm 保持浮点，其余支持的加权算子 INT8；无法识别该 HGNET 结构时明确失败，不静默改变量化范围。ORT intra/inter-op 为 4/1，OMP/OpenBLAS/MKL 为 4；量化容器采用 8 CPU、48 GiB 内存、2 GiB 共享内存。编译量化 ONNX 时使用 `configs/hgnet_int8_ub_off.cfg` 关闭 UBFusion，规避 B5 INT8 ConcatD 融合编译错误。非量化转换不加该配置。

预处理使用与训练一致的 float32 `(RGB / 255 - mean / 255) / (std / 255)` 运算顺序。完整 105 张图片的输入张量与成功 PTQ 实验保存的 NPZ 逐元素一致。量化仍使用所选数据集全部图片。原先“全层量化＋镜像默认线程＋默认融合”流程未完整复用成功实验配置，任务 121 因此在原生 AMCT 校准发生段错误；限制为单线程可完成校准，但随后仍遇到融合编译失败，不作为正式方案。

按上述成功实验配置，失败任务相同的车辆特殊分类 HGNET B5 模型及完整 105 张图片已重新编译成功，OM 核实为 126 个 INT8、6 个 FP16 加权算子。见 `docs/hisi3403-nnn-task121-fix-20261115.json`。本次未重跑板端精度，不能将两轮车模型的历史准确率视为此车辆特殊分类模型的准确率。


量化数据集的 `storage_path` 在数据库中保存相对目录名，运行时按配置中的
`quantization_dataset.storage_root` 解析；API 仍返回当前机器的实际路径。
启动迁移会将已有的标准绝对路径转换为目录名。迁移项目时请同时复制量化数据目录，
并保持其目录名称；导出或读取图片清单时会根据当前图片重新生成 `ref_img_list.txt`。
转换任务执行前也会重新解析量化数据集路径，避免排队任务继续使用迁移前的路径。

## 海思 3403 SVP Docker PTQ / QAT

SVP 入口仍为 `scripts/model_conversion/hisi3403/svp_nnn/export_svpnnn_om.sh`，现使用本机镜像 `hisi3403-svp-tools:6.10-b600-cpu-gpu-r1`（SVP ATC 6.10.t01spc030b600、AMCT PyTorch 1.1.10.9）。后端用户需有 Docker 访问权限；环境变量 `HISI3403_SVP_DOCKER_IMAGE` 可覆盖镜像。不自动拉取镜像，不依赖宿主机 Conda、ONNX 或 ATC。

页面“海思 SVP_NNN”新增量化方式：

- **PTQ**：普通浮点 ONNX + 校准数据集 + AIPP，由 SVP ATC 校准和编译。默认保持原转换的 `compile_mode=6` 并原样传递；也可选工具帮助中列出的 `0`（INT8）和 `1`（INT16）。Docker ATC 已实测接受 `6` 并生成 OM，不将其自动映射成 `0`，不假定二者等价。未传 `quantization_method` 的旧请求保持 PTQ。
- **QAT**：选择同版本 SVP AMCT 导出的 `*_deploy_model.onnx`，填写配套 `*_quant_param_record.txt` 在实验目录内的相对路径。无需校准数据集，参数通过 `--gfpq_param_file` 交给 ATC。不传 PTQ 校准/精度覆盖参数，不重新量化或训练。普通浮点、fake-quant、NNN AMCT 及任意第三方 Q/DQ ONNX 不能当成配套 SVP QAT 产物。

QAT 默认不插入 AIPP，板端须提供与训练一致的预处理后输入；如需要图片输入，可明确选择与训练预处理一致的 YOLO/HGNET AIPP。图片 PTQ 必须使用 AIPP。移除了 b600 不识别的旧 `aipp_mode` 字段，其余通道顺序和归一化参数不变。

API 新参数为 `quantization_method: "ptq" | "qat"`、`gfpq_param_file: "weights/model_quant_param_record.txt"`。QAT 参数路径保存为相对路径，创建任务和执行时均校验不得越出实验目录，无需数据库迁移。

```bash
# 在 backend 目录运行；校准图片须位于列表所在目录内（可在子目录）。
bash scripts/model_conversion/hisi3403/svp_nnn/export_svpnnn_om.sh \
  --model /experiment/weights/best.onnx --image_list /datasets/example/ref_img_list.txt \
  --input_shape images:1,3,224,224 \
  --insert_op_conf scripts/model_conversion/hisi3403/svp_nnn/configs/insert_op_hgnet.cfg \
  --output /experiment/output/model_ptq

bash scripts/model_conversion/hisi3403/svp_nnn/export_svpnnn_om.sh \
  --quantization_method qat --model /experiment/weights/model_deploy_model.onnx \
  --gfpq_param_file /experiment/weights/model_quant_param_record.txt \
  --insert_op_conf none --output /experiment/output/model_qat
```

模型、参数和校准数据只读挂载；校准列表在临时目录内改写成容器路径，不修改原始列表。图片路径不能包含空白，Docker 挂载路径不能包含逗号。容器内读取实际 ONNX 输入名和形状；动态输入须显式填写形状。

每个任务独立容器及临时目录，禁用网络，使用调用用户 UID/GID，限制 8 CPU/2 GiB shm，不设置 `--memory` 或 `--memory-swap`，内存由宿主机管理，不挂载 GPU、不使用特权模式。仅成功生成非空 OM 后原子替换目标；失败或 SIGTERM/SIGINT 清理容器及临时目录，保留旧 OM。`--dry-run` 只检查主机参数并预览命令，不连接 Docker，模型内容在实际执行时校验。

已用镜像的小型浮点模型和合成图片验证 PTQ，并用已完成 AMCT QAT 的配套模型及参数验证 QAT 编译。这是工具链验收，未做业务模型精度和板端性能测试。本次仅切换 SVP；昇腾 NNN 镜像配置另行处理。

## 昇腾 310P 模型导出

实验详情 → 模型产物 → ONNX 行“导出模型” → “昇腾 310P”。自动读取模型实际输入名与形状；动态维度需填写具体正整数。当前支持单个四维 NCHW 浮点输入，默认目标 `Ascend310P3`，也可选择 `Ascend310P1`；部署前确认实际芯片及运行端版本。

首版为普通浮点编译，无需校准数据集。页面支持 `--precision_mode_v2=mixed_float16|fp16`，默认 `mixed_float16`（已实际编译验证），不显示 `origin`（当前 310P3 FP32 Conv 样例不支持）；输出数据类型独立选择保持原模型、FP32 或 FP16。保留原 ONNX 输出结构；AIPP 可选不插入、YOLO 和 HGNetV2。默认不插入，避免已有部署流程或模型内预处理被重复执行；检测解码和 NMS 仍由部署端处理。页面可预览命令，预览不创建任务。单流优化 `--enable_single_stream=true` 和小通道优化 `--enable_small_channel=1` 默认启用，可分别关闭。

后端转换器为 `onnx_to_ascend310p`，沿用实验转换 API、队列、状态、日志和产物列表。默认输出 `ascend310p_output/best.om`，需要明确勾选才能覆盖已有文件。日志保存在输出目录，包含任务 ID、镜像 ID、源模型 SHA256 和实际 ATC 参数。

使用 `scripts/model_conversion/ascend310p3/export_om.sh`，镜像从 `model_conversion.converters.onnx_to_ascend310p.docker_image` 读取，当前为 `ascend310p-tools:cann9.2.1-amct0.24.1-r1`。镜像准备与验收见该目录下的 `docker/README.md`。无需修改数据库结构。

每个任务使用独立 Docker 容器、临时目录和调用用户 UID/GID；输入只读，网络禁用，不挂载 NPU/GPU，不设置内存上限。支持模型同目录及子目录的外部权重，拒绝越出挂载目录的引用。失败或取消会清理容器及临时文件，成功生成非空 OM 后发布，不覆盖源 ONNX。

CLI 示例（从 backend 目录执行）：

```bash
bash scripts/model_conversion/ascend310p3/export_om.sh \
  --model /experiment/weights/best.onnx --input_shape images:1,3,640,640 \
  --soc_version Ascend310P3 --precision_mode_v2 fp16 \
  --output /experiment/ascend310p_output/best
```

实际小模型已通过新导出脚本在 Docker 内生成 OM。业务精度和目标 310P 实机加载仍需单独验收；当前页面未开放 INT8 PTQ/QAT。


310P 页面通过 `insert_op_conf` 直接选择配置文件：`none`、`insert_op_yolo.cfg`、`insert_op_hgnet.cfg`。两个文件维护在 `scripts/model_conversion/ascend310p3/configs/`。后端只接受这些文件名，CLI 支持 `--insert_op_conf /path/to/file.cfg`。选中的文件作为单个只读挂载直接交给 ATC，例如 `--insert_op_conf=/config/insert_op_yolo.cfg`。

不生成临时 AIPP 配置、不更新文件宽高、不覆盖 R/B 通道交换或归一化参数。310P 的 YOLO、HGNetV2 配置均不固定宽高，关闭 crop/padding 后由 ATC 采用模型输入 Shape 的尺寸。自定义配置中宽高省略或为 0 时同样采用模型尺寸；显式填写非零尺寸时仍须与输入 Shape 一致，开启 crop/padding 时不得省略尺寸或填 0。均采用 RGB888_U8 输入格式并启用 R/B 交换，即部署端提供 BGR uint8 HWC 图片，AIPP 输出 RGB。省略尺寸不代表动态分辨率或自动缩放。具体行为始终以文件内容为准，页面不再单独提供通道覆盖选项。

- `insert_op_yolo.cfg`：默认 `RGB / 255`；部署端仍完成与训练一致的 letterbox/缩放。
- `insert_op_hgnet.cfg`：默认 `(RGB - [123.675,116.28,103.53]) / [58.395,57.12,57.375]`。仅适用于采用该归一化的模型，部署端先完成缩放/裁剪。
- 不插入：部署端按原 ONNX 输入约定准备预处理后的 NCHW 浮点张量。

开启 AIPP 时，仅支持 batch=1、三通道。输入为已解码、已处理到目标尺寸的 uint8 HWC 像素，不是 JPEG/PNG 文件或 NCHW 浮点张量；不要重复归一化。模型内已包含预处理时应选择不插入。AIPP 不承担这里的缩放、letterbox、裁剪或后处理。业务模型精度需另行实机验证。

### 310P 混合精度与 ONNX Opset

页面、API 和 CLI 新任务默认 `mixed_float16`，可在页面选择纯 FP16；API 保留旧的 origin 参数兼容性。混合精度不等于 INT8 量化，不需要校准图片。

任务 160 失败原因为 Opset 20 的 Conv/Sigmoid 等算子没有 ATC 解析插件，与精度模式无关。同一 best.pt 重新导出 Opset 17 后再验证。重新导出应使用新文件名并保留原 ONNX，不能直接修改 opset_import 的版本号。导出 ONNX 页面保留全局默认行为，并增加 310P Opset 17 提示，避免影响其他平台。

## 人工确认发布到 CORENOC

权重包管理的“更多 → 发布到 CORENOC”用于登记模型权重目录元数据。它不会上传权重文件，也不代表设备已经升级；FTP 上传仍是独立操作。接收端须支持设备实际使用的 `.bin` 和 `.weights` 入口。

### 独立连接配置

`config/app.yaml` 只保留功能开关和配置文件路径：

```yaml
corenoc:
  enabled: true
  config_file: "./corenoc.yaml"
```

`config_file` 相对路径以当前 `app.yaml` 所在目录为基准，与进程工作目录无关。正式连接配置文件为 `config/corenoc.yaml`，填写各项目的 `name`、`base_url`、`token` 和允许的 `platforms`。项目键是稳定标识，不能用更换地址的方式将旧项目键复用于其他项目。`base_url` 可包含反向代理路径前缀，不能包含凭据、查询参数或片段，后端统一追加 `/api/integrations/model-weight-catalog/releases`。

令牌直接填写在正式的 `config/corenoc.yaml` 中，例如：

```yaml
projects:
  corenoc:
    name: "CORENOC"
    enabled: true
    base_url: "http://192.168.1.192:35173"
    allow_http: true
    token: "<integration-token>"
    platforms: [ARM-HS3403, ARM-NT530, ARM-NT692, ARM-TQ3588, ARM-YS3588, X86-CentOS, X86-Ubuntu, X86-RedHat]
```

`token` 填写令牌本身，不添加 `Bearer ` 前缀；接收端 `MODEL_WEIGHT_INTEGRATION_TOKEN` 与这里的值保持一致。该文件已加入 Git 忽略，权限为 `0600`。令牌不进入 API 响应、数据库快照或日志，发布批次仅保存配置引用。修改后重启后端生效；启用时缺少有效令牌会明确阻止启动，关闭功能时不要求独立配置文件存在。此前的 `token_env` 和可选 `env_file` 方式继续兼容，但当前部署不再需要 `corenoc.env`；同时配置 `token` 和 `token_env` 时优先使用 `token`。


默认连接超时为 5 秒、读取超时为 30 秒，每轮最多发送 5 次（含首次发送）。连接默认要求 HTTPS 并校验证书，不跟随重定向。当前项目按部署地址配置 `base_url: "http://192.168.1.192:35173"` 和 `allow_http: true`，最终接口为 `POST http://192.168.1.192:35173/api/integrations/model-weight-catalog/releases`；其他项目使用 HTTP 时也须显式开启该选项。启动会自动迁移并新增 `corenoc_previews`、`corenoc_releases`、`corenoc_attempts` 三张表；发送任务保存在数据库，独立于训练任务调度器开关。

### 发布操作与字段

1. 从一个已打包权重包打开发布抽屉，选择目标项目和已验证适用的设备平台。
2. 核对稳定模型标识、中文名、FTP 发布路径、实际训练日期和时间，填写必要的修正备注。类型由包的模型类型映射为 `detector`、`classifier`、`segmenter` 或 `other`；入口从包的配置快照读取。
3. 点击“校验并预览发布内容”。后端校验压缩包 SHA256，并直接读取归档中的最终模型计算 MD5；不读取可能已变化的实验源文件，也不解压到磁盘。历史包缺少模型 MD5 时从归档计算。
4. 核对预览的目标、平台、MD5 和训练时间，勾选人工确认后提交。预览有效期为 15 分钟，目标配置或包内容变化后须重新预览。
5. 在“发布记录”查看各项目接收结果、冻结请求和逐次发送记录。目录成功登记后保留原始 CORENOC 接收时间、新增数、已有数及幂等回执标记。

新增的 `ftp_path` 为可选字段：默认使用该权重包已上传的 FTP 路径（当前上传的是 `.tgz` 包），可以在发布前改填实际发布文件的路径。只填写以 `/` 开头、包含文件名的路径，不包含 FTP 主机、账号、密码或 URL，最多 1024 字符。未上传时默认留空。空值按协议保留接收端已登记路径；可通过新批次补填历史空路径，但同一模型、平台和 MD5 已登记的非空路径不能更改。FTP 状态或来源路径在预览后发生变化时，需要重新预览；已确认批次和历史重试仍沿用原 JSON，不会自动补写新字段。

打包时优先使用 `results.png` 的文件时间，没有时使用 `results.csv` 的文件时间；两者均不存在时才提示缺少训练结束时间。该时间只作为待核实值。文件复制或迁移可能改变文件时间，发布人员应核实实际训练时间；提交给 CORENOC 的日期和时分秒均为北京时间（UTC+8），不使用打包时间代替。确认记录保留原始文件时间、确认后的日期时间和备注。当前系统没有登录身份来源，审计记录保存确认时间、请求来源地址和请求 ID，不将填写姓名视作已认证身份。

平台映射：`3403 → ARM-HS3403`、`530 → ARM-NT530`、`692 → ARM-NT692`；`3588` 人工选择 TQ3588 / YS3588，`x86` 人工选择 CentOS / Ubuntu / RedHat。页面同时按目标项目允许的平台过滤，不自动将一份权重发布到所有候选设备。`ascend310p` 暂无协议枚举，不能发布。

### 幂等、恢复与保护

人工确认后每个目标项目产生独立批次。双击或重复确认相同内容会复用已有任务。发送始终使用冻结的请求 ID 和 JSON；确认凭据本身也可以在本地请求超时后重放。任务使用数据库租约认领，进程中断后租约到期可恢复，旧进程不能覆盖新进程的结果。

- HTTP 200 只有在回执批次 ID、接收时间及计数通过校验后才视为成功。
- 连接中断、超时、无效成功回执、408 和 5xx 显示“结果待确认”，沿用原批次退避重试。
- 429 遵循 `Retry-After`；已有自动重试安排时不能通过人工按钮提前绕过等待。
- 自动尝试耗尽后保留未明确结果的任务，可人工继续重试原批次。
- 401 / 403 暂停，配置有效令牌或修正接收端权限后重试原批次。
- 409 / 422 等明确拒绝停止重试，核对训练元数据和 FTP 路径等字段后重新预览、确认新内容，生成新批次；413 提示减少平台后拆分为新批次。首版每包每项目最多 8 项，低于协议的 200 项限制，并额外检查 256 KiB 大小。
- 目标项目停用、地址、凭据配置引用或平台范围不再匹配时暂停旧任务，禁止静默改投。原配置引用下轮换令牌值不会改变目标。
- 已确认且排队中、发送中、结果待确认、暂停或成功的权重包禁止原地覆盖和删除。新版本使用新包名；明确拒绝的历史发布记录仍予保留。

CORENOC 按实际训练日期和时间选择公司基准，补传历史权重成功不一定成为最新基准。当前协议没有撤回发布接口。

后端接口（相对应用 API 前缀）：

| 接口 | 用途 |
|---|---|
| `GET /weight-packages/{id}/corenoc/options` | 项目候选与待核实默认值，不返回令牌 |
| `POST /weight-packages/{id}/corenoc/preview` | 校验并冻结待确认请求 |
| `POST /weight-packages/{id}/corenoc/releases` | 提交 `preview_token` 和 `confirmed: true`，创建持久化任务 |
| `GET /weight-packages/{id}/corenoc/releases` | 发布历史与发送记录 |
| `POST /weight-packages/{id}/corenoc/releases/{release_id}/retry` | 将原批次加入人工重试队列 |

联调排查：发布记录会保留脱敏后的接收端具体校验信息，并显示条目位置；不会保存原始响应、输入回显或令牌。例如出现 `items.0.entry_name` 和 `\.bin$` 的约束提示，表示当前接收端仍只接受 `.bin` 入口。需要接收端将入口规则更新为同时支持 `.bin`、`.weights` 并部署，保持设备实际入口名。2026-12-08 对 `192.168.1.192:35173` 的诊断已确认该旧约束仍在线；诊断批次校验失败，没有登记权重。
