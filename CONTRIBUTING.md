# Contributing

1. Fork the repository and create a feature branch from `main`.
2. Set up a virtual environment and install dev dependencies:
   ```bash
   python -m venv .venv
   pip install -e ".[dev]"
   ```
3. Run linter and unit tests before opening a pull request:
   ```bash
   ruff check src tests
   pytest
   ```
4. Never commit real credentials, IP addresses, or private hostnames.
