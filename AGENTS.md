# Repository Guidelines

## Project Structure & Module Organization
This repository is a small `src`-layout Python package. Core code lives in `src/telethon_cli/`: `app.py` builds the CLI, `runtime.py` owns Telegram client execution, `registry.py` discovers callable coverage, `serialization.py` handles JSON input/output, and `config.py` loads env-based credentials. Package metadata and the console entry point live in `pyproject.toml`. Usage examples are documented in `README.md`. There is no committed `tests/` directory yet; add one at the repository root and mirror the package structure when introducing automated tests.

## Build, Test, and Development Commands
- `python -m pip install -e .` installs the package in editable mode for local development.
- `python -m telethon_cli registry public --output json` exercises the CLI without requiring a shell-installed entry point.
- `telethon-cli users get-me --output json` is the main runtime smoke test once `TG_API_ID`, `TG_API_HASH`, and `TG_SESSION` are set.
- `python -m build` creates source and wheel distributions in `dist/`.
- `python -m pytest` should be the default test command once tests are added locally.

## Coding Style & Naming Conventions
Follow the existing style: 4-space indentation, `snake_case` for functions and modules, `UPPER_CASE` for constants, and kebab-case for CLI flags such as `--client-invoke`. Keep modules focused and stdlib-first where practical. Match the repository's direct, explicit error handling with `CLIError`, and prefer small helpers over deeply nested argument parsing blocks.

## Testing Guidelines
Use `pytest` and place tests in `tests/test_<module>.py`, mirroring `src/telethon_cli/`. Prioritize coverage around argument binding, JSON materialization, serialization, and configuration validation. For Telethon-dependent behavior, prefer mocks or clearly documented manual verification steps rather than relying on live Telegram access in every test.

## Commit & Pull Request Guidelines
The current history uses short, imperative subjects such as `Initial import of telethon-cli`. Keep commits focused and use the same style. Pull requests should describe behavior changes, list verification steps, and include example CLI commands when output or arguments change.

## Security & Configuration Tips
Never commit Telegram credentials or session files. Use `TG_API_ID`, `TG_API_HASH`, and `TG_SESSION` from the environment, and scrub command examples before sharing logs in issues or reviews. Legacy `TELETHON_*` names remain compatibility aliases only.
