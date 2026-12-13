# Contributing

## Setup

Clone the repository and create a virtual environment:

```bash
git clone https://github.com/soulh34rt/NITREWRITTEN.git
cd NITREWRITTEN
python -m venv .venv
```

Activate it with `.venv\Scripts\Activate.ps1` in Windows PowerShell or `source .venv/bin/activate` on Linux/macOS. On Linux, install the system Tk package first (for Debian/Ubuntu: `sudo apt install python3-tk`).

Install development dependencies and run the checks:

```bash
pip install -r requirements-dev.txt
python -m pytest -q
ruff check .
```

## Commits

Use a concise, imperative commit subject and prefix it with the affected area when useful, matching the existing history (for example, `GUI:`, `Extraction:`, `CI:`, or `Docs:`).

## File safety

The app never permanently deletes files. Files removed from their managed locations are moved to `.nwnmods/trash/` so they can be recovered.