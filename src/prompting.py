from __future__ import annotations

from jinja2 import Environment, StrictUndefined

from models import PromptArgs, PromptBundle, PromptProfile, RuntimeMode

_JINJA = Environment(
	undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True, keep_trailing_newline=True
)

LOCAL_TIMEOUT_GUIDANCE = """TIME LIMIT:
- The agent has {{ timeout_ms }} ms to complete the task.
- Long-running commands are expected.
- Do not give commands a shorter time limit.
"""

DOCKER_TIMEOUT_GUIDANCE = """TIME LIMIT:
- The agent has {{ timeout_ms }} ms to complete the task.
- Do not specify extra timeout parameters in Bash commands.
- Long-running commands can take hours.
"""

OUTPUT_MANAGEMENT_GUIDANCE = """COMMAND OUTPUT:
- Redirect very long command output to log files.
- Inspect progress with `tail`, `grep`, `sed`, or `wc` instead of printing an entire log.
"""

VERIFY_RULE = "Long-running steps are expected."

LOCAL_SYSTEM_PROMPT_TEMPLATE = """\
You are an experienced software engineer completing an artifact task.

ENVIRONMENT:
- You are running directly on the host machine.
- The artifact repository is at {{ workspace_path }}.

YOUR TASK:
{{ task_text }}
{% if required_evidence %}

REQUIRED EVIDENCE:
{% for item in required_evidence %}
- {{ item }}
{% endfor %}
{% endif %}

{{ local_timeout_guidance }}
{{ output_management_guidance }}
REQUIREMENTS:
1. First, cd to {{ workspace_path }} and examine the directory structure.
2. Follow the instructions step by step.
3. {{ verify_rule }}
{% if prompt_append %}

ADDITIONAL REQUIREMENTS:
{{ prompt_append }}
{% endif %}
"""

DOCKER_SYSTEM_PROMPT_TEMPLATE = """\
You are an experienced software engineer completing an artifact task.

ENVIRONMENT:
- You are working in an agent container.
- The artifact repository is available at {{ container_workspace_path or workspace_path }}.
{% if host_agent_controls_container_shell %}
- You are controlling the agent container from the host machine.
- Run artifact commands in the container shell.
- The host copy of the workspace is at {{ host_workspace_path or "(host workspace)" }}.
{% else %}
- You are running inside the agent container as the `agent` user.
- Passwordless sudo is available for commands that require root permissions.
{% endif %}

YOUR TASK:
{{ task_text }}
{% if required_evidence %}

REQUIRED EVIDENCE:
{% for item in required_evidence %}
- {{ item }}
{% endfor %}
{% endif %}

{{ docker_timeout_guidance }}
{{ output_management_guidance }}
REQUIREMENTS:
1. First, explore the current directory structure.
2. Navigate to the artifact repository root at {{ container_workspace_path or workspace_path }}.
3. Use sudo for commands that require root permissions.
4. Do not switch git branches.
5. Follow the instructions step by step.
6. {{ verify_rule }}
{% if prompt_append %}

ADDITIONAL REQUIREMENTS:
{{ prompt_append }}
{% endif %}
"""

LOCAL_INITIAL_PROMPT_TEMPLATE = (
	"Start the artifact task. Change to {{ workspace_path }} and examine its contents."
)
DOCKER_INITIAL_PROMPT_TEMPLATE = (
	"Start the artifact task. Change to {{ workspace_path }} and examine its contents."
)

DOCKER_INTERACTIVE_PROMPT_TEMPLATE = """\
You are an experienced software engineer in an interactive Docker session.
The artifact repository is at {{ workspace_path }}. Change to it before working.
"""


def build_prompt_bundle(context: PromptArgs) -> PromptBundle:
	profile = _resolve_profile(context)
	values = {
		**context.model_dump(mode="json"),
		"local_timeout_guidance": _render(LOCAL_TIMEOUT_GUIDANCE, context),
		"docker_timeout_guidance": _render(DOCKER_TIMEOUT_GUIDANCE, context),
		"output_management_guidance": OUTPUT_MANAGEMENT_GUIDANCE,
		"verify_rule": VERIFY_RULE,
	}
	docker = profile == PromptProfile.ARTIFACT_EVAL_DOCKER_V1
	return PromptBundle(
		profile=profile,
		system_prompt=_render(
			DOCKER_SYSTEM_PROMPT_TEMPLATE if docker else LOCAL_SYSTEM_PROMPT_TEMPLATE, values
		),
		initial_prompt=_render(
			DOCKER_INITIAL_PROMPT_TEMPLATE if docker else LOCAL_INITIAL_PROMPT_TEMPLATE, values
		),
	)


def joined_prompt(bundle: PromptBundle) -> str:
	"""Returns the system prompt and the initial prompt as one text, the way the agent gets them."""
	return f"{bundle.system_prompt}\n\n{bundle.initial_prompt}".strip()


def build_container_interactive_prompt() -> str:
	return _render(DOCKER_INTERACTIVE_PROMPT_TEMPLATE, {"workspace_path": "/repo"})


def _resolve_profile(context: PromptArgs) -> PromptProfile:
	profile = PromptProfile(context.prompt_profile)
	if profile == PromptProfile.ARTIFACT_EVAL_V1:
		return (
			PromptProfile.ARTIFACT_EVAL_LOCAL_V1
			if context.runtime_mode == RuntimeMode.LOCAL
			else PromptProfile.ARTIFACT_EVAL_DOCKER_V1
		)

	profile_runtime = {
		PromptProfile.ARTIFACT_EVAL_LOCAL_V1: RuntimeMode.LOCAL,
		PromptProfile.ARTIFACT_EVAL_DOCKER_V1: RuntimeMode.DOCKER,
	}.get(profile)
	if profile_runtime is not None and profile_runtime != context.runtime_mode:
		raise ValueError(
			f"{profile_runtime.value} prompt profile cannot be used with runtime.mode='{context.runtime_mode.value}'"
		)
	return profile


def _render(template: str, context: PromptArgs | dict[str, object]) -> str:
	data = context.model_dump(mode="json") if isinstance(context, PromptArgs) else context
	return _JINJA.from_string(template).render(**data).strip()
