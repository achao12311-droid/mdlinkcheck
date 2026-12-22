---
title: Fixture
link: [nope](front-matter-ignored.md)
---

# Project Title

Good: [guide](docs/Guide.md), [install](docs/Guide.md#installation), [self](#project-title),
[root-relative](/docs/Guide.md#faq-and-tips), [dup](#usage-1), [setext](#setext-heading),
[unicode](#café-ñandú), ![logo](img/logo.png "Logo"), <a href="docs/Guide.md#custom-id">html</a>,
[ref link][good-ref], [collapsed][], [space](docs/My%20Notes.md), [dir](docs/),
[parens](docs/Guide.md#installation "title"), [angle](<docs/My Notes.md>).

Skipped: [mail](mailto:a@b.c), [local](http://localhost:3000/x).

Broken: [missing](docs/missing.md), [bad anchor](docs/Guide.md#nope), [bad self](#nothing-here),
[case](docs/guide.md), [empty](), [undefined][no-such-ref], ![gone](img/gone.png),
<img src="img/nope.svg">.

## Usage

## Usage

Setext Heading
--------------

## Café Ñandú

`[in code](ignored.md)` and <!-- [in comment](ignored.md) -->

```md
[in fence](ignored.md)
```

<!--
[multi-line comment](ignored.md)
-->

[good-ref]: docs/Guide.md
[collapsed]: img/logo.png
[broken-def]: nowhere.md
