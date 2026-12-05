---
name: Bug report
about: Report a calculation error, crash, or unexpected CLI/API behavior in zola-fx
title: "[bug] "
labels: ["bug"]
assignees: []
---

## Summary

A clear, concise description of the bug.

## Steps to reproduce

Include the exact CLI command or minimal Python snippet:

```bash
# Example:
# zola-fx position-size --pair EUR/GBP --balance 10000 --risk 1.0 --sl-pips 25 --quote-to-account 1.27
```

## Expected behavior

What you expected to happen (for FX math issues, please include your expected formula or hand calculation).

## Actual behavior

What happened instead, including the full output or error message.

## Environment

- `zola-fx` version (`zola-fx --version`):
- Python version (`python3 --version`):
- OS (Linux / macOS / Windows):

## Sample input data (optional)

Paste a minimal CSV/JSON snippet reproducing the issue (remove any personal account numbers or sensitive notes).

## Additional context

Any broker-specific conventions (pip size, contract size, lot step) or screenshots that help explain the issue.
