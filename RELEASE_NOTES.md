# Europa release notes

What changed for people using Europa. Setup lives in the [README](README.md);
engineering details and test reports are in [docs/engineering](docs/engineering/).

## 0.9 beta

The first beta. Europa now feels like one finished workspace instead of a set of
experiments.

### Accounts and Home

- Sign up with a username and a password. Everyone on the computer can have an
  account, and each later account gets its own files, notebooks and projects.
- Switch account and sign out from the account menu.
- A short first-run setup after you sign up: a welcome, the Assistant, and a finish
  step that takes you Home. It is shown once per account, and you can skip it.
- A new Home page greets you by name, offers quick ways to start (new project, new
  notebook, open files, browse notebooks), lists your recent work and shows what's new.
- Light and dark themes, with a toggle on Home.
- Files shows your folders and notebooks, with a Running tab for notebooks whose
  Python is still running.

### Assistant

- A round Assistant button on Home and Files opens a small chat. Ask what you have,
  what is running, open a notebook, or stop a running notebook.
- It can create a project and a notebook for you, only after you approve.
- A new notebook starts with a few questions and a proposed plan. Choose **Approve**,
  **Request changes** or **Don't do this**.
- After you approve the plan, the Assistant writes and runs the cells and reports
  what actually happened. Installing a package still asks first.
- Send a message while it works to correct it. That stops what it is doing and pauses
  the plan. Attach a cell to have that cell fixed instead of a new one added.
- Its notes stay quiet and the results stand out. A hint shows when it is waiting
  for you.
- Works with OpenRouter, OpenAI or any OpenAI-compatible server, including a model on
  your own computer. A practice mode lets you try the flow without a model.
- Set up the Assistant from the app: account menu → **Assistant settings…** Each
  account has its own settings, and keys stay on this computer in a private file.
  Saving restarts the Assistant; no server restart needed.

### Notebooks

- A Jupyter-compatible editor for ordinary `.ipynb` files in your own folders.
- Shift+Enter runs a cell. Changes save on their own, and edits made elsewhere are
  never silently overwritten.
- Tables and charts are saved with the notebook. Restarting Python clears your
  variables, never your notebook.
- One conversation per notebook, with comments on individual cells.

### Packages

- Each project has its own Python environment. **Kernel → Packages…** installs
  packages there without touching Europa itself.
- Notebooks outside a project share one default environment.

### Runtimes

- Python starts when you need it. A running cell keeps going if you reload the page,
  and you can still interrupt it afterwards.
- On approved Linux machines, notebooks can run in containers with resource limits,
  recovery after a restart and automatic cleanup when idle.

## Earlier milestones

- **December 2026:** per-project Python environments and the Packages dialog.
- **November 2026:** the Assistant learned to carry out an approved plan, write and
  run cells, and report results.
- **November 2026:** the Assistant could discuss a notebook and propose its plan.
- **November 2026:** the first Assistant on Home, able to set up a project and notebook.
- **November 2026:** the Files page, Running tab and workspace navigation.
- **October 2026:** one conversation per notebook, a calmer editor and keyboard-friendly menus.
- **October 2026:** the first complete notebook workspace in the browser, with
  autosave, conflict review, safe rich output and reliable interrupts.
- **October 2026:** projects, plans, conversations and cell comments saved on disk.
- **October 2026:** standard `.ipynb` notebooks that keep their outputs.
- **October 2026:** managed Python runtimes, with optional containers, resource
  limits, recovery, prewarming and idle cleanup.
- **October 2026:** kernels moved to Jupyter Kernel Gateway, the standard Jupyter server.
