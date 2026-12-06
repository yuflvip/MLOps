# 310P CANN + AMCT ONNX 固定镜像

镜像：`ascend310p-tools:cann9.2.1-amct0.24.1-r1`。

从固定 digest 的官方 CANN 9.2.1 310P 基础镜像构建，安装 AMCT ONNX 0.24.1、ONNX 1.18.0、ONNX Runtime 1.20.0，并用原厂源码重新编译 CPU 自定义算子。保留基础镜像的 Python 3.12.16、NumPy 2.5.4 和 CANN 工具环境。`requirements-amct.txt` 锁定相对基础镜像新增/升级的依赖，其余版本记录在镜像内 `/opt/mlops/python-freeze.txt`。

原 `310p` 容器保持停止状态，原基础镜像不覆盖。另存的 `mlops-ascend310p-amct-source:20261125` 是原容器恢复快照；正式 Dockerfile 不引用它，重新构建无需启动原容器或快照。

## 构建输入

`artifacts/` 不提交到 Git；本机已保存完整构建材料：

- 原厂 `amct_onnx-0.24.1-py3-none-linux_x86_64.whl`。
- 原厂自定义算子源码 `amct_onnx_op.tar.gz`。
- `ort-headers/`：原容器编译时使用的 ONNX Runtime 1.20.0 头文件，包括手动补齐的 `onnxruntime_float16.h`，避免构建时依赖 GitHub 下载。
- `wheelhouse/`：`requirements-amct.txt` 对应的完整 wheel 文件。

原厂材料来源：`/mnt/workspace/Ascend-cann-amct_9.2.1_linux-x86_64/amct_onnx/`。
`source-sha256.json` 记录每个输入文件的 SHA256；Docker 构建会验证。
请连同 artifacts 保存构建目录；仅克隆 Git 源码不能获得原厂二进制或公共依赖 wheel。

## 构建

在当前目录执行：

```bash
docker build --network=none --pull=false --progress=plain \
  -t ascend310p-tools:cann9.2.1-amct0.24.1-r1 .
```

本机基础镜像已存在，构建全程断网。迁移到另一台机器时需先准备相同 digest 的基础镜像和完整 artifacts。
正式镜像已自带 AMCT、依赖和自定义算子库，运行时无需挂载上述构建材料。

## 使用

```bash
# 默认显示实际包版本，并在 ORT 中加载 AMCT 自定义算子库。
docker run --rm --network none ascend310p-tools:cann9.2.1-amct0.24.1-r1

# AMCT CLI / ATC。继承基础镜像的环境初始化入口。
docker run --rm --network none ascend310p-tools:cann9.2.1-amct0.24.1-r1 amct_onnx calibration --help
docker run --rm --network none ascend310p-tools:cann9.2.1-amct0.24.1-r1 atc --help
```

业务模型和数据按需要只读挂载到 `/inputs`，结果目录挂载到 `/outputs`。不挂载宿主机 Python、AMCT 或 CANN 目录。不设置容器内存上限，不要求 NPU/GPU 设备或 privileged 模式。

## 验收

```bash
mkdir -p validation-output
docker run --rm --network none \
  --mount "type=bind,src=$(pwd)/validation-output,dst=/outputs" \
  ascend310p-tools:cann9.2.1-amct0.24.1-r1 \
  python3 /opt/mlops/smoke.py --output /outputs/smoke
```

`smoke` 目录必须不存在。脚本生成固定种子的小型 Conv/Relu/Pool ONNX，使用 4 个 FP32 二进制 batch 校准，调用 AMCT 导出部署模型，检查仿真输出（如生成），再调用 ATC 编译 Ascend310P3 OM；日志及结果在输出目录。只挂载输出目录，检验量化工具确实在新镜像内。

这属于 CPU 量化与离线编译验收，不等于 310P 实机加载或业务精度验收。尚未接入 MLOps 页面和后端转换器。

基础镜像自带的部分调试/可视化/训练工具存在缺少可选依赖或版本约束冲突，原容器也存在；本镜像不将全环境 `pip check` 通过作为验收声明，验收范围为 AMCT、ORT 自定义算子和 ATC 转换链路。
