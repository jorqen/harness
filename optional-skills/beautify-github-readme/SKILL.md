---
name: beautify-github-readme
description: Improve a GitHub README so a newcomer can understand and use the project; create README visuals only when requested or when they materially clarify the project.
---

# Beautify GitHub README

Make the README clear, trustworthy, and easy to scan. A well-structured Markdown README with real proof is a complete result; do not add a hero, generated art, or a visual system merely because this skill is in use.

## Start with the project story

Establish only the facts needed for the requested change. Read the existing README first, then inspect the files that substantiate claims being made or changed: package metadata, documented commands, examples, screenshots, demo material, and linked local files. Do not read the whole repository by default.

Before editing, identify:

```text
Audience:
What the project does:
Primary proof:
First successful action:
```

Fact-check commands, features, project status, demos, and links against the repository or their target. Do not invent adoption, benchmarks, compatibility, testimonials, roadmap items, or capabilities. Preserve meaningful user changes.

For content order and concise copy, read [references/content-architecture.md](references/content-architecture.md).

## Choose the smallest useful change

Handle an explicit audit without editing. For requested README work, use the smallest revision that improves comprehension. A useful sequence for an unfamiliar project is value, proof, mechanism, first use, then detail; adapt it when the project has a stronger need.

Keep commands, API details, links, compatibility, limitations, and text that users need to copy or search in Markdown. Use headings, short paragraphs, code blocks, and small tables when they make the path to first use clearer. Put an example or real output before a long explanation when available.

Respect the repository's `AGENTS.md` and its authorization rules. Do not commit, push, open a PR, publish, or alter unrelated files unless the user authorizes that action. Once work is authorized, do not ask again solely because the change includes an asset or an already-approved commit.

## Visuals are optional

Add or redesign visuals only when the user requests them or when a visual materially improves proof, hierarchy, comparison, or explanation. Prefer real screenshots, recorded output, diagrams grounded in the project, and existing project artwork. Do not replace stronger proof with generated decoration.

When visuals are in scope:

- Read [references/github-readme-canvas.md](references/github-readme-canvas.md) before creating or embedding an asset.
- Keep assets under `assets/readme/` or the repository's established asset location; use lowercase hyphenated names.
- Use SVG for deterministic diagrams, badges, and simple layout; use PNG/WebP for screenshots, photo-like material, and composited graphics. Choose the format that fits the asset without asking the user to arbitrate a routine technical choice.
- Use the available `imagegen` skill/tool only when generated raster art has a specific communication job. Validate its result visually and keep generated text out of the raster layer. Do not invent confirmation gates around image generation.
- Use GIF only when the user requests meaningful motion. Before creating or modifying animated assets, read [references/motion-production.md](references/motion-production.md). Keep a static fallback and do not rely on animation inside SVG.
- Keep asset-only work asset-only: do not edit README copy, embeds, links, order, or other repository files unless that scope is explicitly authorized. Provide an embed snippet when useful.

For detailed SVG production, read [references/svg-production.md](references/svg-production.md) only when creating SVG. For hybrid composition, read [references/hybrid-svg-production.md](references/hybrid-svg-production.md) only when that format is selected. Read [visual-direction](references/visual-direction.md) and [project-native-hero](references/project-native-hero.md) only when designing a visual system or hero.

## Verify the result

Check every changed command, feature claim, status statement, demo, and link. Verify Markdown references to local assets, and inspect visual assets at GitHub-like desktop and mobile widths for readability, clipping, contrast, and useful alt text. GitHub strips scripts, `foreignObject`, remote fonts, and essential SVG interactivity; keep critical information in Markdown.

For README edits that reference local images, run:

```bash
python3 scripts/audit_readme.py /path/to/repository/README.md
```

The audit checks local-image paths and basic SVG compatibility; it does not replace visual inspection or fact-checking. Do not run the motion renderer unless you have read its relevant production reference and motion is in scope.

Report the changed files, the facts checked, and the validation performed. Leave deliberately plain areas plain when they already communicate the project well.
