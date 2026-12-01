# info_manager
Fortuna Ross Self mobile-first task and candidate inbox.

## UI guardrails

全站使用米白极简底座：`public/tokens.css` 是唯一设计令牌来源，组件通过 CSS 变量引用颜色、字号、圆角、间距与阴影。四个页面共用同一套卡片、列表和底部标签栏结构；AI 交互面板如后续加入，只允许使用同一套令牌的暗色变体。

完整规则见 [`docs/ui-style-guardrails-2026-12-01.md`](docs/ui-style-guardrails-2026-12-01.md)，PR 自查见 [`docs/PR_STYLE_CHECKLIST.md`](docs/PR_STYLE_CHECKLIST.md)。

## Checks

```sh
npm run check:style
```
