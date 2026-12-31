# Blog <!-- omit from toc -->

Pieter Viljoen's blog, and the tooling that builds, verifies, and deploys it.

The blog's public address is [blog.insanegenius.com][blog-link].

## Build and Distribution <!-- omit from toc -->

- **Source Code**: [GitHub][github-link], holding the source, issues, discussions, and CI/CD pipelines.
- **Versioned Releases**: [GitHub Releases][releases-link], version-tagged source archives.

### Build Status <!-- omit from toc -->

[![Release Status][release-status-shield]][actions-link]\
[![Last Commit][last-commit-shield]][commits-link]\
[![Coverage][coverage-shield]][coverage-link]

### Releases <!-- omit from toc -->

Releases ship on demand.

[![GitHub Release][release-version-shield]][releases-link]\
[![GitHub Pre-Release][pre-release-version-shield]][releases-link]

### Release Notes <!-- omit from toc -->

**Version**: 1.0

**Summary**:

- The blog moved from WordPress to a Hugo site built and verified by GitHub Actions and served by Caddy.
- The Viljoen family page moved off the blog to its own site at viljoen.family, shipped and deployed with the blog.
- The public addresses cut over separately.

See [Release History][history] for complete release notes and older versions.

## Table of Contents <!-- omit from toc -->

- [Overview](#overview)
- [Migration from WordPress](#migration-from-wordpress)
- [The Family Site](#the-family-site)
- [How a Change Reaches the Site](#how-a-change-reaches-the-site)
  - [Keeping Personal Data Off the Site](#keeping-personal-data-off-the-site)
  - [What Happens While the Site Runs](#what-happens-while-the-site-runs)
- [Configuration](#configuration)
- [Questions or Issues](#questions-or-issues)
- [Development Environment Setup](#development-environment-setup)
- [3rd Party Tools](#3rd-party-tools)
- [License](#license)

## Overview

A personal technical blog, published as a static site and served from a host the author owns. It holds the writing itself and everything needed to put it online, so the site is reproducible from this repository alone.

Three parts, each with a distinct job:

- **The content**, one file per URL, in a tree that mirrors the addresses it serves.
- **The URL contract**, the full set of addresses the site answers, and the gates that prove it still answers them.
- **The deploy tooling**, which builds a release, verifies it, and swaps it into place atomically.

The site answers far more addresses than it renders pages, because it has served the same domain across earlier platforms whose address shapes are still in search indexes and in other people's links. The extra addresses are redirects the web server satisfies, and they are why the contract is enforced rather than assumed: a missing page is obvious, while a missing redirect is silent and surfaces months later as traffic that stopped arriving. Two gates cover it. One checks the built output before a release is installed, and one checks a running server, because a redirect is the server's job and no build can prove it.

Deployment is a release directory plus a symlink. A build is installed alongside its predecessors, verified, and made live by swapping one link, so a rollback is the same swap in reverse. See [OPERATIONS.md][operations].

## Migration from WordPress

The site has served the same domain since 2008, across three platforms: Blogger until 2012, WordPress until 2026, and Hugo from then on. Converting the posts took an afternoon. Preserving sixteen years of inbound links was the work, and it is why this repository carries a URL contract and gates it rather than trusting the build.

How it was done is in [`capture/README.md`][capture-readme], and the account of it is a post on the site, [Moving This Blog From WordPress to Hugo][migration-post]. It covers what a WordPress export holds and what it leaves out, why the sitemap named barely a tenth of the addresses the site was actually serving, how the Blogger-era permalinks resolve through a lookup table rather than a pattern, why media fetched over HTTP is not the same bytes as the media in the export and only a content hash tells them apart, and which Hugo default moves every taxonomy archive to a new address without reporting anything.

## The Family Site

The Viljoen family page, once a page on this blog, is its own site at [viljoen.family][family-link]. It is a single hand-written page in English and Afrikaans with no build step, and its source is [`sites/viljoen.family/`][family-site]. [GENEALOGY.md][genealogy] defines the lineage notation it uses.

It ships with the blog rather than beside it. The release script copies it into the blog's bundle, and the same Caddy container serves it from its own site block. A family change therefore deploys and rolls back as a blog release. The site block sends a browser whose first language is Afrikaans from `/` to `/af/`. The blog's old `/viljoen-family/` address and its short link redirect to the new site. The live gate checks both languages when `SITE_EXTRA_BASE_URL` is set, and a deploy runs that check too.

[OPERATIONS.md][operations-family] holds its host names, its web-server block, and the rollback caveats. Its own [README][family-readme] covers previewing it locally.

## How a Change Reaches the Site

A change starts on a branch in this repository and ends as bytes on a VPS. Every stage carries a gate, and three of them add a human read, because the failure this repository exists to catch is an address that stops answering, and no check that skips a running server can see one.

Both deploys are manual workflow dispatches, so a merge publishes nothing and each environment goes live by a deliberate run.

[`WORKFLOW.md`][workflow] states the same CI machinery as a contract for tooling, and [`OPERATIONS.md`][operations] holds the procedure to run at a keyboard.

```mermaid
flowchart LR
  subgraph local["1. On a branch"]
    direction TB
    w["New branch, write the post"] --> b["Build, warnings are fatal"]
    b --> p["Gate: every page that must render, renders"]
    p --> m["Release onto the local mirror"]
    m --> l["Gate: every URL in the contract, against a running server"]
    l --> e1["Human: read the page"]
  end

  subgraph gh["2. On GitHub"]
    direction TB
    pr["Pull request into develop"] --> ci["CI: lint, spelling, build, URL parity"]
    ci --> rv["Automated review, then a human squash merge"]
  end

  subgraph stg["3. Staging, behind the auth gate"]
    direction TB
    ds["Dispatch: deploy staging"] --> ls["Gate: every URL in the contract, run by CI"]
    ls --> e2["Human: read staging"]
  end

  subgraph prd["4. Production, public"]
    direction TB
    pm["Pull request: develop into main"] --> dp["Dispatch: deploy production"]
    dp --> lp["Gate: one URL per contract class, run by CI"]
    lp --> e3["Human: read production"]
  end

  local --> gh
  gh --> stg
  stg --> prd
```

**1. Write on a branch, and prove the artifact locally.** A post is a Markdown file under `content/posts/`, written on a feature branch with whatever editor the author prefers. [CONTENT.md][content] holds where it goes, what its front matter carries, and how it is written, since no gate has an opinion about the writing. The build treats a warning as fatal, so a deprecated theme API fails it rather than accumulating. The build gate then checks the render half of the contract, which is every address that must return a page.

Most of the contract is not pages, though. It is redirects, and a redirect is the web server's job, so no build reaches them. The release installs onto a mirror on the maintainer's own network, which runs the same Caddy container and the same bundle as the server behind the same Traefik front end. The live gate follows every URL in the contract against that mirror and checks each redirect's destination rather than its status code. A human then reads the page, because no gate has an opinion about the writing.

**2. Open a pull request into `develop`.** CI runs lint, spelling, workflow and config validation, the build, and the render gate on a clean checkout. It does not prove the redirects, which is why the local run is a prerequisite rather than a convenience: a change to the Caddy config or to a redirect map goes green in CI while the redirect it broke stays broken. An automated review runs against the branch, and a human squash-merges it.

**3. Deploy to staging.** A dispatched workflow builds the commit, uploads the release, flips the symlink, and runs the same live gate from CI against the running site. The local mirror proves the artifact, and staging proves the infrastructure that exists only on the server: routing, TLS, the deploy key, and its confined transport. Staging keeps its authentication gate on and the check presents a token, so a byte-identical copy of the public site is never exposed to a crawler. A human then reads it.

**4. Promote, and deploy production.** `develop` merges into `main` through a pull request, and production is a second dispatch that accepts `main` alone. The same gate runs a third time, against the production `SITE_BASE_URL` and with no token. It requests one URL from each class of the contract rather than every URL. The edge bans a client that requests more than 40 distinct pages in a burst. The host exempts this site's names, but the sample stays under that limit without the exemption. The mirror and staging have already proven the whole contract. A human then reads the result.

Each branch feeds one environment:

```mermaid
flowchart LR
  feat["feature branch"] -->|squash| dev["develop"]
  dev -->|merge commit| main["main"]
  dev -.->|manual dispatch| stg["staging site"]
  main -.->|manual dispatch| prod["production site"]
```

### Keeping Personal Data Off the Site

A post is public the moment it deploys, and a photo or a pasted configuration can carry more than its author meant to publish. Three gates keep personal data out. Each runs in this repository's validate action on every pull request, under the required status check, so a finding blocks the merge.

- **Image metadata.** Before an image is committed, its author runs [`scripts/normalize_media.py`][normalize-media], which strips it to an allowlist of what it needs to render. That is its dimensions, a pinned color profile, and on a JPEG its orientation. A JPEG keeps its capture time only when nothing else in its Exif fails the gate. Location, device, and authorship are not on the list, so they go without anyone having to name them. The removal is lossless, and a file it cannot clean unambiguously is refused rather than guessed at. [`checks/media_metadata_gate.py`][media-metadata-gate] is the gate, and it fails the build on anything left over. It reads inside a `.zip` and the family site's PNG and icon files too.
- **Redactions.** A house number, a face, or a serial number is covered with a flat opaque fill, never a blur. A fill on an image already published is declared in [`checks/media-redactions.json`][media-redactions] and applied by a script. [`checks/media_redactions_gate.py`][media-redactions-gate] fails when a redacted file no longer matches its recorded hash, which is how a quietly restored original is caught.
- **Text.** [`checks/text_pii_gate.py`][text-pii-gate] reads every page and post under `content/` outside the imported archive years, front matter and code blocks included. It reports email addresses, hardware addresses, public IP addresses, coordinates, street addresses, and phone numbers. It also reports a URL that carries coordinates or names one specific sensor or station. A finding names the file, the line, and the class, never the value, so the CI log does not republish it. A value a post prints on purpose is declared in an allow file with a reason, and an entry that stops matching fails the gate.

What no gate can judge, whether a picture locates the home or identifies a person, is the checklist in [CONTENT.md][content].

### What Happens While the Site Runs

Publishing is half of it. The other half runs on its own cadence, because the contract proves only the addresses someone wrote down.

```mermaid
flowchart LR
  site["Production, serving"] --> log["Edge access log, one line per request"]
  log --> outward["Outward: asked for, and not here"]
  log --> inward["Inward: here, and never asked for"]
  outward --> add["Add the address to the contract, add a redirect"]
  add --> next["Ships with the next change, top of the pipeline"]
  inward --> judge["Decide whether unread content is preservation or clutter"]
  site --> cfg["Host configuration archived off the VPS"]
  cfg --> rebuild["A rebuild restores the config and redeploys"]
```

**Real traffic is the only source that finds what the contract misses.** Every request to the host is recorded at the edge, one line per request, and the review runs in two directions. The outward pass reads non-200 responses. A 404 on a path shaped like real content means an old link nobody recorded, and the fix is to add the address to the contract and add a redirect, which then ships through the pipeline above like any other change. Scanners probing for `wp-login.php` dominate the raw count and are filtered by shape rather than investigated. The inward pass subtracts every address that has ever answered 200 from the set the site builds, which names content no reader has reached. That evidence accumulates slowly, and it is the only thing that settles whether media the old platform never published is worth carrying.

**Backups protect the server rather than the site.** The site is reproducible from this repository by running a deploy, so what is worth keeping is the host's configuration: the container definitions, the proxy configuration, and the deploy account with its restricted key. A bare-metal restore rebuilds the host, restores that configuration, and deploys again. A procedure that backs up the deploy root protects a copy of something git already holds.

[OPERATIONS.md][operations] holds the detail: the commands, the environments, the rollback, and the three log tiers with what each cannot see.

## Configuration

| Path | Holds |
| --- | --- |
| [`hugo.yaml`][hugo-config] | site configuration, taxonomy URLs, and the feed name |
| [`checks/`][checks] | the URL contract and the gates that enforce it |
| [`deploy/`][deploy] | the release script, the web-server config, and the redirect maps |
| [`sites/viljoen.family/`][family-site] | the family site, served beside the blog from the same release |
| [`capture/`][capture] | the migration's provenance tooling, and how the site was derived from the old platform's exports |
| [`ENVIRONMENT.md`][environment] | every configuration value, described once |

Every configuration value is described in [ENVIRONMENT.md][environment]. The deploy procedure and the server layout are in [OPERATIONS.md][operations].

## Questions or Issues

To discuss a post, ask a question, or suggest an idea, use [Discussions][discussions-link]. The footer of every page on both sites links there. The site itself carries no comment system, deliberately. Comments on the old platform were closed years ago. A static site has nowhere to put them without adding a third-party service that outlives its usefulness. Discussions gives a reader somewhere to respond without the site taking on a moving part.

For a defect in the site or the tooling, open an [Issue][issues-link]. Examples are a broken link, a missing redirect, and a page that renders wrongly. See [`CONTRIBUTING.md`][contributing] for what a report needs.

## Development Environment Setup

The required tools and their install commands are listed in [deploy/README.md][deploy-readme]. Hugo must be the extended build.

Build the site and verify it against the URL contract and both sites' Content-Security-Policies:

```sh
hugo --gc --minify --panicOnWarning
uv run --no-project checks/url_parity_gate.py public
uv run --no-project checks/csp_gate.py public
```

Build a release and verify it against a running server:

```sh
set -e
set -a; . ~/.secrets/blog_local_production.env; set +a
RELEASE="$(git rev-parse --short HEAD)"
ENV_FILE=~/.secrets/blog_local_production.env deploy/make-release.sh "" "$RELEASE"
EXPECT_RELEASE="$RELEASE" checks/check-live-urls.sh "$SITE_BASE_URL"
```

The deploy root and the base URL come from a file per environment in `~/.secrets/`, named `blog_<server>_<environment>.env`, copied from [example.env][env-example] and selected with `ENV_FILE`. Make each one mode 600, since `make-release.sh` refuses a file that group or other can read. `~/.secrets/blog_local_production.env` is the one read when `ENV_FILE` is unset. The real files live on the host, never in this checkout.

## 3rd Party Tools

The third-party tools, libraries, and actions this project depends on.

- [actionlint][actionlint-link]: GitHub Actions workflow linter.
- [brotli][brotli-link]: Compression algorithm and command-line tool.
- [Caddy][caddy-link]: Web server.
- [chetan/git-restore-mtime-action][chetan-git-restore-mtime-action-link]: GitHub action that restores file modification times from git history.
- [Codecov][codecov-link]: Coverage reporting service.
- [CodeRabbit][coderabbit-link]: AI code review service.
- [coverage.py][coveragepy-link]: Code coverage tool for Python.
- [cspell][cspell-link]: Spell checker.
- [Docker][docker-link]: Container build and runtime platform.
- [editorconfig-checker][editorconfig-checker-link]: Line-ending and whitespace linter.
- [FFmpeg][ffmpeg-link]: Media transcoder.
- [GitHub Actions][github-actions-link]: CI and automation runner.
- [GitHub CLI][github-cli-link]: Command-line client for GitHub.
- [GitHub Copilot][github-copilot-link]: AI coding assistant and code reviewer.
- [GitHub Dependabot][github-dependabot-link]: Dependency update bot.
- [Hugo][hugo-link]: Static site generator.
- [jq][jq-link]: JSON processor.
- [markdownlint-cli2][markdownlint-cli2-link]: Markdown linter.
- [mypy][mypy-link]: Static type checker for Python.
- [Nerdbank.GitVersioning][nerdbank-gitversioning-link]: Version computation from git height.
- [PaperMod][papermod-link]: Hugo theme.
- [Pillow][pillow-link]: Imaging library for Python.
- [Playwright][playwright-link]: Browser automation framework.
- [pre-commit][pre-commit-link]: Git hook manager.
- [pyright][pyright-link]: Static type checker for Python.
- [pytest][pytest-link]: Test framework for Python.
- [pytest-cov][pytest-cov-link]: Coverage plugin for pytest.
- [PyYAML][pyyaml-link]: YAML parser for Python.
- [Qodo][qodo-link]: AI code review service.
- [rsync][rsync-link]: File synchronization and transfer tool.
- [ruff][ruff-link]: Python linter and formatter.
- [ShellCheck][shellcheck-link]: Shell script linter.
- [shfmt][shfmt-link]: Shell script formatter.
- [uv][uv-link]: Python package and project manager.
- [wp2hugo][wp2hugo-link]: WordPress to Hugo converter.

## License

Licensed under the [MIT License][license]\
![GitHub License][license-shield]

<!-- Shields -->

[coverage-shield]: https://img.shields.io/codecov/c/github/ptr727/Blog/main?logo=codecov&label=Coverage
[last-commit-shield]: https://img.shields.io/github/last-commit/ptr727/Blog?logo=github&label=Last%20Commit
[license-shield]: https://img.shields.io/github/license/ptr727/Blog?label=License
[pre-release-version-shield]: https://img.shields.io/github/v/release/ptr727/Blog?include_prereleases&filter=*-g*&label=GitHub%20Pre-Release&logo=github
[release-status-shield]: https://img.shields.io/github/actions/workflow/status/ptr727/Blog/publish-release.yml?event=workflow_dispatch&logo=github&label=Release%20Status
[release-version-shield]: https://img.shields.io/github/v/release/ptr727/Blog?logo=github&label=GitHub%20Release

<!-- Distribution -->

[actions-link]: https://github.com/ptr727/Blog/actions
[commits-link]: https://github.com/ptr727/Blog/commits
[discussions-link]: https://github.com/ptr727/Blog/discussions
[github-link]: https://github.com/ptr727/Blog
[issues-link]: https://github.com/ptr727/Blog/issues
[releases-link]: https://github.com/ptr727/Blog/releases

<!-- Repo -->

[capture]: ./capture/
[capture-readme]: ./capture/README.md
[checks]: ./checks/
[content]: ./CONTENT.md
[contributing]: ./CONTRIBUTING.md
[deploy]: ./deploy/
[deploy-readme]: ./deploy/README.md
[env-example]: ./.secrets/example.env
[environment]: ./ENVIRONMENT.md
[family-readme]: ./sites/viljoen.family/README.md
[family-site]: ./sites/viljoen.family/
[genealogy]: ./GENEALOGY.md
[history]: ./HISTORY.md
[hugo-config]: ./hugo.yaml
[license]: ./LICENSE
[media-metadata-gate]: ./checks/media_metadata_gate.py
[media-redactions]: ./checks/media-redactions.json
[media-redactions-gate]: ./checks/media_redactions_gate.py
[migration-post]: ./content/posts/2026/08/01/moving-this-blog-from-wordpress-to-hugo.md
[normalize-media]: ./scripts/normalize_media.py
[operations]: ./OPERATIONS.md
[operations-family]: ./OPERATIONS.md#the-family-site
[text-pii-gate]: ./checks/text_pii_gate.py
[workflow]: ./WORKFLOW.md

<!-- External -->

[actionlint-link]: https://github.com/rhysd/actionlint
[blog-link]: https://blog.insanegenius.com
[brotli-link]: https://github.com/google/brotli
[caddy-link]: https://caddyserver.com
[chetan-git-restore-mtime-action-link]: https://github.com/chetan/git-restore-mtime-action
[codecov-link]: https://about.codecov.io/
[coderabbit-link]: https://www.coderabbit.ai/
[coverage-link]: https://app.codecov.io/gh/ptr727/Blog/tree/main
[coveragepy-link]: https://coverage.readthedocs.io/
[cspell-link]: https://cspell.org
[docker-link]: https://www.docker.com/
[editorconfig-checker-link]: https://github.com/editorconfig-checker/editorconfig-checker
[family-link]: https://viljoen.family
[ffmpeg-link]: https://www.ffmpeg.org/
[github-actions-link]: https://github.com/actions
[github-cli-link]: https://cli.github.com/
[github-copilot-link]: https://github.com/features/copilot
[github-dependabot-link]: https://github.com/dependabot
[hugo-link]: https://gohugo.io
[jq-link]: https://jqlang.org/
[markdownlint-cli2-link]: https://github.com/DavidAnson/markdownlint-cli2
[mypy-link]: https://mypy-lang.org/
[nerdbank-gitversioning-link]: https://github.com/dotnet/Nerdbank.GitVersioning
[papermod-link]: https://github.com/adityatelange/hugo-PaperMod
[pillow-link]: https://python-pillow.org/
[playwright-link]: https://playwright.dev/
[pre-commit-link]: https://pre-commit.com/
[pyright-link]: https://github.com/microsoft/pyright
[pytest-cov-link]: https://github.com/pytest-dev/pytest-cov
[pytest-link]: https://docs.pytest.org/
[pyyaml-link]: https://pyyaml.org/
[qodo-link]: https://www.qodo.ai/
[rsync-link]: https://rsync.samba.org/
[ruff-link]: https://docs.astral.sh/ruff/
[shellcheck-link]: https://www.shellcheck.net/
[shfmt-link]: https://github.com/mvdan/sh
[uv-link]: https://docs.astral.sh/uv/
[wp2hugo-link]: https://github.com/ashishb/wp2hugo
