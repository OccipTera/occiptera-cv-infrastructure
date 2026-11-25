# Instructions for AI assistants working in this repository

This repository is `occiptera-cv-infrastructure`, the CV Foundry Azure infrastructure. It is one of
several repositories; the workspace repository (`occiptera-cv-workspace`) holds the cross-repository
rules and agent configuration. When you are working from the workspace, its `CLAUDE.md` applies first.

## Commits
- Plain sentences: what changed and why. Do not mention Claude, Anthropic or any AI tool, and add no `Co-Authored-By` trailer.
- Never commit or push to `development` or `main`, and never force-push. Every change gets its own branch cut from `origin/development` (`feat/`, `fix/`, `chore/` or `docs/`); push that branch and open a pull request.
- Never approve or merge a pull request and never enable auto-merge: the owner reviews and merges. The workspace `CLAUDE.md` ("Branches and pull requests") has the full rules.

## Rules for this repository
- Never change what runs in the apps: the deploy pipeline reads the live images and hands them to the
  templates; a template change must not roll a service back to a placeholder.
- The reusable workflows (`python-ci.yml`, `build-image.yml`, `deploy-app.yml`) are called by the other
  repositories at the tag `v1`; a change to one of them changes every repository's CI, so move the tag
  only on purpose.
- The variables the templates pass to the API must be ones the API reads (the API's
  `test_infra_settings.py` checks it against this checkout).
- Storage stays keyless: no account keys, access by managed identity.

See `QWEN.md` for the commands.
