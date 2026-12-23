# How-to guides

These guides walk you through using Cupola. If you are setting up a new machine, start with the step-by-step guide, which installs Cupola, runs one task and reads its results, and links to the other guides where they go into more detail.

- [**Step by step**](step_by_step.md): installing Cupola on a Linux machine, running one task, and reading its results
- [**Run tasks and score them**](run_benchmark.md): validating a task, running an agent, recording its commands, rescoring a run, and configuration
- [**Agent trace viewer**](view_agent_trace.md): exporting a run as a website, watching a run live in the console, and viewing traces from a remote machine
- [**Add a task**](add_task.md): scaffolding a task, writing `task.toml`, preparing reference data and implementing the four oracle phases
- [**Add an agent harness**](add_agent.md): the harnesses Cupola ships, subscription and API credentials, and adding a harness for another agent
- [**Run the tests**](testing.md): the unit, functional and integration tests, and their `pytest` markers

How Cupola works inside is described in [../architecture/README.md](../architecture/README.md).
