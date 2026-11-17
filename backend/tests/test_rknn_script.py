"""Run with RKNN environment + pytest for image/ONNX integration checks."""
import importlib.util
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
onnx = pytest.importorskip("onnx")
cv2 = pytest.importorskip("cv2")
spec = importlib.util.spec_from_file_location("rknn_export", Path(__file__).parents[1] /
                                              "scripts/model_conversion/rknn/export_rknn.py")
converter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(converter)


def model(path, shape):
    tensor = onnx.helper.make_tensor_value_info("images", onnx.TensorProto.FLOAT, shape)
    graph = onnx.helper.make_graph([onnx.helper.make_node("Identity", ["images"], ["output"])],
                                  "test", [tensor],
                                  [onnx.helper.make_tensor_value_info("output", onnx.TensorProto.FLOAT, shape)])
    onnx.save(onnx.helper.make_model(graph), path)


def test_dynamic_and_fixed_shapes(tmp_path):
    path = tmp_path / "model.onnx"
    model(path, [1, 3, "height", "width"])
    with pytest.raises(ValueError, match="动态输入"):
        converter.input_metadata(path, "")
    assert converter.input_metadata(path, "images:1,3,8,8")[1] == [1, 3, 8, 8]
    with pytest.raises(ValueError, match="名称"):
        converter.input_metadata(path, "wrong:1,3,8,8")
    model(path, [1, 3, 8, 8])
    with pytest.raises(ValueError, match="固定"):
        converter.input_metadata(path, "images:1,3,16,16")


def test_calibration_color_letterbox_and_limit(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    pixels = np.zeros((2, 4, 3), dtype=np.uint8)
    pixels[:] = [10, 20, 30]  # OpenCV BGR
    cv2.imwrite(str(images / "a.png"), pixels)
    cv2.imwrite(str(images / "b.png"), pixels)
    listing = converter.prepare_dataset(images, work, [1, 3, 4, 4], "letterbox", "rgb", 1)
    lines = listing.read_text().splitlines()
    assert len(lines) == 1
    result = cv2.cvtColor(cv2.imread(lines[0]), cv2.COLOR_BGR2RGB)
    assert result[0, 0].tolist() == [114, 114, 114]
    assert result[1, 0].tolist() == [30, 20, 10]
    converter.prepare_dataset(images, work, [1, 3, 4, 4], "resize", "bgr", 1)
    result = cv2.cvtColor(cv2.imread(lines[0]), cv2.COLOR_BGR2RGB)
    assert result[0, 0].tolist() == [10, 20, 30]


def test_corrupt_calibration_image_fails(tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    (images / "broken.jpg").write_bytes(b"broken")
    with pytest.raises(ValueError, match="解码"):
        converter.prepare_dataset(images, tmp_path, [1, 3, 4, 4], "resize", "rgb", 1)


def load_helper(name):
    path = Path(__file__).parents[1] / "scripts/model_conversion/rknn" / (name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_yolov8_dfl_decode_and_scale_order():
    decoder = load_helper("yolov8_postprocess")
    outputs = []
    for _ in range(3):
        outputs.extend([np.zeros((1, 64, 1, 1), dtype=np.float32),
                        np.array([0.2, 0.8], dtype=np.float32).reshape(1, 2, 1, 1),
                        np.ones((1, 1, 1, 1), dtype=np.float32)])
    result = decoder.decode(outputs)
    assert result.shape == (1, 6, 3)
    np.testing.assert_allclose(result[0, :4], [[4, 8, 16], [4, 8, 16], [120, 240, 480], [120, 240, 480]])
    np.testing.assert_allclose(result[0, 4:], [[0.2]*3, [0.8]*3])
    outputs[0] = outputs[0].astype(np.int8)
    with pytest.raises(ValueError, match="dequantized"):
        decoder.decode(outputs)


def test_prepare_rejects_non_yolo_without_publishing(tmp_path):
    preparer = load_helper("prepare_yolov8_rknn")
    source = tmp_path / "source.onnx"
    output = tmp_path / "prepared.onnx"
    model(source, [1, 3, 8, 8])
    original = source.read_bytes()
    with pytest.raises(ValueError, match="无法唯一识别"):
        preparer.prepare(source, output)
    assert not output.exists()
    assert source.read_bytes() == original
