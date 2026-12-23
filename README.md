# Europa

**Notebooks that think with you.**

Europa is a private notebook workspace that runs on your own computer. Your work
lives in ordinary Jupyter notebooks (`.ipynb`) in your own folders. An optional
Assistant plans an analysis with you, writes and runs the cells after you approve,
and reports what actually happened.

![Status: beta](https://img.shields.io/badge/status-beta-e08b63) ![License: BSD-3-Clause](https://img.shields.io/badge/license-BSD--3--Clause-a09d96)

Europa is in beta. It works well day to day, and some edges are still rough.

![Europa Home in dark mode](site/assets/screens/home-dark.png)

## What you can do

- **Pick up where you left off.** Home greets you with your recent projects and
  notebooks, quick ways to start something new, and what's new. Light and dark themes.
- **Work in real Jupyter notebooks.** Shift+Enter runs a cell. Changes save on their
  own. Tables and charts are saved with the notebook. Restarting Python clears your
  variables, never your notebook.
- **Plan with the Assistant.** Describe what you want to find out. It asks a few
  questions and proposes a plan. Approve it, ask for changes, or say no.
- **Let it do the work, and stay in charge.** After you approve, it writes and runs
  the cells and reports the results. Send a message at any time to correct it; the
  plan pauses until you agree on the next step.
- **Keep projects apart.** Each project has its own Python environment, so installing
  a package for one project never breaks another.
- **Share the computer, not the files.** Everyone on the machine can make an account,
  and each later account gets its own files.

![A notebook with an approved plan](site/assets/screens/notebook-plan.png)

## Quick start

You need macOS or Linux, Python 3.13, Node.js 24 with npm, and git.

```sh
git clone https://github.com/tlynx538/Europa.git && cd Europa
python3.13 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements.lock
.venv/bin/python -m ipykernel install --prefix .venv --name python3 --display-name "Python 3 (Europa)"
cd web && npm ci && npm run build && cd ..
.venv/bin/python -m uvicorn main:app --app-dir api/src --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000> and choose **Sign up**. Pick a username and a password
of at least 8 characters. A short first-run setup follows: a welcome, the Assistant
(pick a model, use practice mode, or skip), and a finish step that takes you Home.
You can skip it. Stop Europa with **Ctrl+C**.

Prefer `uv`? Replace the first two Python steps with
`uv venv --python 3.13 .venv` and
`uv pip sync --python .venv/bin/python --require-hashes requirements.lock`.

The Files page shows the folder you started Europa from. Set `EUROPA_WORKSPACE_ROOT`
to show a different folder. The [install guide](https://europa.vjaiwantx.co/docs/install/)
explains where everything else is kept.

## Turn on the Assistant

Europa works without the Assistant. Turn it on during first-run setup, or later from
your account menu → **Assistant settings…**: pick OpenRouter, OpenAI or any
OpenAI-compatible server (including a model on your own machine), or practice mode to
try the flow without a model. Each account has its own settings. A key you enter is kept
on this computer in a private file only your user can read, and is never shown again.

Advanced: you can set the Assistant for every account in `api/.env` (it is ignored by
git) or in environment variables, then restart Europa. These win over the app and lock
the matching fields in Assistant settings:

```sh
EUROPA_AGENT_PROVIDER=openrouter
OPENROUTER_API_KEY=your-key
EUROPA_AGENT_MODEL=your-model-id
```

See [Set up the Assistant](https://europa.vjaiwantx.co/docs/assistant/).

## Learn more

- [Install and run](https://europa.vjaiwantx.co/docs/install/)
- [Set up the Assistant](https://europa.vjaiwantx.co/docs/assistant/)
- [Using Europa](https://europa.vjaiwantx.co/docs/using/)
- [How it works](https://europa.vjaiwantx.co/docs/how-it-works/)
- [Working on Europa](https://europa.vjaiwantx.co/docs/develop/)
- [FAQ and safety](https://europa.vjaiwantx.co/docs/faq/)
- [Release notes](RELEASE_NOTES.md)

## Working on Europa

The Python server is in `api/src`, the web app in `web/`, and tests in `tests/`.
For a live-reloading UI, run the server on port 8000, then `cd web && npm run dev`.

```sh
.venv/bin/python -m pytest -q
cd web && npm test && npm run build
```

Coding agents start with [AGENTS.md](AGENTS.md). Design notes and test reports are in
[docs/engineering](docs/engineering/) ([index](docs/README.md)). The website source is
in `site/`.

## Safety

- Europa only listens on your own computer (`127.0.0.1`). Never expose it to a network.
- Python runs on your machine with your permissions. Do not run code you do not trust.
- With a hosted model, the notebook content the Assistant reads is sent to that
  provider.

## License

BSD 3-Clause. See [LICENSE](LICENSE).
