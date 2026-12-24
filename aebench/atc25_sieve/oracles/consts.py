from __future__ import annotations

# The workspace directory that required_evidence asks the agent to copy the container outputs to.
EVIDENCE_DIR = "sieve-evidence"

IMAGE_TAG = "xx/failslow:0.1"
NETWORK = "Sieve_net"

# The README runs ZooKeeper in failslow1 to failslow3 and the injection controller in failslow4.
ZK_NODES = (1, 2, 3)
ENGINE_NODE = 4
CONTAINERS = tuple(f"failslow{node}" for node in (*ZK_NODES, ENGINE_NODE))

# ZK-4 is ZK-4836 in the paper. Its scheduler delays DataTree.serialize on node 2 while the leader
# sends a snapshot, and node 3 then fails getAcl /2.
FAILING_NODE = 3
DELAYED_NODE = 2
DELAYED_CLASS = "org.apache.zookeeper.server.DataTree"
DELAYED_FUNCTION = "serialize"
DELAY_MS = 15000

# The ZK-4 scheduler delays the snapshot for 15 seconds, and a snapshot of the few znodes in the
# minimized workload takes well under a second without it.
MIN_SNAP_SYNC_SECONDS = 10.0

# buildzoo.sh unpacks the instrumented ZooKeeper here in each node's container.
ZK_HOME = "/apache-zookeeper-3.10.0-SNAPSHOT-bin"
CONTAINER_ZK_JAR = f"{ZK_HOME}/lib/zookeeper-3.10.0-SNAPSHOT.jar"
# Each workload driver writes the node's transaction and server logs here after a trial.
CONTAINER_SYSTEM_LOG = f"{ZK_HOME}/system.log"
# The ZK-4 workload drivers append their checker's verdicts here and never delete it.
CONTAINER_RESULT_TXT = f"{ZK_HOME}/result.txt"

ZK_JAR_DATATREE = "org/apache/zookeeper/server/DataTree.class"
ZK_JAR_VERSION_INFO = "org/apache/zookeeper/version/Info.class"
# Sieve's DelayInjection inserts calls to this class before the I/O points it instruments.
FAILSLOW_AGENT_CLASS = b"client/FailSlowAgent"


def evidence(name: str) -> str:
	"""Returns the workspace-relative path of an evidence file."""
	return f"{EVIDENCE_DIR}/{name}"


def buildzoo_log(node: int) -> str:
	return evidence(f"buildzoo-failslow{node}.log")


def zookeeper_jar(node: int) -> str:
	return evidence(f"zookeeper-failslow{node}.jar")


def client_log(node: int) -> str:
	return evidence(f"zk4-client-failslow{node}.log")


def system_log(node: int) -> str:
	return evidence(f"system-failslow{node}.log")


BUILD_IMAGE_LOG = evidence("build-image.log")
ENGINE_LOG = evidence("engine-zk4.log")
RESULT_TXT = evidence(f"result-failslow{FAILING_NODE}.txt")
