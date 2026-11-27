# Research Topic and Content Assessment Platform

English | [简体中文](README.md)

An agent workspace for researchers and research program managers with two distinct workflows: topic discovery and content assessment.

## Capabilities

- Topic discovery turns a research direction into a search plan, research gaps, and candidate questions.
- Content assessment extracts claims and indicators from papers or project material and analyzes them against literature evidence.
- Both workflows provide task creation, progress, history, file handling, and reports, with separate task states and outputs.

## Code and setup

`源码/backend/` contains the Python API and agents; `源码/frontend/web/` is the Vue UI; `源码/database/` holds initialization material; `源码/docker/` has deployment examples; `源码/tests/` contains tests. The backend starts at `源码/backend/app/main.py`. The local Compose example is `源码/docker/compose.local.yml`.

You need Python 3.11, Node.js 20, MongoDB, and your own model, literature search, full-text, and sensitive-content services. Python dependencies are in `源码/pyproject.toml`; frontend dependencies are in `源码/frontend/web/package.json`.

## Configuration

Set model keys, database credentials, test accounts, session signing keys, and external service URLs through backend environment variables. The former fixed frontend login and caller-supplied identity scope have been withdrawn. Private APIs require a server-verified signed HttpOnly session. Test authentication is disabled by default and real platform SSO is not implemented. The optional one-click demo uses a dedicated shared identity in test/testing only; its task and material data are shared. See the Chinese README and archived test deployment records for current configuration boundaries.

## Verification and limits

A research-proposal agent appears in historical plans but is not a third verified workflow. Real task replay fixtures and reports are excluded, so some historical QA cases need replacement data. Historical records report a test v1.7 deployment on 2026-11-25, including login/logout, closed backend host port, and one-click demo checks. This library review did not repeat live checks. The original security scan was not rerun; production SSO and HTTPS gateway validation remain separate. The current manifest requires v5 public-case snapshots, while the library has nine v2 gzip files and no v5 snapshot directory.

See the [publication notes](仓库发布说明.md) for the included files. Local archives remain outside the repository.
