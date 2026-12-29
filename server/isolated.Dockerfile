FROM ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    python3-minimal iputils-ping libstdc++6 zlib1g libboost-system1.83.0 && rm -rf /var/lib/apt/lists/*
ENV HOME=/tmp pp=6000 cp=6002 run_path=.
USER 1000:1000
WORKDIR /tmp
