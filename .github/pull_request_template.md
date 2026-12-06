## What and why

## Checks

- [ ] `python -m pytest -q` passes
- [ ] `python scripts/check_public.py --allow-missing-private` and `python scripts/check_history.py --allow-missing-private` report 0 findings
- [ ] No step writes to a device in tests or CI
- [ ] No private data (programs, captures, names, serial numbers) in code, tests or docs
- [ ] Claims about instructions or the protocol name their source
