# Changelog

## 0.2.0 (2026-12-24)

Security: the command policy let "read-only" commands run programs, write files and read outside
the checkout. Each case below passed `check_command` before this release and has a regression test.

- `rg --pre`, `sort --compress-program` and `git grep -O` / `--open-files-in-pager` ran an arbitrary
  program, including when tests were turned off or the OS sandbox was missing, the two cases in which
  the pull request's code must not run at all.
- `$VAR` expansion was allowed, so `echo $ANTHROPIC_API_KEY | cut -c8-` printed the key in a shape
  the redaction pattern does not match, and `cat $HOME/...` read outside the checkout.
- Globs and brace expansion were checked as literal text: `cat .git/conf*` and `cat .git/{config,HEAD}`
  read `.git/config`. Globs are now checked against the files they match; braces are refused.
- Files could be written with `uniq IN OUT`, `git diff --output`, `find -fprint0`, `>&1name`,
  `ruff --fix`, `ruff format`, `black`, `isort`, `eslint --fix` and `tsc` without `--noEmit`.
- `--files0-from` (read a list of paths from a file) is refused for every command.

Fixes

- Evals and the checkout tests failed on Windows: the eval patch was written in text mode (CRLF) and
  `git apply` rejected it. A `.gitattributes` also keeps the fixtures LF.
- Checkouts were never deleted on Windows, because git's read-only object files made
  `rmtree(ignore_errors=True)` give up silently.

Action and project

- The action passes every input through environment variables, installs the agent in its own
  virtual environment, skips with a notice when no API key is available (pull requests from forks),
  and has a `review-event` input. The README recommends pinning it to a commit.
- CI tests Python 3.11 to 3.14 with every action pinned to a commit, and cancels superseded runs.
  Dependabot covers actions, pip and the Dockerfile.
