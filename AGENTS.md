# Repository agent instructions

## Agent skills

### Issue tracker

Track issues in this repository's GitHub Issues. See `docs/agents/issue-tracker.md`.

### Triage labels

Use the five default triage state labels. See `docs/agents/triage-labels.md`.

### Domain docs

Use the single-context layout: root `GLOSSARY.md` and `docs/adr/`. See `docs/agents/domain.md`.

## Domain documentation maintenance

- When updating ADRs, review existing ADRs for redundancy and currency, and prefer concise documentation. Delete ADRs that are no longer valid or have been superseded, or clearly mark them deprecated so they are not treated as active constraints.
- When updating `GLOSSARY.md` (case-insensitive filename), check whether existing entries are domain concepts, remove duplicate or redundant content, and move non-domain material to a suitable document to keep the glossary focused.
