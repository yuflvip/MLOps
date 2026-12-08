import asyncio
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import shutil
import tempfile
from typing import Any

from sqlalchemy import select

from app.infrastructure.config.settings import ModelConversionSettings
from app.infrastructure.db.models import ExpModel, ModelConversionModel, QuantizationDatasetModel
from app.infrastructure.quantization_paths import resolve_dataset_directory, images_directory, ensure_image_list


class LocalModelConversionScheduler:
    def __init__(
        self,
        *,
        session_factory,
        settings: ModelConversionSettings,
        log_dir: Path,
        quantization_storage_root: Path | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._log_dir = log_dir
        self._quantization_storage_root = quantization_storage_root
        self._semaphore = asyncio.Semaphore(settings.max_concurrency)
        self._tasks: set[asyncio.Task] = set()
        self._scheduled_ids: set[int] = set()
        self._processes: dict[int, asyncio.subprocess.Process] = {}
        self._closing = False

    async def start(self) -> None:
        self._log_dir.mkdir(parents=True, exist_ok=True)
        session = self._session_factory()
        try:
            running = list(
                session.scalars(
                    select(ModelConversionModel).where(
                        ModelConversionModel.status == "running"
                    )
                )
            )
            now = datetime.now(timezone.utc)
            for item in running:
                item.status = "failed"
                item.finished_at = now
                item.error_message = "Backend restarted while conversion was running"
            queued_ids = list(
                session.scalars(
                    select(ModelConversionModel.id).where(
                        ModelConversionModel.status == "queued"
                    )
                )
            )
            session.commit()
        finally:
            session.close()
        for conversion_id in queued_ids:
            self.submit(conversion_id)

    def submit(self, conversion_id: int) -> None:
        if self._closing or conversion_id in self._scheduled_ids:
            return
        task = asyncio.create_task(self._run(conversion_id))
        self._scheduled_ids.add(conversion_id)
        self._tasks.add(task)
        task.add_done_callback(
            lambda completed, item_id=conversion_id: self._discard_task(
                completed, item_id
            )
        )

    async def shutdown(self) -> None:
        self._closing = True
        for process in self._processes.values():
            if process.returncode is None:
                process.terminate()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def _discard_task(self, task: asyncio.Task, conversion_id: int) -> None:
        self._tasks.discard(task)
        self._scheduled_ids.discard(conversion_id)

    async def _run(self, conversion_id: int) -> None:
        async with self._semaphore:
            if self._closing:
                return
            session = self._session_factory()
            process_output_path: Path | None = None
            process_source_path: Path | None = None
            novatek_work = None
            rknn_work = None
            try:
                item = session.get(ModelConversionModel, conversion_id)
                if item is None or item.status != "queued":
                    return
                exp = session.get(ExpModel, item.exp_id)
                if exp is None:
                    raise RuntimeError("Experiment record was not found")
                runtime = self._settings.converters.get(item.converter_code)
                if runtime is None or not runtime.enabled:
                    raise RuntimeError(
                        "Converter '%s' is not enabled" % item.converter_code
                    )

                root = Path(exp.resolved_path).resolve()
                source_path = (root / item.source_file).resolve()
                output_path = (root / item.output_file).resolve()
                if not source_path.is_relative_to(root) or not source_path.is_file():
                    raise RuntimeError("Source model file was not found")
                if not output_path.is_relative_to(root):
                    raise RuntimeError("Output file must be under the experiment directory")
                output_path.parent.mkdir(parents=True, exist_ok=True)
                process_output_path = output_path.with_name(
                    ".%s.conversion-%s.%s"
                    % (output_path.stem, item.id, item.target_format)
                )
                process_output_path.unlink(missing_ok=True)

                command_source_path = source_path
                if item.converter_code == "yolo_to_onnx":
                    process_source_path = process_output_path.with_suffix(
                        source_path.suffix
                    )
                    process_source_path.unlink(missing_ok=True)
                    try:
                        os.link(source_path, process_source_path)
                    except OSError:
                        shutil.copy2(source_path, process_source_path)
                    command_source_path = process_source_path

                if item.converter_code == "onnx_to_novatek692":
                    novatek_work = tempfile.TemporaryDirectory(prefix="mlops-692-")
                    command_source_path = Path(novatek_work.name) / "best.onnx"
                    shutil.copy2(source_path, command_source_path)

                if item.converter_code in {
                    "onnx_to_ascend310p",
                    "onnx_to_rk3588",
                    "onnx_to_novatek692",
                    "onnx_to_hisi3403",
                    "onnx_to_hisi3403_ascend_nnn",
                }:
                    log_suffix = (
                        "haisi3403"
                        if item.converter_code == "onnx_to_hisi3403"
                        else "haisi3403-ascend-nnn"
                    )
                    if item.converter_code == "onnx_to_novatek692":
                        log_suffix = "novatek692-%s" % item.id
                    if item.converter_code == "onnx_to_ascend310p":
                        log_suffix = "ascend310p-%s" % item.id
                    if item.converter_code == "onnx_to_rk3588":
                        log_suffix = "rk3588-%s" % item.id
                    log_path = output_path.with_name(
                        "%s.onnx-%s.log" % (output_path.stem, log_suffix)
                    )
                    stored_log_path = log_path.relative_to(root).as_posix()
                    log_mode = "wb"
                else:
                    log_path = self._log_dir / ("%s.log" % item.id)
                    stored_log_path = str(log_path)
                    log_mode = "ab"
                log_path.parent.mkdir(parents=True, exist_ok=True)
                item.status = "running"
                item.started_at = datetime.now(timezone.utc)
                item.log_path = stored_log_path
                item.error_message = None
                session.commit()

                params = json.loads(item.params_json or "{}")
                params = self._refresh_calibration_paths(session, item.converter_code, params)
                item.params_json = json.dumps(params, ensure_ascii=False)
                session.commit()
                command_params = dict(params)
                if item.converter_code == "onnx_to_hisi3403" and params.get("quantization_method") == "qat":
                    relative = Path(params["gfpq_param_file"])
                    record = (root / relative).resolve()
                    if relative.is_absolute() or not record.is_relative_to(root) or not record.is_file():
                        raise RuntimeError("QAT 量化参数文件不存在或超出实验目录")
                    command_params["gfpq_param_file"] = str(record)
                command = self._build_command(
                    converter_code=item.converter_code,
                    runtime=runtime,
                    source_path=command_source_path,
                    output_path=process_output_path,
                    params=command_params,
                )
                with log_path.open(log_mode) as log_handle:
                    header = (
                        "转换任务ID: %s\n"
                        "开始时间: %s\n"
                        "源模型: %s\n"
                        "目标模型: %s\n"
                        "执行命令: %s\n\n"
                        % (
                            item.id,
                            item.started_at.isoformat(),
                            source_path,
                            output_path,
                            shlex.join(command),
                        )
                    )
                    log_handle.write(header.encode("utf-8"))
                    log_handle.flush()
                    working_dir = runtime.working_dir
                    if item.converter_code == "onnx_to_rk3588":
                        rknn_work = tempfile.TemporaryDirectory(prefix="mlops-rknn-")
                        working_dir = rknn_work.name
                    process = await asyncio.create_subprocess_exec(
                        *command,
                        cwd=working_dir,
                        stdout=log_handle,
                        stderr=asyncio.subprocess.STDOUT,
                    )
                    self._processes[item.id] = process
                    return_code = await process.wait()
                    self._processes.pop(item.id, None)

                if return_code == 0 and novatek_work is not None:
                    compiled = Path(novatek_work.name) / "novaic_output/sdk/nvt_model.bin"
                    if not compiled.is_file() or compiled.stat().st_size == 0:
                        raise RuntimeError("编译器未生成非空 sdk/nvt_model.bin，请查看转换日志")
                    shutil.copy2(compiled, process_output_path)

                session.refresh(item)
                item.finished_at = datetime.now(timezone.utc)
                params = json.loads(item.params_json or "{}")
                if return_code == 0 and params.get("dry_run"):
                    process_output_path.unlink(missing_ok=True)
                    item.status = "succeeded"
                    item.result_files_json = "[]"
                elif (return_code == 0 and process_output_path.is_file()
                      and process_output_path.stat().st_size > 0):
                    process_output_path.replace(output_path)
                    item.status = "succeeded"
                    item.result_files_json = json.dumps(
                        [item.output_file], ensure_ascii=True
                    )
                else:
                    process_output_path.unlink(missing_ok=True)
                    item.status = "failed"
                    item.error_message = self._failure_message(
                        log_path, return_code=return_code
                    )
                session.commit()
            except Exception as exc:
                session.rollback()
                if process_output_path is not None:
                    process_output_path.unlink(missing_ok=True)
                self._mark_failed(conversion_id, str(exc))
            finally:
                if rknn_work is not None:
                    rknn_work.cleanup()
                if novatek_work is not None:
                    novatek_work.cleanup()
                if process_source_path is not None:
                    process_source_path.unlink(missing_ok=True)
                self._processes.pop(conversion_id, None)
                session.close()

    def _refresh_calibration_paths(self, session, converter_code, params):
        root = self._quantization_storage_root
        if root is None:
            return params
        params = dict(params)
        if converter_code == "onnx_to_novatek692":
            if params.get("quantization_dataset_id") is not None:
                dataset = session.get(QuantizationDatasetModel, params["quantization_dataset_id"])
                if dataset is None:
                    raise RuntimeError("量化数据集不存在")
                directory = resolve_dataset_directory(dataset.storage_path, root)
            else:
                directory = resolve_dataset_directory(params["model_family"], root)
            ensure_image_list(directory)
            params["quant_dir"] = str(directory)
        elif (converter_code == "onnx_to_hisi3403" and params.get("quantization_method", "ptq") == "ptq" or
              converter_code == "onnx_to_rk3588" and params.get("precision") in ("int8", "hybrid") or
              converter_code == "onnx_to_hisi3403_ascend_nnn" and params.get("quantize")):
            dataset = session.get(QuantizationDatasetModel, params.get("quantization_dataset_id"))
            if dataset is None:
                raise RuntimeError("量化数据集不存在")
            directory = resolve_dataset_directory(dataset.storage_path, root)
            if converter_code == "onnx_to_hisi3403":
                params["image_list_path"] = str(ensure_image_list(directory))
            else:
                images = images_directory(directory)
                if not images.is_dir():
                    raise RuntimeError("量化图片目录不存在")
                params["dataset_dir"] = str(images)
        return params

    def _build_command(
        self,
        *,
        converter_code: str,
        runtime,
        source_path: Path,
        output_path: Path,
        params: dict[str, Any],
    ) -> list[str]:
        if converter_code == "onnx_to_ascend310p":
            command = [runtime.python_path, runtime.script_path,
                       "--model", str(source_path), "--output", str(output_path.with_suffix("")),
                       "--image", runtime.docker_image]
            for key in ("input_shape", "soc_version", "precision_mode_v2"):
                command.extend(["--" + key, params[key]])
            config_name = params.get("insert_op_conf")
            if config_name is None:
                # Explicitly reject incompatible legacy channel overrides; never rewrite a config.
                profile = params.get("aipp_profile", "none")
                config_name = {"none": "none", "yolo": "insert_op_yolo.cfg", "hgnet": "insert_op_hgnet.cfg"}.get(profile)
                if profile != "none" and params.get("aipp_input_order", "bgr") != "bgr":
                    raise RuntimeError("旧任务指定了 RGB 通道，请在页面重新选择实际配置文件")
            if config_name not in ("none", "insert_op_yolo.cfg", "insert_op_hgnet.cfg"):
                raise RuntimeError("不支持的 310P AIPP 配置文件")
            if config_name != "none":
                config = Path(runtime.script_path).parent / "configs" / config_name
                if not config.is_file():
                    raise RuntimeError("AIPP 配置文件不存在: " + config_name)
                command.extend(["--insert_op_conf", str(config)])
            command.extend(["--enable_single_stream", str(params.get("enable_single_stream", True)).lower(),
                            "--enable_small_channel", str(params.get("enable_small_channel", 1))])
            if params.get("output_type"):
                command.extend(["--output_type", params["output_type"]])
            if params.get("dry_run"):
                command.append("--dry-run")
            return command
        if converter_code == "onnx_to_rk3588":
            command = [runtime.python_path, "-u", runtime.script_path,
                       "--onnx", str(source_path), "--output", str(output_path),
                       "--target-platform", "rk3588"]
            command.extend(["--profile", params.get("profile", "generic")])
            for key in ("precision", "color_order", "resize_mode", "max_samples"):
                command.extend(["--" + key.replace("_", "-"), str(params[key])])
            for key in ("mean", "std"):
                command.append("--%s=%s" % (key, ",".join(str(x) for x in params[key])))
            for key in ("input_shape", "dataset_dir"):
                if params.get(key):
                    command.extend(["--" + key.replace("_", "-"), params[key]])
            return command
        if converter_code == "onnx_to_novatek692":
            command = [runtime.python_path, runtime.script_path,
                       "--exp-dir", str(source_path.parent), "--model", source_path.name,
                       "--quant-dir", params["quant_dir"],
                       "--tool-dir", runtime.tool_dir, "--image", runtime.docker_image]
            for key in ("chip", "op_mode", "bit_mode", "quan_scheme", "stripe_perfmode", "vlc_en"):
                command.extend(["--" + key.replace("_", "-"), str(params[key])])
            command.extend(["--use-onnx", str(params["use_onnx"]).lower()])
            return command
        if converter_code == "onnx_to_hisi3403":
            return self._build_hisi3403_command(
                runtime=runtime,
                source_path=source_path,
                output_path=output_path,
                params=params,
            )
        if converter_code == "onnx_to_hisi3403_ascend_nnn":
            return self._build_ascend_nnn_command(
                runtime=runtime,
                source_path=source_path,
                output_path=output_path,
                params=params,
            )
        if converter_code == "yolo_to_onnx":
            return self._build_yolo_command(
                runtime=runtime,
                source_path=source_path,
                params=params,
            )
        command = [
            runtime.python_path,
            runtime.script_path,
            "--format",
            "onnx",
            "--model",
            str(source_path),
            "--output",
            str(output_path),
            "--device",
            str(params["device"]),
            "--imgsz",
            str(params["imgsz"]),
            "--opset",
            str(params["opset"]),
        ]
        if params.get("simplify"):
            command.append("--simplify")
        if params.get("dynamo"):
            command.append("--dynamo")
        return command

    def _build_yolo_command(
        self, *, runtime, source_path: Path, params: dict[str, Any]
    ) -> list[str]:
        command = [
            runtime.python_path,
            "export",
            "model=%s" % source_path,
            "format=onnx",
            "imgsz=%s" % params["imgsz"],
            "end2end=%s" % str(params["end2end"]),
        ]
        if params.get("opset") is not None:
            command.append("opset=%s" % params["opset"])
        return command

    def _build_hisi3403_command(
        self, *, runtime, source_path: Path, output_path: Path, params: dict[str, Any]
    ) -> list[str]:
        method = params.get("quantization_method", "ptq")
        if method not in {"ptq", "qat"}:
            raise RuntimeError("不支持的 SVP 量化方式")
        input_option = "--gfpq_param_file" if method == "qat" else "--image_list"
        input_path = Path(params["gfpq_param_file" if method == "qat" else "image_list_path"])
        if not input_path.is_file():
            raise RuntimeError("SVP 量化输入文件不存在")
        config_name = params["insert_op_conf"]
        insert_op_conf = "none" if config_name == "none" else str(Path(runtime.script_path).parent / "configs" / config_name)
        if insert_op_conf != "none" and not Path(insert_op_conf).is_file():
            raise RuntimeError("AIPP config file was not found")

        command = [
            runtime.python_path,
            runtime.script_path,
            "--model",
            str(source_path),
            "--quantization_method",
            method,
            input_option,
            str(input_path),
            "--insert_op_conf",
            str(insert_op_conf),
            "--output",
            str(output_path.with_suffix("")),
            "--soc_version",
            str(params["soc_version"]),
            "--compile_mode",
            str(params["compile_mode"]),
            "--output_type",
            str(params["output_type"]),
            "--quant_mode",
            str(params["quant_mode"]),
            "--online_model_type",
            str(params["online_model_type"]),
            "--weight_quant_per_channel",
            str(params.get("weight_quant_per_channel", 1)),
            "--matmul_per_channel_enable",
            str(params.get("matmul_per_channel_enable", 1)),
            "--all_batch_quant_together_enable",
            str(params.get("all_batch_quant_together_enable", 1)),
            "--softmax_optimize_enable",
            str(params.get("softmax_optimize_enable", 1)),
        ]
        if params.get("input_shape"):
            command.extend(["--input_shape", str(params["input_shape"])])
        if params.get("high_precision_layer"):
            command.extend(
                ["--high_precision_layer", str(params["high_precision_layer"])]
            )
        if params.get("dry_run"):
            command.append("--dry-run")
        return command

    def _build_ascend_nnn_command(
        self, *, runtime, source_path: Path, output_path: Path, params: dict[str, Any]
    ) -> list[str]:
        insert_op_conf = Path(runtime.script_path).parent / "configs" / str(
            params["insert_op_conf"]
        )
        if not insert_op_conf.is_file():
            raise RuntimeError("AIPP config file was not found")

        command = [
            runtime.python_path,
            runtime.script_path,
            "--model",
            str(source_path),
            "--input_shape",
            str(params["input_shape"]),
            "--insert_op_conf",
            str(insert_op_conf),
            "--output",
            str(output_path.with_suffix("")),
            "--soc_version",
            str(params["soc_version"]),
            "--enable_single_stream",
            "true" if params["enable_single_stream"] else "false",
            "--enable_small_channel",
            str(params["enable_small_channel"]),
        ]
        if params.get("quantize"):
            command.extend(["--quantize", "true", "--dataset-dir", params["dataset_dir"],
                            "--max-samples", str(params.get("max_samples", 0))])
        if params.get("dry_run"):
            command.append("--dry-run")
        return command

    def _failure_message(self, log_path: Path, *, return_code: int) -> str:
        try:
            content = log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            content = ""
        tail = content[-4000:].strip()
        prefix = "Conversion process exited with code %s" % return_code
        return "%s\n%s" % (prefix, tail) if tail else prefix

    def _mark_failed(self, conversion_id: int, message: str) -> None:
        session = self._session_factory()
        try:
            item = session.get(ModelConversionModel, conversion_id)
            if item is None:
                return
            item.status = "failed"
            item.finished_at = datetime.now(timezone.utc)
            item.error_message = message[-4000:]
            session.commit()
        finally:
            session.close()
