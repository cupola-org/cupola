# The eBPF file recorder; it runs next to the agent's container, never inside it.
# The runner builds it on first use (runtime/monitors/ebpf/recorder.py), tagged by a hash of
# this file and file_events.bt.
FROM ubuntu:26.04

ARG DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends bpftrace \
 && rm -rf /var/lib/apt/lists/*

COPY file_events.bt /opt/recorder/file_events.bt

# Some Docker hosts expose the directory without mounting tracefs there.
# Mount it inside the recorder only when the existing mount is unavailable.
ENTRYPOINT ["/bin/sh", "-ec", "if ! test -r /sys/kernel/tracing/available_events; then mount -t tracefs tracefs /sys/kernel/tracing; fi; exec bpftrace /opt/recorder/file_events.bt \"$@\"", "file-events"]
