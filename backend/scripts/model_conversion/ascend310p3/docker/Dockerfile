# The base contains CANN/ATC and 310P ops, but no AMCT.
ARG BASE_IMAGE=swr.cn-south-1.myhuaweicloud.com/ascendhub/cann@sha256:da3a18dee93dc6162f9a7815b10c532a5c921a17cfcfd782a0b8649f254eba1f
FROM ${BASE_IMAGE}
LABEL org.opencontainers.image.title="Ascend 310P CANN and AMCT ONNX tools" \
      mlops.cann="9.2.1" mlops.amct_onnx="0.24.1" \
      mlops.onnx="1.18.0" mlops.onnxruntime="1.20.0"
COPY artifacts/ /tmp/amct-build/
COPY requirements-amct.txt source-sha256.json /opt/mlops/
RUN python3 -c 'import hashlib,json,pathlib; root=pathlib.Path("/tmp/amct-build"); expected=json.loads(pathlib.Path("/opt/mlops/source-sha256.json").read_text()); assert all(hashlib.sha256((root/name).read_bytes()).hexdigest()==digest for name,digest in expected.items()), "AMCT build input checksum mismatch"' \
    && python3 -m pip install --no-cache-dir --no-index --no-deps --find-links=/tmp/amct-build/wheelhouse -r /opt/mlops/requirements-amct.txt \
    && python3 -m pip install --no-cache-dir --no-index --no-deps /tmp/amct-build/amct_onnx-0.24.1-py3-none-linux_x86_64.whl \
    && mkdir /tmp/amct-build/source \
    && tar -xzf /tmp/amct-build/amct_onnx_op.tar.gz -C /tmp/amct-build/source \
    && cp /tmp/amct-build/ort-headers/*.h /tmp/amct-build/source/amct_onnx_op/inc/ \
    && cd /tmp/amct-build/source/amct_onnx_op \
    && python3 setup.py build \
    && python3 -m pip freeze > /opt/mlops/python-freeze.txt \
    && rm -rf /tmp/amct-build
COPY versions.py smoke.py /opt/mlops/
RUN python3 /opt/mlops/versions.py
# Inherit the upstream environment-initializing entrypoint. No mounts or devices required.
WORKDIR /workspace
CMD ["python3", "/opt/mlops/versions.py"]
