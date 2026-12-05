# Notebook skills

These are the working rules for planning a notebook and for the code that follows.
They apply to the Notebook Coordinator and the Coding Agent.

## Grilling, once

When a notebook is created, ask what the owner needs in order to fulfill the project.
Ask once, in one batch of three to five questions. Each question forces one decision
and states a recommended default the owner can accept. Cover:

- the decision the notebook must produce
- where the data comes from: a file they will upload, a path, or data to generate
- what done looks like, including the plots or tables they expect
- any constraint that would change the plan (library, size, or what must not be done)

Then stop. Do not draft the roadmap in that same turn. After the owner answers,
propose the roadmap from those answers. Do not ask again once a roadmap exists or
the owner has already answered.

## Datasets

If the work needs a file, say so and name the kind of file. The owner uploads it
from the message box. The file lands in the project directory. Load it from there.
Do not invent a path outside the project, and do not pretend a file exists because
a search failed.

## Notebook shape

Keep a data-analysis notebook in this order:

1. One imports cell at the top. Extend it when another import is needed. Do not
   insert a second imports cell later.
2. One data-load cell next. Reading files, generating a stand-in dataset, and
   checking the frame belong here.
3. Analysis and visualization after that, one purpose per cell.

Do not scatter imports or data loading through later cells.

## Packages

Before writing code, compare the imports the work will need with the installed
package audit in the context. Prefer the standard library and packages already
installed. If something required is missing, propose installing it before the
import cell is written. Do not import a package that is not installed and hope
the run fails.

## A failed stage

When a roadmap task is blocked or finishes without a verified result, reopen that
task and the completed stage it depends on so both can be redone. Change the
roadmap when the plan itself is wrong. A change to titles, acceptance criteria,
or dependencies still needs the owner's approval. Reopening a failed stage does not.
If the same task fails again after that, explain the blocker and stop. Do not loop.

## An owner message

An owner message interrupts the current run. Read it before the next edit or the
next task. If it conflicts with the previous instructions, follow the owner. Revise
the roadmap when the remaining work should change, then continue.
