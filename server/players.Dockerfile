FROM ubuntu:24.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    iputils-ping libstdc++6 zlib1g && rm -rf /var/lib/apt/lists/* \
    && chown 1000:1000 /home
USER 1000:1000
WORKDIR /home
ENV HOME=/tmp pp=6000 cp=6002 run_path=.
