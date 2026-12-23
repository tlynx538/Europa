# Europa documentation

Using Europa? Read the guides on the website: https://europa.vjaiwantx.co (its source is in [`site/`](../site/)).
Working on Europa? The engineering notes are in [`engineering/`](engineering/): architecture, contracts, safety reviews and validation reports.

## Key engineering notes

- [Agent workflow](engineering/agent-workflow.md): how to delegate, resume and validate work on this repository
- [Agent architecture](engineering/phase4-architecture.md): how the Assistant's tools, approvals and runs fit together
- [Notebook workflow](engineering/phase4e-notebook-workflow.md): questions before a plan, change notes, the notebook thread
- [Notebook persistence](engineering/notebook-persistence.md): `.ipynb` storage, revisions and execution records
- [Projects and conversations](engineering/conversational-notebooks.md): projects, plans, tasks, messages and comments
- [Project environments](engineering/phase4d-project-envs.md): per-project Python environments and package installs
- [Runtime provider](engineering/runtime-provider.md) and [runtime lifecycle](engineering/runtime-lifecycle.md): how kernels start, stop and get cleaned up
- [Containerd provider](engineering/containerd-provider.md): optional container runtimes on approved Linux machines
- [Safety review](engineering/phase3b-safety-review.md): storage, output rendering and runtime safety rules

Files named `phase*` are milestone designs and validation reports. Older ones may describe behavior that has since changed; the code and the newest notes win.
