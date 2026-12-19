# SEO Content Agent

[Case study](https://lunayue369.github.io/projects/seo-content-agent.html) · [Portfolio](https://lunayue369.github.io)

**A multi-tenant SEO content agent for local businesses, run from Slack.** It finds what people are searching for, researches competing articles, writes the post in the business's own voice, checks the draft with deterministic rules before any model reviews it, generates images, renders a preview and publishes to WordPress. Built on Slack Bolt, the OpenAI API with task-based model routing, and a zero-cost evaluation layer that runs in CI.

> Portfolio version of a system I built and ran in production. The code and the test suite are the real ones. The two businesses in `merchants/` (a bike shop and a lawn care company), their personas, keywords, product catalog and contact details are invented. See [Sample data](#sample-data).

## Why this exists

A local business knows it should publish useful articles every week. It rarely does, because a good post takes half a day: pick a topic people search for, read what already ranks, write 1,200 words, find images, format, upload.

Asking an LLM for "a blog post about bike tune-ups" removes the half day and creates a different problem. The model stuffs the keyword into every heading, writes a meta description that is 251 characters when the limit is 160, invents a price, promises results nobody can promise, and reports that it followed every rule. A second model asked to review the draft often agrees.

This project treats the model as a writer that needs an editor who cannot be talked round. Everything that can be checked by code is checked by code: structure, lengths, links, placeholders, banned claims, and every price against the product catalog. What code can fix, code fixes for free. Only then does a model review the draft, and its score counts only if the hard checks pass.

## What it does

- **Serves several businesses from one bot.** Each Slack channel maps to one merchant with its own personas, seed keywords, templates, layouts, brand colors, banned terms and model routing.
- **Auto mode.** `auto 3` writes three posts now. `auto on 09:00 14:00` schedules daily posts, and the schedule survives a restart. Topics come from real Google autocomplete suggestions, ranked by a researcher agent that avoids recent titles.
- **Chat mode.** Talk to the bot in a thread. It asks for what is missing, proposes angles and keywords, accepts uploaded photos (used as they are, enhanced, or as a reference), builds a creative brief, and waits for a confirmation click. Afterwards, "change only the title" or "regenerate image 2" edits just that part.
- **Researches before writing.** Searches the topic, reads the top pages and hands the copywriter a summary, falling back to a second search engine when the first returns nothing.
- **Grounds prices in a catalog.** Products relevant to the topic are retrieved and injected into the prompt, and after writing every price in the article is verified against the catalog. A price that is not in the catalog is a hard failure.
- **Checks every draft deterministically.** Fifteen checks, each tiered hard or soft. No model, no network, no cost.
- **Repairs what code can repair.** An over-long excerpt is trimmed at a word boundary instead of paying for a rewrite. Stuffed headings are rewritten by a small model that sees only the headings, and the change is rolled back if it did not help.
- **Derives other channels.** An email and a social caption are produced from the finished article and validated by the same checks.
- **Publishes safely.** A publish claim with a lease stops two clicks, or a click and a schedule, from publishing the same draft twice.
- **Tracks cost.** Every model call is recorded by merchant, pipeline step and model. A merchant can set a budget per article; `tools/cost_report.py` shows where the money went.

## How it works

```mermaid
flowchart TD
    A[Slack: auto N / schedule] --> B[Scrape search suggestions]
    B --> C[Pick topic - LLM]
    A2[Slack: chat thread] --> C2[Gather brief - LLM, user confirms]
    C --> D[Web research - LLM summary]
    C2 --> D
    D --> E[Retrieve catalog products - code]
    E --> F[Write - LLM]
    F --> G[Deterministic repair - code]
    G --> H[Deterministic checks - code]
    H -- hard failure --> R[Rewrite - LLM]
    H -- hard checks pass --> I[Review - LLM]
    I -- below threshold --> R
    R --> G
    I -- passed --> J[Targeted heading fix if needed]
    J --> K[Derive email and social - LLM, same checks]
    K --> L[Image prompts and images]
    L --> M[Render HTML preview]
    M --> N[Result card in Slack]
    N --> O[Publish to WordPress]
```

The review loop is shared by both modes. A hard failure skips the reviewer, which saves a call, and goes straight back for a rewrite with the exact findings. Soft findings ride along with the next rewrite at no extra cost. A draft that still fails a hard check after the last round keeps no reviewer score, because a score has to belong to the version it describes.

| Job | Done by | How it is kept honest |
|---|---|---|
| Find topics | Code scrapes, LLM ranks | Suggestions are real queries; recent titles are passed in to avoid repeats |
| Write the article | LLM | Per-merchant persona, layout and catalog brief; output is JSON with fixed fields |
| Structure, lengths, links, placeholders | Code | Fifteen named checks with thresholds in `config.py` |
| Prices | Code | Every price in the text must exist in the merchant's catalog |
| Banned claims and brand terms | Code | Pattern lists; a brand term in a headline is a hard failure, in the body a soft one |
| Quality score | LLM | Counts only when the hard checks pass |
| Excerpt length | Code | Trimmed in place, never sent back to the model |
| Stuffed headings | Small LLM | Sees headings only; re-checked, rolled back if not improved |

The fifteen checks come in two tiers. **Hard** checks send a draft back for a rewrite and withhold the reviewer score; if one still fails after the last round, the result card flags it: an `<h1>` in the body, an invented `<img>` tag, image placeholders that do not match the slots, emoji, an absolute claim, a price that is not in the catalog, a banned brand term in a headline. **Soft** checks only advise: excerpt length, H2 count, phrases repeated across H2s, internal and external links, the primary keyword in the first 100 words, secondary keywords, a banned brand term in the body.

## Design decisions

- **Deterministic first.** A rule that can be asserted is not delegated to a model. The checks run in CI on fixture drafts without any key.
- **Severity tiers.** Treating every finding as blocking made the loop burn rounds on an excerpt that was eight characters too long. Hard means rewrite now; soft means better next time.
- **Repair before rewrite.** A rewrite costs a full article of output tokens and can break something else. Code repairs are free and local.
- **Smallest possible model input.** The heading fixer and the channel deriver never see the article body. A test asserts the body cannot leak into those prompts.
- **One routing table.** Agents ask for a task ("write", "review", "headings"), not a model. A merchant can override any task, and the provider is chosen from the model name.
- **Idempotent by construction.** Slack retries are deduplicated by event id, a session can enter the generating state only once, and publishing takes a claim that expires if the worker dies.
- **State survives restarts.** Sessions, schedules, drafts and the usage ledger are written to disk; a session stuck mid-generation is reset on startup.
- **Tenants are folders.** Adding a business is adding a directory under `merchants/`. No code changes.

## Sample data

The agent is data-driven: each business is a folder under `merchants/` holding its config, personas, seed keywords, layouts, templates and catalog, and none of the code knows what a bike is. To show that, and because real client names, sites and credentials do not belong in a public repository, this version ships with two invented tenants:

- **Kestrel Bike Works**, a bicycle shop in Boulder: six persona files, eight seed keywords, a five-item service catalog with prices, banned brand terms, two derived channels and a per-article budget.
- **Greenline Lawn & Landscape**, a lawn care company in Raleigh: no catalog and no published prices on purpose, to exercise the path where price grounding is skipped.
- **Three HTML templates and six content layouts**, the same for both tenants. Brand colors come from `merchant.json`.

The prices are plausible, not real. Addresses, phone numbers and the `.example` domains are placeholders.

## Repository layout

```
main.py        Slack entry point: events, buttons, commands
scheduler.py   per-merchant posting schedule
agents/        one module per model role: researcher, copywriter, reviewer, artist, conversation, heading fixer
pipeline/      auto and chat pipelines, the shared review loop, research, preview rendering
eval/          deterministic checks and repairs
retrieval/     catalog retrieval and the catalog brief
channels/      email and social derivation
llm/           routing, provider adapters, budget gate
services/      WordPress, image generation, templates, usage ledger
core/          merchant config, sessions, command parsing, UI strings
store/         drafts with the publish claim
slack_ui/      Block Kit builders
merchants/     one folder per tenant: config, personas, layouts, templates, catalog
tools/         cost report
tests/         154 tests
```

About 8,000 lines of application code and 1,400 lines of tests.

## Tests

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest
```

All 154 tests run offline in a few seconds. Model calls are replaced by fakes, and no test needs a key or a network connection. They cover the evaluation layer, the repairs, the review loop, catalog grounding, channel derivation, the heading fixer and preview rendering. The Slack handlers and the WordPress client are not covered by tests.

## Running it

Needs Python 3.10+, a Slack app in Socket Mode, an OpenAI key and, for images, a Volcengine key. Copy `.env.example` to `.env`, set each merchant's `slack_channel` in `merchants/<id>/merchant.json`, then:

```bash
python main.py
```

In a merchant's channel:

```
@bot auto 1                  write one post now
@bot auto on 09:00 14:00     schedule daily posts
@bot auto status             show the schedule
@bot publish                 publish the latest draft to WordPress
@bot <anything else>         start a chat-mode thread
```

`python tools/cost_report.py --all` prints the cost breakdown after a run.

## Notes on language

The production system was run by a Chinese-speaking team for English-language businesses. For this public version the log messages, error messages, personas and the chat prompt are in English. The English chat prompt and the sample personas have not been tuned against a live model, so expect to adjust them before real use. Articles are always written in English. The Slack interface stays bilingual, as it was in real use: buttons and status messages exist in English and Chinese, and the chat agent answers in the language the user writes in.

## Tech stack

- **Agents**: six model roles orchestrated in Python, shared review loop with retry and rollback
- **LLM**: OpenAI API, optional Anthropic provider, task-based routing, per-article budget gate, usage ledger
- **Evaluation**: deterministic checks and repairs (BeautifulSoup, regex), tiered severity, catalog grounding
- **Integrations**: Slack (Bolt, Socket Mode, Block Kit), WordPress REST API, Seedream image generation
- **Scheduling and state**: APScheduler, JSON persistence with locks
- **Testing**: pytest, 154 offline tests
