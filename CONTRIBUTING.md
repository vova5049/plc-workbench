# Contributing

**English** · Polski niżej

Issues and pull requests are welcome, in English or Polish.

- **Safety first.** This toolkit can write to a real PLC. Read [SAFETY.md](SAFETY.md). Never add a
  step that writes to a device to tests or CI. A person runs device writes by hand.
- **Privacy.** Do not attach GX Works2 projects, PLC programs, serial captures or logs from a real
  installation unless you have the right to publish them. Remove names, addresses and serial numbers.
- **Security problems:** report them privately, see [SECURITY.md](SECURITY.md).
- **Evidence.** A claim about an instruction or the protocol needs a source: a manual page, a host
  test, or a bench result. Say which one. A simulator result is not a PLC measurement.
- **Before a pull request:** run the tests and both publication scanners.

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
python scripts/check_public.py --allow-missing-private
python scripts/check_history.py --allow-missing-private
```

The maintainer runs both scanners again with the private patterns before every publication.

- Commit messages describe the engineering change only.

---

Zgłoszenia i pull requesty mile widziane, po polsku albo po angielsku. Narzędzie może zapisywać do
prawdziwego PLC: przeczytaj `SAFETY.md`, nie dodawaj zapisu do urządzenia do testów ani CI. Nie dołączaj
projektów, programów ani nagrań z cudzych instalacji. Problemy bezpieczeństwa zgłaszaj prywatnie (`SECURITY.md`).
Przed pull requestem uruchom testy i oba skanery publikacji.
