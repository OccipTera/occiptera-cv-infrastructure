# Project instructions: occiptera-cv-infrastructure

The CV Foundry Azure infrastructure: Bicep templates (`main.bicep`, `modules/`, `parameters/`), the
Entra setup script, the reusable workflows the other repositories call at the tag `v1`, and the
scripts that make the per-repository deployment identities.

## Commands
- Compile the templates: `az bicep build --file main.bicep --stdout > /dev/null`
- Compile the parameter files: `az bicep build-params --file parameters/<dev|prod>.bicepparam --stdout > /dev/null`
- Entra script dry run: `python entra/entra_setup.py --name ci --spa-redirect https://app.example.com/ --dry-run`
- Tests (what CI runs): `pip install pytest pyyaml` then `python -m pytest -q tests`
- What-if before a deployment: `az deployment group what-if -g <group> -f main.bicep -p parameters/<env>.bicepparam`

## Rules
1. Confirm every module, parameter and workflow input with a search before using it. Never invent any of them.
2. Never change what runs in the apps; the deploy pipeline reads the live images first.
3. The reusable workflows are shared: a change to one changes every repository's CI. Move the `v1` tag only on purpose.
4. The variables the templates pass to the API must be ones the API reads.
5. Storage stays keyless (managed identities); do not introduce account keys or secrets into the templates.
6. Never put secrets or machine-specific paths in committed files. Commit messages never mention an AI tool
   and carry no `Co-Authored-By` trailer. Do not push, and do not touch `development` or `main`; you work only on `qwen/lane-1`.
