# Architecture

These notes describe how Cupola is put together, i.e., how a task is scored in four oracle phases, how a run executes the agent and records what it does, and what files each run writes. If you are new to the code, read the overview first, since the other notes build on its terms.

- [**Overview**](overview.md): what Cupola is, the four phases, the steps of a task run, and the source layout
- [**Runtime**](runtime.md): workspaces, agent execution, the monitors, Docker and local backends, credentials and output files
- [**Run records**](records.md): the files Cupola writes for each run, and what their fields mean
- [**Oracle**](oracle.md): how oracle classes are discovered, how checks work, and how a run is scored
- [**Glossary**](glossary.md): public classes, models, enums and functions, grouped by module

The how-to guides are in [../howtos/README.md](../howtos/README.md).
