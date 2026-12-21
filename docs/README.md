# Cupola documentation

The documentation is split into architecture notes, which explain how Cupola is put together and what it records and are where to start before you change its code, and how-to guides, which walk you through installing Cupola, running and scoring tasks, and adding tasks and agents of your own. Each directory also has its own index, [architecture/README.md](architecture/README.md) and [howtos/README.md](howtos/README.md).

## 1. Architecture

- [**Overview**](architecture/overview.md): what Cupola is, the four phases, the steps of a task run, and the source layout
- [**Runtime**](architecture/runtime.md): workspaces, agent execution, the monitors, Docker and local backends, credentials and output files
- [**Run records**](architecture/records.md): the files Cupola writes for each run, and what their fields mean
- [**Oracle**](architecture/oracle.md): how oracle classes are discovered, how checks work, and how a run is scored
- [**Glossary**](architecture/glossary.md): public classes, models, enums and functions, grouped by module

## 2. How-to guides

- [**Step by step**](howtos/step_by_step.md): installing Cupola on a Linux machine, running one task, and reading its results
- [**Run tasks and score them**](howtos/run_benchmark.md): validating a task, running an agent, recording its commands, rescoring a run, and configuration
- [**Agent trace viewer**](howtos/view_agent_trace.md): exporting a run as a website, watching a run live in the console, and viewing traces from a remote machine
- [**Add a task**](howtos/add_task.md): scaffolding a task, writing `task.toml`, preparing reference data and implementing the four oracle phases
- [**Add an agent harness**](howtos/add_agent.md): the harnesses Cupola ships, subscription and API credentials, and adding a harness for another agent
- [**Run the tests**](howtos/testing.md): the unit, functional and integration tests, and their `pytest` markers
