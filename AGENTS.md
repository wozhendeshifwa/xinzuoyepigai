# Repository agent instructions

## Agent skills

### Issue tracker

Track issues in this repository's GitHub Issues. See `docs/agents/issue-tracker.md`.

### Triage labels

Use the five default triage state labels. See `docs/agents/triage-labels.md`.

### Domain docs

Use the single-context layout: root `GLOSSARY.md` and `docs/adr/`. See `docs/agents/domain.md`.

## Domain documentation maintenance

- When updating ADRs, review existing ADRs for redundancy and currency, and prefer concise documentation. Delete ADRs that are no longer valid or have been superseded, or clearly mark them deprecated so they are not treated as active constraints.
- When updating `GLOSSARY.md` (case-insensitive filename), check whether existing entries are domain concepts, remove duplicate or redundant content, and move non-domain material to a suitable document to keep the glossary focused.

## 学习通批改范围

- 本仓库对应的「计算机网络」课程，除「综合作业」外，所有当前和后续提交的作业都在批改范围内。
- 新作业缺评分细则时，先读取教师侧题目与参考答案，制定并核对该作业专用细则，再批改；不能长期跳过，也不能套用其他作业细则。
- 用户已授权按现有合理流程，将必要的学生作答图片发给配置的百炼视觉模型判分，并将达到自动写分门槛的分数写回学习通、逐份回读。异常按项目流程处理，无需重复询问常规授权。
