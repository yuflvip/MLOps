import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from app.domain.common.exceptions import (
    ExpConflictError,
    ExpNotFoundError,
    ExpValidationError,
)
from app.infrastructure.quantization_paths import resolve_dataset_directory, images_directory, ensure_image_list
from app.infrastructure.config.settings import ModelConversionSettings
from app.infrastructure.db.models import ModelConversionModel
from app.infrastructure.repositories import (
    ExpRepository,
    ModelConversionRepository,
    ProjectRepository,
    QuantizationDatasetRepository,
)


CONVERTER_METADATA = {
    "onnx_to_rk3588": {
        "source_formats": {"onnx"}, "target_platform": "rk3588",
        "target_format": "rknn", "architectures": None,
    },
    "onnx_to_novatek692": {
        "source_formats": {"onnx"}, "target_platform": "novatek692",
        "target_format": "bin", "architectures": None,
    },
    "hgnet_to_onnx": {
        "source_formats": {"pt", "pth"},
        "target_platform": "onnx",
        "target_format": "onnx",
        "architectures": {"hgnetv2"},
    },
    "yolo_to_onnx": {
        "source_formats": {"pt"},
        "target_platform": "onnx",
        "target_format": "onnx",
        "architectures": {"yolov8", "yolov26"},
    },
    "onnx_to_hisi3403": {
        "source_formats": {"onnx"},
        "target_platform": "hisi3403",
        "target_format": "om",
        "architectures": None,
    },
    "onnx_to_hisi3403_ascend_nnn": {
        "source_formats": {"onnx"},
        "target_platform": "hisi3403",
        "target_format": "om",
        "architectures": None,
    },
}


def _isoformat_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def serialize_model_conversion(item: ModelConversionModel) -> Dict[str, Any]:
    return {
        "id": item.id,
        "exp_id": item.exp_id,
        "parent_conversion_id": item.parent_conversion_id,
        "converter_code": item.converter_code,
        "source_file": item.source_file,
        "source_format": item.source_format,
        "target_platform": item.target_platform,
        "target_format": item.target_format,
        "output_file": item.output_file,
        "status": item.status,
        "params": json.loads(item.params_json or "{}"),
        "result_files": json.loads(item.result_files_json or "[]"),
        "log_path": item.log_path,
        "error_message": item.error_message,
        "created_at": _isoformat_utc(item.created_at),
        "started_at": _isoformat_utc(item.started_at),
        "finished_at": _isoformat_utc(item.finished_at),
    }


class ModelConversionService:
    def __init__(
        self,
        *,
        conversion_repository: ModelConversionRepository,
        exp_repository: ExpRepository,
        project_repository: ProjectRepository,
        quantization_dataset_repository: QuantizationDatasetRepository,
        settings: ModelConversionSettings,
        scheduler,
        quantization_storage_root: Path | None = None,
    ) -> None:
        self._conversion_repository = conversion_repository
        self._exp_repository = exp_repository
        self._project_repository = project_repository
        self._quantization_dataset_repository = quantization_dataset_repository
        self._settings = settings
        self._scheduler = scheduler
        self._quantization_storage_root = quantization_storage_root

    def create_conversion(
        self,
        exp_id: int,
        *,
        converter_code: str,
        source_file: str,
        output_file: str,
        params: Dict[str, Any],
    ) -> Dict[str, Any]:
        exp = self._exp_repository.get_by_id(exp_id)
        if exp is None:
            raise ExpNotFoundError("Exp '%s' was not found" % exp_id)

        metadata = CONVERTER_METADATA.get(converter_code)
        runtime = self._settings.converters.get(converter_code)
        if metadata is None or runtime is None or not runtime.enabled:
            raise ExpValidationError("Model converter '%s' is not available" % converter_code)

        project = self._project_repository.get_by_id(exp.project_id)
        architecture = (project.model_architecture if project else "") or ""
        supported_architectures = metadata["architectures"]
        if (
            supported_architectures is not None
            and architecture.casefold() not in supported_architectures
        ):
            raise ExpValidationError(
                "Converter '%s' does not support architecture '%s'"
                % (converter_code, architecture or "unknown")
            )

        root = Path(exp.resolved_path).resolve()
        if not root.is_dir():
            raise ExpValidationError("Exp directory does not exist or is not a directory")
        source_path, normalized_source = self._resolve_path(
            root, source_file, must_exist=True
        )
        source_format = source_path.suffix.lower().removeprefix(".")
        if source_format not in metadata["source_formats"]:
            allowed_formats = ", ".join(
                ".%s" % value for value in sorted(metadata["source_formats"])
            )
            raise ExpValidationError("Source model must be one of: %s" % allowed_formats)

        output_path, normalized_output = self._resolve_path(
            root, output_file, must_exist=False
        )
        expected_suffix = ".%s" % metadata["target_format"]
        if output_path.suffix.lower() != expected_suffix:
            raise ExpValidationError(
                "Output file must use the %s extension" % expected_suffix
            )
        if converter_code == "onnx_to_rk3588":
            normalized_params = self._validate_rknn_params(params)
        elif converter_code == "onnx_to_novatek692":
            normalized_params = self._validate_novatek_params(params, project)
        elif converter_code == "hgnet_to_onnx":
            normalized_params = self._validate_hgnet_params(params)
        elif converter_code == "yolo_to_onnx":
            normalized_params = self._validate_yolo_params(params)
        elif converter_code == "onnx_to_hisi3403_ascend_nnn":
            normalized_params = self._validate_ascend_nnn_params(params)
        else:
            normalized_params = self._validate_hisi3403_params(params)
        if (
            output_path.exists()
            and not normalized_params["overwrite"]
            and not normalized_params.get("dry_run", False)
        ):
            raise ExpConflictError(
                "输出文件“%s”已存在，请勾选覆盖同名文件或修改输出文件名"
                % normalized_output
            )
        if self._conversion_repository.get_active_by_output(exp_id, normalized_output):
            raise ExpConflictError(
                "输出文件“%s”已有转换任务正在执行" % normalized_output
            )

        saved = self._conversion_repository.add(
            ModelConversionModel(
                exp_id=exp.id,
                converter_code=converter_code,
                source_file=normalized_source,
                source_format=source_format,
                target_platform=metadata["target_platform"],
                target_format=metadata["target_format"],
                output_file=normalized_output,
                status="queued",
                params_json=json.dumps(normalized_params, ensure_ascii=True, sort_keys=True),
                result_files_json="[]",
            )
        )
        self._conversion_repository.commit()
        self._scheduler.submit(saved.id)
        return serialize_model_conversion(saved)

    def list_conversions(self, exp_id: int) -> Dict[str, Any]:
        if self._exp_repository.get_by_id(exp_id) is None:
            raise ExpNotFoundError("Exp '%s' was not found" % exp_id)
        items = self._conversion_repository.list_by_exp(exp_id)
        return {
            "items": [serialize_model_conversion(item) for item in items],
            "total": len(items),
        }

    def get_conversion(self, conversion_id: int) -> Dict[str, Any]:
        item = self._conversion_repository.get_by_id(conversion_id)
        if item is None:
            raise ExpNotFoundError(
                "Model conversion '%s' was not found" % conversion_id
            )
        return serialize_model_conversion(item)

    def _validate_rknn_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {"precision", "profile", "input_shape", "mean", "std", "color_order", "resize_mode",
                   "max_samples", "quantization_dataset_id", "overwrite"}
        if set(params) - allowed:
            raise ExpValidationError("Unsupported conversion parameters: %s" %
                                     ", ".join(sorted(set(params) - allowed)))
        result = {}
        for key, default, choices in (
            ("profile", "generic", ("generic", "yolov8")),
            ("precision", "fp16", ("fp16", "int8", "hybrid")),
            ("color_order", "rgb", ("rgb", "bgr")),
            ("resize_mode", "resize", ("resize", "letterbox")),
        ):
            value = params.get(key, default)
            if value not in choices:
                raise ExpValidationError("Invalid conversion parameter: %s" % key)
            result[key] = value
        for key, default in (("mean", [0, 0, 0]), ("std", [1, 1, 1])):
            values = params.get(key, default)
            if (not isinstance(values, list) or len(values) != 3 or
                any(type(x) not in (int, float) or not math.isfinite(x) or
                    (key == "std" and x <= 0) for x in values)):
                raise ExpValidationError("%s 必须是三个有限数值，std 必须大于 0" % key)
            result[key] = values
        shape = params.get("input_shape", "")
        if not isinstance(shape, str) or (shape and not re.fullmatch(r"[^:\s]+:1,3,[1-9]\d*,[1-9]\d*", shape)):
            raise ExpValidationError("input_shape 必须为 name:1,3,h,w")
        result["input_shape"] = shape
        count = params.get("max_samples", 200)
        if type(count) is not int or not 0 <= count <= 10000:
            raise ExpValidationError("max_samples 必须是 0 到 10000 的整数")
        result["max_samples"] = count
        overwrite = params.get("overwrite", False)
        if not isinstance(overwrite, bool):
            raise ExpValidationError("overwrite must be a boolean")
        result["overwrite"] = overwrite
        if result["precision"] in ("int8", "hybrid"):
            result.update(self._resolve_calibration_dataset(params))
        return result

    def _resolve_calibration_dataset(self, params: Dict[str, Any]) -> Dict[str, Any]:
        dataset_id = params.get("quantization_dataset_id")
        if type(dataset_id) is not int:
            raise ExpValidationError("量化必须选择量化数据集")
        dataset = self._quantization_dataset_repository.get_by_id(dataset_id)
        if dataset is None or dataset.image_count <= 0:
            raise ExpValidationError("量化数据集不存在或没有图片")
        if self._quantization_storage_root is None:
            raise ExpValidationError("未配置量化数据根目录")
        try:
            directory = images_directory(resolve_dataset_directory(dataset.storage_path, self._quantization_storage_root))
        except ValueError as exc:
            raise ExpValidationError(str(exc)) from exc
        if not directory.is_dir():
            raise ExpValidationError("量化图片目录不存在")
        return dict(quantization_dataset_id=dataset.id,
                    quantization_dataset_name=dataset.name, dataset_dir=str(directory))

    def _validate_novatek_params(self, params: Dict[str, Any], project) -> Dict[str, Any]:
        defaults = {"chip": 690, "op_mode": 2, "bit_mode": 1,
                    "quan_scheme": 1, "stripe_perfmode": 1, "vlc_en": 1}
        allowed = set(defaults) | {"use_onnx", "overwrite"}
        if set(params) - allowed:
            raise ExpValidationError("Unsupported conversion parameters: %s" %
                                     ", ".join(sorted(set(params) - allowed)))
        family = project.project if project else ""
        if not family or family in {".", ".."} or "/" in family or "\\" in family:
            raise ExpValidationError("模型族标识不能用作量化目录")
        if self._quantization_storage_root is None:
            raise ExpValidationError("未配置量化数据根目录")
        root = self._quantization_storage_root.resolve()
        quant_dir = (root / family).resolve()
        if not quant_dir.is_relative_to(root) or not quant_dir.is_dir():
            raise ExpValidationError("模型族量化目录不存在：%s" % quant_dir)
        try:
            ensure_image_list(quant_dir)
        except ValueError as exc:
            raise ExpValidationError(str(exc)) from exc
        for name in ("config/cnn25/gen_config.txt", "config/cnn25/sim_config.txt",
                     "config/mean_data.txt", "ref_img_list.txt"):
            path = quant_dir / name
            if not path.is_file() or path.stat().st_size == 0:
                raise ExpValidationError("量化配置文件缺失或为空：%s" % path)
        result = {"model_family": family, "quant_dir": str(quant_dir)}
        options = {"op_mode": {0, 2, 3}, "bit_mode": {1, 2, 3},
                   "quan_scheme": {0, 1, 2, 3}, "stripe_perfmode": {0, 1}, "vlc_en": {0, 1}}
        for key, default in defaults.items():
            value = params.get(key, default)
            if type(value) is not int or value < 0 or (key in options and value not in options[key]):
                raise ExpValidationError("Invalid conversion parameter: %s" % key)
            result[key] = value
        for key, default in (("use_onnx", True), ("overwrite", False)):
            value = params.get(key, default)
            if not isinstance(value, bool):
                raise ExpValidationError("%s must be a boolean" % key)
            result[key] = value
        return result

    def _resolve_path(
        self, root: Path, relative_path: str, *, must_exist: bool
    ) -> tuple[Path, str]:
        raw_path = Path(relative_path.strip())
        if not relative_path.strip() or raw_path.is_absolute():
            raise ExpValidationError("Conversion file path must be relative")
        resolved = (root / raw_path).resolve()
        if not resolved.is_relative_to(root):
            raise ExpValidationError("Conversion file must be under the exp directory")
        if must_exist and not resolved.is_file():
            raise ExpValidationError("Source model file was not found")
        return resolved, resolved.relative_to(root).as_posix()

    def _validate_hgnet_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {"device", "imgsz", "opset", "simplify", "dynamo", "overwrite"}
        unknown = set(params) - allowed
        if unknown:
            raise ExpValidationError(
                "Unsupported conversion parameters: %s" % ", ".join(sorted(unknown))
            )
        device = str(params.get("device", "cpu")).lower()
        if device not in {"cpu", "cuda"}:
            raise ExpValidationError("device must be cpu or cuda")
        imgsz = str(params.get("imgsz", "224")).strip()
        parts = [part.strip() for part in imgsz.split(",") if part.strip()]
        try:
            sizes = [int(part) for part in parts]
        except ValueError as exc:
            raise ExpValidationError("imgsz must be a positive integer or h,w") from exc
        if len(sizes) not in {1, 2} or any(size <= 0 for size in sizes):
            raise ExpValidationError("imgsz must be a positive integer or h,w")
        opset = params.get("opset", 13)
        if isinstance(opset, bool) or not isinstance(opset, int) or not 7 <= opset <= 21:
            raise ExpValidationError("opset must be an integer between 7 and 21")
        return {
            "device": device,
            "imgsz": ",".join(str(size) for size in sizes),
            "opset": opset,
            "simplify": bool(params.get("simplify", False)),
            "dynamo": bool(params.get("dynamo", False)),
            "overwrite": bool(params.get("overwrite", False)),
        }

    def _validate_yolo_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {"imgsz", "end2end", "opset", "overwrite"}
        unknown = set(params) - allowed
        if unknown:
            raise ExpValidationError(
                "Unsupported conversion parameters: %s" % ", ".join(sorted(unknown))
            )

        imgsz = str(params.get("imgsz", "640")).strip()
        parts = [part.strip() for part in imgsz.split(",") if part.strip()]
        try:
            sizes = [int(part) for part in parts]
        except ValueError as exc:
            raise ExpValidationError("imgsz must be a positive integer or h,w") from exc
        if len(sizes) not in {1, 2} or any(size <= 0 for size in sizes):
            raise ExpValidationError("imgsz must be a positive integer or h,w")

        raw_end2end = params.get("end2end", False)
        if not isinstance(raw_end2end, bool):
            raise ExpValidationError("end2end must be a boolean")

        raw_opset = params.get("opset")
        if raw_opset is None or raw_opset == "":
            opset = None
        elif (
            isinstance(raw_opset, bool)
            or not isinstance(raw_opset, int)
            or not 7 <= raw_opset <= 21
        ):
            raise ExpValidationError("opset must be empty or an integer between 7 and 21")
        else:
            opset = raw_opset

        return {
            "imgsz": ",".join(str(size) for size in sizes),
            "end2end": raw_end2end,
            "opset": opset,
            "overwrite": bool(params.get("overwrite", False)),
        }

    def _validate_hisi3403_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {
            "quantization_dataset_id",
            "input_shape",
            "insert_op_conf",
            "soc_version",
            "compile_mode",
            "output_type",
            "quant_mode",
            "high_precision_layer",
            "online_model_type",
            "weight_quant_per_channel",
            "matmul_per_channel_enable",
            "all_batch_quant_together_enable",
            "softmax_optimize_enable",
            "dry_run",
            "overwrite",
        }
        unknown = set(params) - allowed
        if unknown:
            raise ExpValidationError(
                "Unsupported conversion parameters: %s" % ", ".join(sorted(unknown))
            )

        dataset_id = params.get("quantization_dataset_id")
        if isinstance(dataset_id, bool) or not isinstance(dataset_id, int):
            raise ExpValidationError("quantization_dataset_id must be an integer")
        dataset = self._quantization_dataset_repository.get_by_id(dataset_id)
        if dataset is None:
            raise ExpValidationError("Quantization dataset was not found")
        if dataset.image_count <= 0:
            raise ExpValidationError("量化数据集没有图片，不能执行转换")
        if self._quantization_storage_root is None:
            raise ExpValidationError("未配置量化数据根目录")
        try:
            image_list_path = ensure_image_list(resolve_dataset_directory(dataset.storage_path, self._quantization_storage_root))
        except ValueError as exc:
            raise ExpValidationError(str(exc)) from exc

        input_shape = self._optional_text(
            params.get("input_shape"), name="input_shape", max_length=255
        )
        if input_shape and not re.fullmatch(
            r"[^:,\s]+:\d+,\d+,\d+,\d+", input_shape
        ):
            raise ExpValidationError(
                "input_shape must use input_name:n,c,h,w format"
            )

        insert_op_conf = str(params.get("insert_op_conf", "insert_op.cfg")).strip()
        if insert_op_conf not in {"insert_op.cfg", "insert_op_hgnet.cfg"}:
            raise ExpValidationError("insert_op_conf is not supported")

        return {
            "quantization_dataset_id": dataset.id,
            "quantization_dataset_name": dataset.name,
            "image_list_path": str(image_list_path.resolve()),
            "input_shape": input_shape,
            "insert_op_conf": insert_op_conf,
            "soc_version": self._required_text(
                params.get("soc_version", "SS928V100"),
                name="soc_version",
                max_length=64,
            ),
            "compile_mode": self._required_text(
                params.get("compile_mode", "6"),
                name="compile_mode",
                max_length=32,
            ),
            "output_type": self._optional_text(
                params.get("output_type", "FP32"),
                name="output_type",
                max_length=32,
            ),
            "quant_mode": self._required_text(
                params.get("quant_mode", "1"),
                name="quant_mode",
                max_length=32,
            ),
            "high_precision_layer": self._optional_text(
                params.get("high_precision_layer"),
                name="high_precision_layer",
                max_length=512,
            ),
            "online_model_type": self._required_text(
                params.get("online_model_type", "0"),
                name="online_model_type",
                max_length=32,
            ),
            "weight_quant_per_channel": self._binary_option(
                params.get("weight_quant_per_channel", 1),
                name="weight_quant_per_channel",
            ),
            "matmul_per_channel_enable": self._binary_option(
                params.get("matmul_per_channel_enable", 1),
                name="matmul_per_channel_enable",
            ),
            "all_batch_quant_together_enable": self._binary_option(
                params.get("all_batch_quant_together_enable", 1),
                name="all_batch_quant_together_enable",
            ),
            "softmax_optimize_enable": self._binary_option(
                params.get("softmax_optimize_enable", 1),
                name="softmax_optimize_enable",
            ),
            "dry_run": bool(params.get("dry_run", False)),
            "overwrite": bool(params.get("overwrite", False)),
        }

    def _validate_ascend_nnn_params(self, params: Dict[str, Any]) -> Dict[str, Any]:
        allowed = {
            "quantize", "quantization_dataset_id", "max_samples",
            "input_shape",
            "insert_op_conf",
            "soc_version",
            "enable_single_stream",
            "enable_small_channel",
            "dry_run",
            "overwrite",
        }
        unknown = set(params) - allowed
        if unknown:
            raise ExpValidationError(
                "Unsupported conversion parameters: %s" % ", ".join(sorted(unknown))
            )

        input_shape = self._required_text(
            params.get("input_shape"), name="input_shape", max_length=255
        )
        if not re.fullmatch(r"[^:,\s]+:\d+,\d+,\d+,\d+", input_shape):
            raise ExpValidationError(
                "input_shape must use input_name:n,c,h,w format"
            )

        insert_op_conf = str(
            params.get("insert_op_conf", "insert_op_nnn_hgnet.cfg")
        ).strip()
        if insert_op_conf not in {"insert_op_nnn_hgnet.cfg"}:
            raise ExpValidationError("insert_op_conf is not supported")

        enable_single_stream = params.get("enable_single_stream", True)
        if not isinstance(enable_single_stream, bool):
            raise ExpValidationError("enable_single_stream must be a boolean")
        enable_small_channel = params.get("enable_small_channel", 1)
        if isinstance(enable_small_channel, bool) or enable_small_channel not in {0, 1}:
            raise ExpValidationError("enable_small_channel must be 0 or 1")

        quantize = params.get("quantize", False)
        if not isinstance(quantize, bool):
            raise ExpValidationError("quantize must be a boolean")
        count = params.get("max_samples", 0)
        if type(count) is not int or not 0 <= count <= 10000:
            raise ExpValidationError("max_samples 必须是 0 到 10000 的整数（0 表示全部图片）")
        calibration = {}
        if quantize:
            if not re.fullmatch(r"[^:,\s]+:1,3,[1-9]\d*,[1-9]\d*", input_shape):
                raise ExpValidationError("量化仅支持 NCHW、batch=1、三通道输入")
            calibration = self._resolve_calibration_dataset(params)
        return {
            "quantize": quantize, "max_samples": count, **calibration,
            "input_shape": input_shape,
            "insert_op_conf": insert_op_conf,
            "soc_version": self._required_text(
                params.get("soc_version", "OPTG"),
                name="soc_version",
                max_length=64,
            ),
            "enable_single_stream": enable_single_stream,
            "enable_small_channel": enable_small_channel,
            "dry_run": bool(params.get("dry_run", False)),
            "overwrite": bool(params.get("overwrite", False)),
        }

    @staticmethod
    def _binary_option(value: Any, *, name: str) -> int:
        if isinstance(value, bool):
            return int(value)
        if value not in {0, 1, "0", "1"}:
            raise ExpValidationError("%s must be 0 or 1" % name)
        return int(value)

    @staticmethod
    def _required_text(value: Any, *, name: str, max_length: int) -> str:
        normalized = str(value).strip()
        if not normalized:
            raise ExpValidationError("%s must not be empty" % name)
        if len(normalized) > max_length or "\x00" in normalized:
            raise ExpValidationError("%s is invalid" % name)
        return normalized

    @classmethod
    def _optional_text(cls, value: Any, *, name: str, max_length: int) -> str:
        if value is None:
            return ""
        normalized = str(value).strip()
        if not normalized:
            return ""
        return cls._required_text(normalized, name=name, max_length=max_length)
