# StudioFlow Agent Rules

- **Auto-commit & push after passing tests**: After every completed change where `pytest` (`.\.venv\Scripts\python.exe -m pytest -v`) passes, automatically stage, commit with a clear message, and `git push` to GitHub (`origin`).
- **Keep handoff docs current**: Update `HANDOFF.md` (and `BACKLOG.md` when milestones change) alongside completed changes.
