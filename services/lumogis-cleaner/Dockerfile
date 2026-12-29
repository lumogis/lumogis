# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# lumogis-cleaner: finds personal data in a text, without any network. Build context: this folder.
#
# Stages: models and builder make the two big folders, test adds the unit tests, runtime is the
# published image and stands last so that a plain `docker build` makes it.
#
# The big folders get fixed times and compiled files that don't depend on them, so a release that
# changes only the service's own code keeps the same layers and an update doesn't download them again.

ARG PYTHON_IMAGE=python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14

# --- models: fastino/gliner2-privacy-filter-PII-multi (Apache-2.0), one fixed revision, each file
# checked against its checksum. The two spaCy word models are packages in requirements.txt.
FROM ${PYTHON_IMAGE} AS models
ARG GLINER2=https://huggingface.co/fastino/gliner2-privacy-filter-PII-multi/resolve/bb79244e189b0b5ae62b0abe00922b5931800864
ADD --checksum=sha256:0280f6f39f6012da50b6640bad438d9b7e763a1b0102094115d1b710c4dd79b6 --chmod=644 \
    ${GLINER2}/model.safetensors /models/gliner2/model.safetensors
ADD --checksum=sha256:164f17362bcf9d114067d3465e7374bfdd79ce6b605acb745de5a49dabb9595c --chmod=644 \
    ${GLINER2}/config.json /models/gliner2/config.json
ADD --checksum=sha256:f6df10ec83bea993035b2dd7c39345a3d4fcf23421c2adb6cb4ffc1e6d1bc4b5 --chmod=644 \
    ${GLINER2}/tokenizer.json /models/gliner2/tokenizer.json
ADD --checksum=sha256:233beed1f1095cccfc7907cde31a8d90a0c6aa4fdfaf6493f8e55fd162e81ae6 --chmod=644 \
    ${GLINER2}/tokenizer_config.json /models/gliner2/tokenizer_config.json
ADD --checksum=sha256:f27dd63cc43a248d2566f0b6ad7a115db353676ce0561dcbca45bac766464c1a --chmod=644 \
    ${GLINER2}/encoder_config/config.json /models/gliner2/encoder_config/config.json
# The mode of the files also lands on the folders made for them.
RUN find /models -type d -exec chmod 755 {} + \
    && find /models -exec touch -h -d @0 {} +

# --- builder
FROM ${PYTHON_IMAGE} AS builder
# torch from PyTorch's CPU index: the PyPI build brings 3 GB of GPU libraries. Where that index can't
# be reached, a local build may pass an empty TORCH_FROM and take the big one.
ARG TORCH_FROM="--no-deps --index-url https://download.pytorch.org/whl/cpu"
COPY requirements.txt /build/requirements.txt
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --no-compile ${TORCH_FROM} torch==2.15.0 \
    && /opt/venv/bin/pip install --no-cache-dir --no-compile --no-deps --require-hashes \
        -r /build/requirements.txt \
    && /opt/venv/bin/pip check \
    && /opt/venv/bin/python -m compileall -q -j 0 --invalidation-mode unchecked-hash /opt/venv/lib \
    && find /opt/venv -exec touch -h -d @0 {} +

# --- test: the unit tests in the image's own packages (`make test-cleaner`)
FROM builder AS test
COPY requirements-dev.txt /build/requirements-dev.txt
RUN /opt/venv/bin/pip install --no-cache-dir -r /build/requirements-dev.txt
WORKDIR /app
COPY . /app/
CMD ["/opt/venv/bin/python", "-m", "pytest", "tests", "-q", "-p", "no:cacheprovider"]

# --- runtime
FROM ${PYTHON_IMAGE} AS runtime
RUN groupadd --system --gid 1001 lumogis \
    && useradd --system --uid 1001 --gid lumogis --no-create-home --shell /usr/sbin/nologin lumogis
COPY --from=models /models /models
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HF_HUB_DISABLE_TELEMETRY=1
WORKDIR /app
COPY *.py /app/
RUN rm /app/conftest.py
EXPOSE 8002
USER 1001:1001
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8002/health', timeout=4)"]

# Last before CMD, so that a new version rebuilds no other layer.
ARG LUMOGIS_IMAGE_VERSION=dev
ENV LUMOGIS_IMAGE_VERSION=$LUMOGIS_IMAGE_VERSION
CMD ["python", "main.py"]
