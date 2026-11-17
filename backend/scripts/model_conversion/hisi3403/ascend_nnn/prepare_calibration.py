"""Prepare HGNET RGB image batches inside the AMCT container environment."""
import argparse
import hashlib
import json
from pathlib import Path
import re


def aipp_values(path, shape):
    text = Path(path).read_text()
    def value(key):
        match = re.search(r'\b' + key + r'\s*:\s*([^\s}]+)', text)
        if not match:
            raise ValueError('Missing AIPP field: ' + key)
        return match[1]
    if (value('input_format') != 'RGB888_U8' or value('crop') != 'false'
            or value('csc_switch') != 'false' or value('rbuv_swap_switch') != 'true'):
        raise ValueError('Only the HGNET BGR-to-RGB AIPP profile is supported')
    if [int(value('src_image_size_h')), int(value('src_image_size_w'))] != shape[2:]:
        raise ValueError('AIPP image size must match input_shape')
    means = [float(value('min_chn_' + str(i))) for i in range(3)]
    scales = [float(value('var_reci_chn_' + str(i))) for i in range(3)]
    return means, scales


def calibration_images(root, max_samples=0):
    images = sorted(p for p in root.rglob('*') if p.is_file() and p.suffix.lower() in {'.jpg','.jpeg','.png','.bmp','.webp'})
    return images[:max_samples] if max_samples else images


def prepare(args):
    import numpy as np
    import onnxruntime as ort
    from PIL import Image

    name, raw = args.input_shape.rsplit(':', 1)
    shape = [int(n) for n in raw.split(',')]
    if len(shape) != 4 or shape[:2] != [1, 3] or min(shape) <= 0:
        raise ValueError('Calibration requires one NCHW float32 input with batch=1, channels=3')
    session = ort.InferenceSession(args.model, providers=['CPUExecutionProvider'])
    inputs = session.get_inputs()
    if len(inputs) != 1 or inputs[0].name != name or inputs[0].type != 'tensor(float)':
        raise ValueError('ONNX input name/type does not match calibration input')
    if len(inputs[0].shape) != 4 or any(isinstance(old, int) and old != new for old, new in zip(inputs[0].shape, shape)):
        raise ValueError('ONNX fixed shape does not match input_shape')
    del session
    means, scales = aipp_values(args.aipp, shape)
    mean = np.asarray([round(value / 255.0, 12) for value in means], dtype=np.float32)
    std = np.asarray([round(1.0 / value / 255.0, 12) for value in scales], dtype=np.float32)
    scale = 1.0 / std
    if not np.isfinite(mean).all() or not np.isfinite(scale).all() or (scale <= 0).any():
        raise ValueError('Invalid AIPP normalization')
    root = Path(args.dataset_dir).resolve(strict=True)
    images = calibration_images(root, args.max_samples)
    if not images:
        raise ValueError('No calibration images found')
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=False)
    manifest = []
    for index, image in enumerate(images):
        if root not in image.resolve().parents:
            raise ValueError('Calibration image escapes dataset directory')
        with Image.open(image) as decoded:
            pixels = np.asarray(decoded.convert('RGB').resize((shape[3], shape[2]), Image.Resampling.BILINEAR), dtype=np.float32)
        batch = np.ascontiguousarray(((pixels / 255.0 - mean) / std).transpose(2,0,1)[None])
        np.savez(output / ('%06d.npz' % index), **{name: batch})
        manifest.append({'image': str(image), 'sha256': hashlib.sha256(image.read_bytes()).hexdigest()})
    (output/'count.txt').write_text(str(len(images)))
    print(json.dumps({'calibration_samples':len(images),'input_shape':shape,'color':'RGB','resize':'stretch','mean':means,'scale':scales,'images':manifest},ensure_ascii=False),flush=True)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('model','dataset-dir','input-shape','aipp','output'):
        p.add_argument('--'+key,required=True)
    p.add_argument('--max-samples',type=int,default=0)
    args=p.parse_args()
    if not 0 <= args.max_samples <= 10000:
        p.error('max-samples must be between 0 and 10000 (0 uses all images)')
    prepare(args)

if __name__=='__main__':
    main()
