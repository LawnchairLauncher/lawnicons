# Lawnicons design guidelines

> [!IMPORTANT]
> For new icon contributors, it's best to start with a single icon and see it through from idea to merge before adding more.
> 
> [Icon PR limits](https://github.com/LawnchairLauncher/lawnicons/blob/develop/docs/design_guidelines.md#icon-pr-limits)

Please read these guidelines carefully to avoid rework. The goal is to create high-quality icons that represent their apps, even if it means redesigning from scratch. Prioritize quality over exact reproduction, and make it pixel-perfect.

To add icons, you should be able to create an SVG in a vector graphics editor, open a PR on GitHub, and follow this design guidelines.

[View in Figma](https://www.figma.com/community/file/1544976260626797886) • [Contributing icons](https://github.com/LawnchairLauncher/lawnicons/blob/develop/CONTRIBUTING.md#contributing-icons) • [Lawnicons dashboard](https://lawnicons-requests.vercel.app/) • [Icon reviews](#icon-reviews)

## Naming

### TL;DR
```
_2048.svg | 2048
lawnicons.svg | Lawnicons
habitacao_caixa.svg | Habitação Caixa
beijing_card.svg | 北京一卡通 ~~ Beijing Card
a_and_w.svg | A&amp;W
```

### App name

The app name should be in its primary language, sourced from app stores. For non-English names, add a localized or transliterated English version, separated by `~~` (main name first). If the name is mostly English letters, no second name is needed.

Delete things that aren't part of an app name, and use HTML character references for special symbols (for example, &amp; instead of &).

### Icon name (drawable)

Repeat the app name, using `a–z`, `0–9`, and `_` for spaces. Insert `_` before a digit if the icon name starts with one. For multiple apps sharing one icon, use the most popular name.

## Fundamentals

> [!TIP]
> [View on YouTube](https://youtu.be/XO-5IwowonQ)

The best way to learn the design guidelines is to read them through once, then refer back to each point as you work on each icon.

The contributors who laid the foundations: [GrabsterTV](https://github.com/Grabstertv) and [Chefski](https://github.com/Chefski).

### 1 Canvas

<img src="images/fundamentals-1-canvas.png" alt="1 Canvas" height="200" />

`192 × 192 px`. Use the correct canvas size to create a safe zone around icons.  

### 2 Abstract icons

<img src="images/fundamentals-2-abstract-icons.png" alt="2 Abstract icons" height="200" />

The exact abstract icon size is determined by the stroke's position, weight, and the graphic editor used.  
For a `12 px` center stroke in Figma, the icon content area is `148 × 148 px`.

Tips: follow the blue guides, use existing icons as an example, and aim for pixel-perfect.

### 3 Square icons

<img src="images/fundamentals-3-square-icons.png" alt="3 Square icons" height="200" />

These are icons with `50%` or more of the edges running along the square. The square icon size is determined by the stroke's position, weight, and the graphic editor used. For a `12 px` center stroke in Figma, the square icon content area is `142 × 142 px`.

Tips: follow the golden guides, use existing icons as an example, and aim for pixel-perfect.

### 4 Color

<img src="images/fundamentals-4-color.png" alt="4 Color" height="200" />

All lines must be non-transparent black color: `#000000`.  

### 5 Stroke weights

<img src="images/fundamentals-5-stroke-weights.png" alt="5 Stroke weights" height="200" />

Core stroke weight: `12 px`  
Minimal icons: `14 px`  
Dense icons: `10 px`  
Ellipses, rectangles and fine details: `12 px`, `10 px`, `8 px`, `6 px`  

Exact values only, no fill. Shapes should be outlined.

### 6 Caps and joints

<img src="images/fundamentals-6-caps-and-joints.png" alt="6 Caps and joints" height="200" />

Caps and joints should be rounded.  

### 7 Corner radius

<img src="images/fundamentals-7-corner-radius.png" alt="7 Corner radius" height="200" />

Use no less than `6 px` for `90°` angles. Refer to the original icon to select a value. It's allowed to leave a `0 px` radius in cases when the others spoil the shape: for instance, when `90°` angles are formed of short lines.

## Quality

### 1 Visual balance

<img src="images/quality-1-visual-balance.png" alt="1 Visual balance" height="200" />

Avoid drastic changes in stroke weights. For instance, using a `12 px` stroke and suddenly decreasing it to `8 px` creates an unbalanced visual effect.

### 2 Black spots

<img src="images/quality-2-black-spots.png" alt="2 Black spots" height="200" />

Avoid black spots as much as possible.

### 3 Excessive density

<img src="images/quality-3-excessive-density.png" alt="3 Excessive density" height="200" />

Keep at least `8 px` between lines, using an `8 × 8 px` rectangle to verify the spacing. It’s better to make the distance a little more, especially in closed shapes.

Tips: move lines further apart or combine into one, and enlarge original icons to make the main features easier to draw.

### 4 Alignment

<img src="images/quality-4-alignment.png" alt="4 Alignment" height="200" />

Icons should be centered, but shape-aware. Align them to the optical center as much as possible within the icon content area. The optical alignment is where your icon looks and feels centered.

## Special cases

### 1 Text icons

<img src="images/special-cases-1-text-icons.png" alt="1 Text icons" height="200" />

Text longer than `3` letters in `1` line usually doesn’t fit the Lawnicons style. Apps and games with text icons often need to be studied in order to create a recognizable Lawnicons-style icon.

If you want to keep only a text, then it should be of high quality and occupy at least `¹⁄₃` of the icon content area.

### 2 Complex icons

<img src="images/special-cases-2-complex-icons.png" alt="2 Complex icons" height="200" />

First, try to make a complex icon based on the original. When it’s clear that the original icon can’t be conveyed in the Lawnicons style, you need to study the visual part of an app or a game. Whatever you come to, the result should be at least logical and high-quality.

Recognition sources: branding guidelines, UI or gameplay, website favicons, in-app icons, essence of an app or game, and a combination of recognizable features with your own ideas.

### 3 Version badges

<img src="images/special-cases-3-version-badges.png" alt="3 Version badges" height="200" />

Use one of our version badges to highlight a separate version of an app. For instance, it could be nightly builds or paid apps with a free one available. Keep in mind that cases such as Opera Mini or Firefox Klar are different.

Tips: cut lines around the badge, place it in the lower right corner when possible, and don't shift icons for it.

### 4 Minimal generic icons

<img src="images/special-cases-4-minimal-generic-icons.png" alt="4 Minimal icons" height="200" />

Minimal generic icons need distinctive features to aid recognition.

## Icon reviews

### Process

1. The review bot gives feedback. Please fix all bot findings.
2. Once the bot has nothing left to flag, a maintainer will review the icons for quality.
3. Icons get added to Lawnicons when all issues are resolved. PRs with long-ignored issues are closed automatically.

### Icon PR limits

| Role | Concurrent PRs | Icons per PR | Links per PR | Review priority |
|---|---|---|---|---|
| **Contributor** | 2 | 1–5 | In a separate PR | Medium |
| **Trusted contributor** | Unlimited | 1–10 | 1–10 | High |
| **Collaborator candidate** | — | [20](https://github.com/LawnchairLauncher/lawnicons/issues/new?template=03_apply_for_the_collaborator_role.yml) | — | Critical |
| **Collaborator** | Unlimited | Unlimited | Unlimited | Self-reviews and merges |

Follow the limits to keep reviews manageable. Contributors can become trusted contributors when most icons in their PRs are flawless from the start.

### Collaborator test

| Result | Meaning |
|---|---|
| **Pass** | Review bot: ≤2 icons with issues. Maintainer: at most 1 icon needs fixes. Lawnicons builds correctly. |
| **Fail** | The PR is treated as a regular PR for your current role. You can retake the test once per month. |

Only trusted contributors can become collaborators. To get started, request the test via an issue. The maintainer assigns you 20 icons. Create them following the Lawnicons design guidelines and open a PR titled `Collaborator test`.

The collaborator role is focused on icon PRs. For development changes, you'll still need to go through review by the Lawnchair team.

[Apply for the collaborator role](https://github.com/LawnchairLauncher/lawnicons/issues/new?template=03_apply_for_the_collaborator_role.yml)

## Review bot specs

| ID | Rule | Spec |
|---|---|---|
| C01 | Canvas size | canvas: 192×192 px |
| C02 | Icon size | icon size: 160 px (W or H, incl. stroke) |
| C03 | Square icon size | square icon size: 154×154 px |
| C04 | Effects | opacity: 100% |
| C04 | Effects | shadow or effect: none |
| C05 | Stroke weight | stroke: 12 px (core) |
| C06 | Color | color: #000000 |
| C06 | Fill | fill: none |
| C07 | Rounded caps | caps: rounded |
| C08 | Rounded joints | joins: rounded |
| C09 | Rounded 90° corners | 90° corners: rounded (6+ px) |
| Q01 | Stroke weight jumps | stroke weight jumps: none |
| Q02 | Black spots | black spots: minimal |
| Q03 | Density | density: 8+ px between lines |
| Q04 | Alignment | alignment: optical (shape-aware), within icon size bounds |
| O01 | SVG size | size: max 3 KB |
| NR01 | Orphaned file | naming: declared in appfilter.xml |
| NR02 | Missing file | naming: file exists |
| NR03 | Naming mismatch | naming: filename matches app |
