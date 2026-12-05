# Phase 4E — Notebook flow

Status: implemented on `feature/phase4e-notebook-flow` for review. Not merged.

## What changed

1. **Model output.** Nemotron-style `<|open|>` tool tokens are stripped from the
   visible reply. When the tokens carry `ask_owner` questions, they become a real
   tool call. Tool arguments are coerced before validation: a question string, a
   roadmap task's `dependencies` or `status`, extra `read_notebook` fields, a blank
   `after_cell_id`, and a missing cell explanation.
2. **Kickoff.** Creating a notebook asks, once, what the owner needs (the decision,
   the data, and what done looks like). Each question states a recommended default.
   The roadmap is proposed after the owner answers. Later runs do not ask again.
   `docs/skills.md` is part of the Coordinator and Coding Agent prompt.
3. **A failed stage.** `reopen_task` sets a blocked or stalled task, and the
   completed stage it depends on, back to pending. That does not need a new
   approval. Changing titles, criteria, or dependencies still does. The harness
   asks the Coordinator to recover a failed coding task once. A second failure
   stops and is explained.
4. **Interrupt.** An owner message still cancels the run in progress. The next
   coding task also receives that message, and the Coding Agent sees recent owner
   messages in its context.
5. **Rendering.** Pandas HTML tables render in the page. Markdown (replies and
   markdown cells) uses tables and `mermaid` fences. Mermaid runs with strict
   security and the SVG is sanitized. Executable JavaScript output stays disabled.
6. **Packages.** The prompt includes a package audit of the project environment
   before any code is written. The Coding Agent may propose one install before
   the first cell, and still one install after an import error.
7. **Uploads.** The message box has **Upload dataset or file**. The file is
   written into the notebook's project directory (20 MB, plain names, not a
   notebook). A short owner message tells the Coordinator the path.
8. **Approvals.** A pending approval sits on the message box, with what it is
   asking for, and leaves once the decision is made.

The demo provider still walks approvals one at a time. `install_packages` remains
its own approval. Fences, uncertain-effect replay, and trusted-only task
completion are unchanged.
