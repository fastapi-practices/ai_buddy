ARG DOCX_CLI_VERSION=v0.29.0
ARG DOCX_CLI_BASE_URL=https://github.com/kklimuk/docx-cli/releases/download
ARG DOCX_CLI_SHA256_AMD64=e70f7d9373caa6ca95ff5667ace76746a9aab2a51287bfeffee299a7cc58d166
ARG DOCX_CLI_SHA256_ARM64=e8425f900d88efc153cfcfab43b97976e186617dfda0d67194b40f62a17d77e9
ARG BGREP_VERSION=0.1.9
ARG BGREP_BASE_URL=https://anoma.ly/release/bgrep/files

FROM node:26.15.1-bookworm-slim AS node

# x64 使用不要求 AVX2 的构建，兼容未透传 CPU 指令集的沙箱
FROM scratch AS bgrep-amd64
ARG BGREP_VERSION
ARG BGREP_BASE_URL
ARG BGREP_SHA256=5978cab207bc2549862cc77b6cad35e3d65152338894b054bedbbc08f52f4802
ADD --checksum=sha256:${BGREP_SHA256} ${BGREP_BASE_URL}/${BGREP_SHA256}/bgrep-${BGREP_VERSION}-linux-x64-baseline.tar.gz /bgrep.tar.gz

FROM scratch AS bgrep-arm64
ARG BGREP_VERSION
ARG BGREP_BASE_URL
ARG BGREP_SHA256=ed2705dd278fcbf027e82de9860c0a25935fba0586cabb504ddf240d2f95bea4
ADD --checksum=sha256:${BGREP_SHA256} ${BGREP_BASE_URL}/${BGREP_SHA256}/bgrep-${BGREP_VERSION}-linux-arm64.tar.gz /bgrep.tar.gz

FROM bgrep-${TARGETARCH} AS bgrep-archive

# docx-cli 按架构拉取并校验，github.com 不可达时用 --build-arg DOCX_CLI_BASE_URL 指向镜像站
FROM scratch AS docx-cli-amd64
ARG DOCX_CLI_VERSION
ARG DOCX_CLI_BASE_URL
ARG DOCX_CLI_SHA256_AMD64
ADD --checksum=sha256:${DOCX_CLI_SHA256_AMD64} --chmod=755 ${DOCX_CLI_BASE_URL}/${DOCX_CLI_VERSION}/docx-linux-x64 /docx

FROM scratch AS docx-cli-arm64
ARG DOCX_CLI_VERSION
ARG DOCX_CLI_BASE_URL
ARG DOCX_CLI_SHA256_ARM64
ADD --checksum=sha256:${DOCX_CLI_SHA256_ARM64} --chmod=755 ${DOCX_CLI_BASE_URL}/${DOCX_CLI_VERSION}/docx-linux-arm64 /docx

FROM docx-cli-${TARGETARCH} AS docx-cli

FROM scratch AS docx-cli-notices
ARG DOCX_CLI_VERSION
ARG DOCX_CLI_BASE_URL
# docx 二进制静态链接了 LGPL-3.0 的 libheif-js，随二进制分发许可证与声明
ADD --chmod=644 --checksum=sha256:7fa7b3c657b4ac3370075c5404fa97ac2c38ea8631bae6f5938b5ec3aac40a75 ${DOCX_CLI_BASE_URL}/${DOCX_CLI_VERSION}/LICENSE /LICENSE
ADD --chmod=644 --checksum=sha256:3e1627e675741c458fa4c1d0126e92061c8fccaabe3d13407cffa85a4775fce1 ${DOCX_CLI_BASE_URL}/${DOCX_CLI_VERSION}/NOTICES /NOTICES
ADD --chmod=644 --checksum=sha256:e3a994d82e644b03a792a930f574002658412f62407f5fee083f2555c5f23118 ${DOCX_CLI_BASE_URL}/${DOCX_CLI_VERSION}/LGPL-3.0.txt /LGPL-3.0.txt

FROM python:3.15.3-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends git bash ca-certificates libatomic1 libstdc++6 fonts-wqy-microhei \
    && rm -rf /var/lib/apt/lists/*

COPY --from=node /usr/local/ /usr/local/
COPY --from=node /opt/ /opt/

# 文档处理依赖随镜像预装，沙箱默认禁止出网，技能脚本不能在运行时安装；版本与插件 requirements.txt 保持一致
RUN pip install --no-cache-dir \
        office-oxide==0.1.17 pypdf==7.4.2 pypdfium2==5.16.0 pdfplumber==0.11.11 reportlab==5.2.0 \
        pandas==3.1.2 openpyxl==3.1.5 pillow==13.0.0 \
    && npm install -g pptxgenjs@4.0.1 \
    && npm cache clean --force
ENV NODE_PATH=/usr/local/lib/node_modules

COPY --from=docx-cli /docx /usr/local/bin/docx
COPY --from=docx-cli-notices / /usr/share/doc/docx-cli/

RUN --mount=from=bgrep-archive,target=/tmp/bgrep \
    mkdir -p /usr/share/doc/bgrep \
    && tar -xzf /tmp/bgrep/bgrep.tar.gz -C /usr/local/bin bgrep \
    && tar -xzf /tmp/bgrep/bgrep.tar.gz -C /usr/share/doc/bgrep LICENSE UNICODE-LICENSE.txt \
    && bgrep --version

WORKDIR /workspace
