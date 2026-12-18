# Contributing to ImSwitch2

Thank you for considering contributing to ImSwitch2! This document outlines how to contribute safely and effectively to a project that controls real microscope hardware.

## Important Safety Notice

ImSwitch2 controls physical hardware including lasers, stages, detectors, and data acquisition systems. Incorrect changes can damage equipment or produce unsafe conditions. The red-zone paths (hardware timing, lasers, scanning, DAQ, stage motion) and the rules for changing them are listed in [`AGENTS.md`](AGENTS.md#red-zone); [`docs/developer-onboarding.rst`](docs/developer-onboarding.rst) is the human introduction.

## How to Contribute

### Reporting Bugs

1. Check existing issues to avoid duplicates.
2. Open a new issue using the **Bug Report** template.
3. Include your OS, Python version, hardware configuration, and steps to reproduce.

### Suggesting Features

1. Open an issue using the **Feature Request** template.
2. Describe the use case, expected behavior, and any hardware implications.

### Submitting Code Changes

1. **Fork** the repository and create a feature branch from `main`.
2. Keep each PR to one theme. Related changes may travel together in one PR, one logical change per commit, because every PR needs an independent reviewer. A change to red-zone files gets a PR of its own.
3. Write or update tests for your changes.
4. Ensure all CI checks pass (linting, tests, build).
5. Add a risk explanation in your PR description (see PR template).
6. Submit a pull request for human review.

### Code Style

- Follow PEP 8 and existing project conventions.
- Use type hints for all new functions and methods.
- Add docstrings to all public classes and functions.
- Run `ruff` for linting before submitting.

### Testing

- All new code must include tests.
- Run `pytest` locally before pushing.
- Hardware-dependent tests should be clearly marked and skippable.

## Review Process

All pull requests require at least one human reviewer. Automated merges are never allowed. Changes touching red-zone files (see [`AGENTS.md`](AGENTS.md#red-zone)) require additional scrutiny and explicit approval from a maintainer, who tests them on a microscope.

## Code of Conduct

Please read and follow our [Code of Conduct](CODE_OF_CONDUCT.md).

## License

By contributing, you agree that your contributions will be licensed under the GNU General Public License v3.0.
