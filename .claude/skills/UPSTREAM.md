# Upstream: trader-skill

These skills are vendored from https://github.com/Jakeschincariol/trader-skill (MIT, see `LICENSE-trader-skill`),
pinned at commit `5189e79b9a480755a3733ac9713f5353981dbe18` (2026-10-14, "The Trader skill: 11 Claude skills, v1.0").

## Taken

trader-alerts, trader-analyst, trader-broker, trader-budget, trader-news, trader-rebalance, trader-risk,
trader-screener, with their tests (`tests/test_<skill>.py`) and fixtures (`tests/fixtures/trader-<skill>/`).

## Left out

trader-copycat, trader-pelosi, trader-tax (other strategies; trader-tax applies US federal tax rules). None of the
kept scripts imports them; they are only mentioned in help texts.

## Local changes

The first commit holds the files exactly as upstream, except `tests/_load.py` (re-rooted to `.claude/skills/`) and
`tests/test_repo.py` (adapted to the 8 kept skills). Every later change to a vendored file is listed here with the
reason, and lands as its own commit.

| File | Change | Why |
|---|---|---|
| (none yet) | | |
