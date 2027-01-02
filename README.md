<p align="center">
  <img width="100%" src="https://raw.githubusercontent.com/datahub-project/ctx/main/docs/images/banner.png" alt="ctx, by DataHub. Teach your AI agents what only your team knows." />
</p>

<h1 align="center">Context as Code (<code>ctx</code>)</h1>

<p align="center">
  An open source CLI from DataHub to manage context the way you manage code, on top of open standards.<br />
  <b>Write it in git. Check it. Test it. Publish it.</b>
</p>

<p align="center">
  <a href="#quick-start"><b>Quick start</b></a> ·
  <a href="https://docs.datahub.com/docs/features/feature-guides/context/context-as-code"><b>Docs</b></a> ·
  <a href="https://datahub.com/slack"><b>Slack</b></a>
</p>

<p align="center">
  <a href="https://pypi.org/project/datahub-context/"><img src="https://img.shields.io/pypi/v/datahub-context.svg" alt="PyPI version" /></a>
  <a href="https://github.com/datahub-project/ctx/actions/workflows/ci.yml"><img src="https://github.com/datahub-project/ctx/actions/workflows/ci.yml/badge.svg" alt="CI status" /></a>
  <a href="https://github.com/datahub-project/ctx/blob/main/LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-blue.svg" alt="License: Apache 2.0" /></a>
</p>

## Why ctx

An analytics agent is only as good as what it knows about your data: which table to use, which filter everyone
forgets, what "active" means here. That knowledge usually lives in wikis, Slack threads and people's heads,
unreviewed and untested.

**ctx puts it in git, where it can be reviewed and tested.**

<p align="center">
  <img width="100%" src="https://raw.githubusercontent.com/datahub-project/ctx/main/docs/images/before-after.png" alt="The same question asked twice. Without ctx, the agent guesses the columns and counts test accounts. With ctx, it follows the team's guide, using churned_at and ignoring test accounts." />
</p>

<p align="center"><i>An example: the same question, before and after the team writes down how it counts churn.</i></p>

## What you get

- **Plain files in git:** guides, table notes, gotchas, decisions, runbooks and metric definitions, in
  [open formats](#open-standards).
- **Checks on every edit:** offline, in under a second.
- **Tests for your context:** evals are questions with a known answer. Every pull request runs the ones it affects, on
  `main` and on the branch, so you see whether an answer got better or worse before you merge. This needs an
  [eval harness](#what-needs-datahub).
- **Publishing on merge:** pages go to [DataHub](https://datahub.com), the open source context platform, where agents
  and people find them.
- **Ready for coding agents:** every repo comes with [skills and instructions](#use-it-with-your-coding-agent) for them.

<p align="center">
  <a href="https://youtu.be/KY5n2zPDJ8w?t=309"><img width="800" src="https://raw.githubusercontent.com/datahub-project/ctx/main/docs/images/watch-launch.png" alt="See how ctx works: watch the launch at the DataHub Town Hall on YouTube" /></a>
</p>

<p align="center"><i>From the launch in December 2026: the problem, a walkthrough, and what it's like for a team using it.</i></p>

## Quick start

You need Python 3.11 or later. You don't need DataHub. ctx is in public beta.

**1. Install ctx**

```bash
uv tool install datahub-context      # or: pipx install datahub-context, pip install datahub-context
ctx --version
```

**2. Create a repo and your first page**

```bash
ctx init acme-context --domain revenue      # a new repo, committed; or `ctx init . --embedded` in a data repo
cd acme-context
ctx new guide churn-by-segment --domain revenue --covers table:db.s.accounts
```

**3. Write what an agent should know**

Open `domains/revenue/guides/churn-by-segment.md` and replace the placeholders. A page is markdown with YAML
frontmatter:

```markdown
---
id: guide:churn-by-segment
type: Guide
title: Churn by segment
description: How to answer questions about churn by segment.
domain: domain:revenue
covers:
- table:db.s.accounts
---

# Churn by segment

Churn is counted per account, monthly. Use `db.s.accounts.churned_at`; ignore test accounts (`is_test = true`).
```

**4. Check it**

```console
$ ctx check
✓ 1 page, 0 evals: 0 errors, 0 warnings
```

**5. Add an eval that proves the guide works**

```bash
ctx new eval monthly-churn --domain revenue --covers guide:churn-by-segment \
  --question "What was churn last month?"
```

In `domains/revenue/evals/monthly-churn.yaml`, replace the placeholder `reference_query` with the SQL that answers the
question. Then:

```bash
ctx test --dry-run      # which evals this change would run, and why
ctx test                # the static tests, then the evals
ctx status              # where things stand, and what to run next
```

> **Running evals needs an eval harness**, a plugin that puts each question to your agent. DataHub Cloud provides one, or
> [write your own](https://github.com/datahub-project/ctx/blob/main/docs/plugins.md). Without one, `ctx test` runs its static tests
> and says `evals: not run: you need a compatible ctx eval harness; DataHub Cloud provides one`.

**Next:** go from install to a published page with the quickstart for
[open-source DataHub](https://docs.datahub.com/docs/features/feature-guides/context/context-as-code-quickstart) or
[DataHub Cloud](https://docs.datahub.com/docs/features/feature-guides/context/context-as-code-quickstart-cloud).

## Publish to DataHub

<p align="center">
  <img width="100%" src="https://raw.githubusercontent.com/datahub-project/ctx/main/docs/images/how-ctx-works.png" alt="In your git repo, a change is written, checked, tested and reviewed. On merge it is published to DataHub as a Context Document, where your agents find it over MCP." />
</p>

**1. Install the `deploy` extra**

```bash
uv tool install 'datahub-context[deploy]'      # or: pipx install --force 'datahub-context[deploy]'
```

**2. Point ctx at your DataHub**, the way the `datahub` CLI does: set `DATAHUB_GMS_URL` and `DATAHUB_GMS_TOKEN`, or use
`datahub init` or a profile if you have the [DataHub CLI](https://docs.datahub.com/docs/cli).

**3. Commit, preview and publish**

```bash
git add . && git commit -m "Add churn guide"      # ctx publishes what's committed
ctx doctor                                        # can this token publish the repo? Writes nothing.
ctx deploy --dry-run                              # what would be published
ctx deploy                                        # publish it
```

If the repo isn't on GitHub yet, ctx names the documents `local/<folder>`. Once it is, ctx publishes them again under the
GitHub name, so delete the `local/<folder>` copies from DataHub.

**4. Publish on every merge**

CI needs a DataHub that GitHub's runners can reach, so not `localhost`. Use a service account's token, because CI
publishes as that user.

Push the repo to GitHub, then store the secrets and protect `main`, so it needs passing checks and a code-owner review:

```bash
ctx init . --github acme/context --set-secrets --protect
```

The workflows `ctx init` wrote now run these steps for you. Merges only preview what they would publish. When the preview
looks right, set `deploy: merge` in `ctx.yaml` to publish for real.

| When | Workflow | What happens |
|---|---|---|
| Every pull request | `ctx-check`, `ctx-test` | Checks, then the evals the change affects, run on `main` and on the branch. The PR gets a comment with each answer on both sides. A worse answer on a `locked` eval fails the check; a new eval starts as `candidate`, which reports but never blocks. |
| Every merge to `main` | `ctx-deploy` | Publishes the pages to DataHub. A new repo starts in dry-run mode: each run lists what it would publish, and nothing is published until you set `deploy: merge` in `ctx.yaml`. |
| Hourly | `ctx-drift` | Opens an issue when DataHub differs from the repo, and when a newer ctx would update the repo's tooling. |

**What agents and people see:** each page becomes a
[Context Document](https://docs.datahub.com/docs/features/feature-guides/context/context-documents) in DataHub, published with
DataHub's own GitHub documents source. Agents connected [over MCP](https://docs.datahub.com/docs/features/feature-guides/mcp) can
read it. Each document carries:

- its owners, once `CODEOWNERS` names your real teams
- its tags and glossary terms
- its domain, once `ctx reconcile --write` has linked it and you've committed the result
- links to the tables it covers, once `ctx.yaml` names their platform

**Already have context?** `ctx import` brings in pages from DataHub or a folder of markdown, and `ctx reconcile` finds
DataHub documents that duplicate your pages.

## Use it with your coding agent

`ctx init` also writes `AGENTS.md`, `CLAUDE.md` and Claude Code skills, so a coding agent working in the repo follows the
same steps you do:

| Skill | What the agent does with it |
|---|---|
| `ctx-author` | Writes or changes a page, with the eval that tests it, and opens a pull request |
| `ctx-import` | Brings in context you already have, such as markdown docs, a wiki export or a semantic layer |
| `ctx-connect` | Links the repo to DataHub, finds duplicate pages and publishes |

## What needs DataHub

ctx works offline in any git repo. Publishing needs a DataHub, open source or DataHub Cloud. No DataHub yet?
[Run the open source version](https://github.com/datahub-project/datahub#quick-start) on your laptop.

| | Needs |
|---|---|
| `init`, `new`, `check`, `test --static`, `status`, `explain`, `standards`, `upgrade` | Nothing: they run offline |
| `deploy`, `doctor`, `reconcile`, `import datahub`, `init --from-datahub`, the drift check | Any DataHub. Publishing a page's OKF frontmatter needs DataHub 1.10 or later; on an earlier version, set `okf: false` and pages publish without it. |
| The evals in `ctx test` | An eval harness, installed next to ctx. DataHub Cloud provides one, which asks your DataHub's analytics agent; [docs/plugins.md](https://github.com/datahub-project/ctx/blob/main/docs/plugins.md) shows how to write one. |
| Evals that `ctx deploy` publishes for DataHub to run on a schedule; `ctx import evals` from DataHub | DataHub Cloud |

## Open standards

The files follow open standards, so any tool can read them. ctx is a tool that works with these standards, not a
standard of its own: it checks each file against its standard, and adds only what it needs to use them together in
one repo, such as where files go, ids and owners.

| Standard | For | Where |
|---|---|---|
| [OKF](https://github.com/open-knowledge-format/open-knowledge-format) (Open Knowledge Format) 0.2 | Every page: markdown with YAML frontmatter | Everywhere |
| [Apache Ossie](https://ossie.apache.org/) 0.3.0.dev0 (incubating) | Metrics and semantic models | `semantic/` |
| RDF 1.1 (Turtle) | Ontologies: shared classes and relations | `ontology/` |
| [ODCS](https://bitol-io.github.io/open-data-contract-standard/) v3 (Open Data Contract Standard) | Data contracts | `contracts/` |
| [Agent Skills](https://agentskills.io/specification) | Procedures an agent carries out, as `SKILL.md` bundles | `skills/` |

Every repo uses OKF, and any repo can hold skills. Turn on the others when you need them, for example `ctx standards
add ossie`, which adds its folders at the root and in each domain; `ctx standards list` shows what each is for.
`ctx.yaml` pins each version.

## Reference

<details>
<summary><b>What's in a context repo</b></summary>

```text
acme-context/
├── ctx.yaml                  # the repo's settings: domains, standards, rules, where it publishes
├── CODEOWNERS                # who reviews each domain
├── AGENTS.md, CLAUDE.md      # how to work in the repo, for coding agents
├── index.md                  # listings, kept up to date by `ctx check --fix`
├── domains/
│   └── revenue/
│       ├── domain.md         # what the domain covers
│       ├── gotchas.md
│       ├── guides/           # how to answer a kind of question
│       ├── tables/           # what a table means and how to use it
│       ├── decisions/
│       └── evals/            # questions with a known answer
├── shared/                   # glossary, routing, cross-domain guides and evals
├── runbooks/
├── schemas/                  # JSON schemas for the frontmatter, for editors
├── .claude/skills/           # ctx-author, ctx-connect, ctx-import
└── .github/workflows/        # ctx-check, ctx-test, ctx-test-labels, ctx-deploy, ctx-drift
```

Besides guides and table pages, a repo holds decisions, runbooks, routing and policy pages, metrics and semantic
models, and agent skills. `ctx new --help` lists every kind.

</details>

<details>
<summary><b>All commands</b></summary>

| Command | What it does |
|---|---|
| `ctx init` | Create a context repo, or `context/` inside a data repo (`--embedded`) |
| `ctx new <kind> <name>` | Start a page, eval, metric, semantic model or skill, with valid frontmatter in the right place |
| `ctx check` | Static checks: the standards, references, ids, owners. `--fix` applies the safe fixes |
| `ctx test` | Static tests, then the evals your change affects: did any answer get worse? |
| `ctx status` | Where things stand, and what to run next |
| `ctx explain [RULE\|TOPIC]` | How ctx works, and why a rule exists and how to fix it |
| `ctx standards` | List, add or remove the standards the repo uses |
| `ctx import` | Bring in markdown guides, DataHub documents or evals you already have |
| `ctx reconcile` | Find DataHub documents that duplicate your pages |
| `ctx cutover plan` | The admin steps that make git the source of truth in DataHub |
| `ctx doctor` | Check that a DataHub token can do what `ctx deploy` needs |
| `ctx deploy` | Publish the repo to DataHub |
| `ctx upgrade` | Update the repo's settings, workflows and agent files to what this version of ctx expects |
| `ctx plugins` | The installed plugins: eval harnesses, judges, checks, reporters, deploy hooks, importers |

Every command has `--help`. Which rules run is the repo's choice, set in `ctx.yaml` the way a linter's config is;
`ctx explain rules` lists them.

</details>

<details>
<summary><b>Optional extras</b></summary>

| Extra | For |
|---|---|
| `datahub-context[deploy]` | Publishing to DataHub (the CI workflows install it) |
| `datahub-context[rdf]` | Checking ontologies |
| `datahub-context[evals]` | Importing evals |

</details>

<details>
<summary><b>For agents and tools: JSON output, exit codes and the spec</b></summary>

Most commands take `--json` and print one `ctx/v1` object with `ok`, the results, `next` (the commands to run
next, in order) and `todo` (work that is not a command, such as a file to edit). A finding carries a rule id, a
path, a line and a fix; `ctx explain RULE --json` gives the reason and an example.

Exit codes: `0` ok; `1` findings, a regression or a conflict; `2` usage; `3` environment (credentials, a harness
that cannot run); `4` inconclusive: a blocking eval gave no result or mixed results, or the evals could not run.
Never read `4` as a pass.

[SPEC.md](https://github.com/datahub-project/ctx/blob/main/SPEC.md) describes how ctx behaves, for tools built on it: what it reads in a repo, the JSON output, the
exit codes, the rules and the evals. [docs/plugins.md](https://github.com/datahub-project/ctx/blob/main/docs/plugins.md) shows how to write an eval harness, judge, check or reporter.

</details>

## Telemetry

ctx sends anonymous usage and failure counts so its maintainers can fix what breaks. It is on by default, in CI too.
It never sends names, paths, URLs, page text, questions, answers or SQL; it does send an anonymous repo id and a random
machine id. By default, its requests carry your IP address, as any web request does, and an approximate location is
derived from it. Turn it off with `CTX_TELEMETRY_ENABLED=false`, `DATAHUB_TELEMETRY_ENABLED=false` or
`DO_NOT_TRACK=1`.
`ctx explain telemetry` lists exactly what is sent.

## Contributing

Questions or ideas? Ask in [DataHub Slack](https://datahub.com/slack) or [open an issue](https://github.com/datahub-project/ctx/issues).
See [CONTRIBUTING.md](https://github.com/datahub-project/ctx/blob/main/CONTRIBUTING.md): the tests need every extra (`uv run --all-extras pytest`).

Apache 2.0. See [LICENSE](https://github.com/datahub-project/ctx/blob/main/LICENSE) and [NOTICE](https://github.com/datahub-project/ctx/blob/main/NOTICE).
