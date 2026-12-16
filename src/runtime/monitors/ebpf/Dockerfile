# The eBPF file recorder; it runs next to the agent's container, never inside it.
# The runner builds it on first use (runtime/monitors/ebpf/recorder.py), tagged by a hash of
# this file and file_events.bt.
FROM ubuntu:26.04

ARG DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends bpftrace \
 && rm -rf /var/lib/apt/lists/*

COPY file_events.bt /opt/recorder/file_events.bt

ENTRYPOINT ["bpftrace", "/opt/recorder/file_events.bt"]
