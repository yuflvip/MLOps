"""Inspect RKNN v6 container metadata without importing the RKNN runtime.

Toolkit2 2.5.0 exports a 64-byte header, a binary payload, then a length-prefixed
JSON description. Unknown container versions fail closed during strict checks.
This checks the declared output contract, not runtime compatibility or accuracy.
"""
import json
from pathlib import Path
import struct


def inspect_rknn(path):
    path = Path(path)
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:8] != b"RKNN\0\0\0\0":
            raise ValueError("RKNN 输出校验失败：文件头无效")
        version, binary_size = struct.unpack_from("<QQ", header, 8)
        if version != 6:
            raise ValueError("RKNN 输出校验失败：不支持的容器版本 %s，请验证工具链兼容性" % version)
        file_size = path.stat().st_size
        if not 0 < binary_size <= file_size - 72:
            raise ValueError("RKNN 输出校验失败：二进制长度无效")
        stream.seek(64 + binary_size)
        json_size = struct.unpack("<Q", stream.read(8))[0]
        if not 0 < json_size <= 16 * 1024 * 1024 or 72 + binary_size + json_size != file_size:
            raise ValueError("RKNN 输出校验失败：元数据长度无效")
        try:
            metadata = json.loads(stream.read(json_size))
        except (ValueError, UnicodeError) as exc:
            raise ValueError("RKNN 输出校验失败：元数据 JSON 无效") from exc
    try:
        tensors = metadata["norm_tensor"]
        by_id = {tensor["tensor_id"]: tensor for tensor in tensors}
        if len(by_id) != len(tensors):
            raise ValueError("重复的张量编号")
        result = {}
        for kind in ("input", "output"):
            count = metadata[kind + "_num"]
            if type(count) is not int or count <= 0:
                raise ValueError("输入输出数量无效")
            connections = [item for item in metadata["connection"] if item["left"] == kind]
            if (len(connections) != count or
                    {item["left_tensor_id"] for item in connections} != set(range(count))):
                raise ValueError("输入输出连接不完整")
            values = []
            for item in sorted(connections, key=lambda item: item["left_tensor_id"]):
                ref = item["right_tensor"]
                if ref["type"] != "norm_tensor":
                    raise ValueError("输入输出不是普通张量")
                tensor = by_id[ref["tensor_id"]]
                dims = tensor["size"]
                if (not isinstance(tensor["url"], str) or not tensor["url"] or
                        not isinstance(dims, list) or tensor["dim_num"] != len(dims) or
                        not dims or any(type(x) is not int or x <= 0 for x in dims)):
                    raise ValueError("张量名称或尺寸无效")
                values.append({"name": tensor["url"], "shape": dims})
            result[kind + "s"] = values
        return result
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("RKNN 输出校验失败：元数据结构无效（%s）" % exc) from exc


def validate_yolov8_rknn(path, *, expected_outputs=None, input_shape=None, classes=None):
    metadata = inspect_rknn(path)
    outputs = metadata["outputs"]
    names = ["stride%d_%s" % (stride, kind) for stride in (8, 16, 32)
             for kind in ("boxes", "scores", "score_sum")]
    missing = [name for name in names if name not in {item["name"] for item in outputs}]
    if len(outputs) != 9:
        raise ValueError("YOLOv8 九输出校验失败：实际 %d 路，要求 9 路%s；拒绝发布模型" %
                         (len(outputs), "，缺少 " + "、".join(missing) if missing else ""))
    if [item["name"] for item in outputs] != names:
        raise ValueError("YOLOv8 九输出校验失败：输出名称或顺序不符合 boxes、scores、score_sum 三尺度约定")
    inputs = metadata["inputs"]
    shape = inputs[0]["shape"]
    if (len(inputs) != 1 or len(shape) != 4 or shape[:2] != [1, 3] or
            shape[2] % 32 or shape[3] % 32 or
            (input_shape is not None and shape != input_shape)):
        raise ValueError("YOLOv8 九输出校验失败：输入尺寸不符合约定")
    if len(outputs[0]["shape"]) != 4 or len(outputs[1]["shape"]) != 4:
        raise ValueError("YOLOv8 九输出校验失败：输出必须为 NCHW 四维张量")
    box_channels = outputs[0]["shape"][1]
    class_count = outputs[1]["shape"][1]
    if box_channels % 4 or box_channels <= 4 or (classes is not None and classes != class_count):
        raise ValueError("YOLOv8 九输出校验失败：DFL 通道数或类别数不符合约定")
    for index, stride in enumerate((8, 16, 32)):
        for offset, channels in enumerate((box_channels, class_count, 1)):
            item = outputs[index * 3 + offset]
            if item["shape"] != [1, channels, shape[2] // stride, shape[3] // stride]:
                raise ValueError("YOLOv8 九输出校验失败：%s 尺寸为 %s，不符合三尺度约定" %
                                 (item["name"], item["shape"]))
    if expected_outputs is not None and outputs != expected_outputs:
        raise ValueError("YOLOv8 九输出校验失败：编译后的输出名称、顺序或尺寸与适配 ONNX 不一致")
    return metadata
