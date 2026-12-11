# 单人写分与回读：只读研究

对应议题：[确定写分与回读对账的方式、限速与失败处理](https://github.com/wozhendeshifwa/xinzuoyepigai/issues/4)。本记录只核对旧项目源码和其平台观察记录；未向学习通发起写请求，也未验证当前课程的真实接口。

## 已有证据

- 旧项目记录的单人改分请求是 `POST /mooc2-ans/work/markscore?markScore=<分>&markAnswerIds=<answerId>&markType=0`，表单包含 `courseid/clazzid/cpi/workid/answerIds/type/score`，历史成功响应为 `{"status":true}`。[旧项目接口记录](https://github.com/wozhendeshifwa/zuoyepigai/blob/a7f7fb0d472de0a4129d60be5723f1674f8a6a61/docs/agents/xuexitong-api.md#L37-L44)；本机快照 `work/local_snapshot/scripts/cx.py:527-536` 也按此构造请求。
- 旧 `score` 命令只打印 HTTP 状态和响应，随即返回 0；因此即使 `403` 或业务 `status:false` 也可能被误报为成功。本机快照 `work/local_snapshot/scripts/cx.py:519-536`；本机历史材料 `outputs/本地实际批改流程核对.md:97` 有假客户端返回 `403`、`status:false` 仍退出 0 的离线复现记录。
- 可用作回读的旧路线：教师批阅页隐藏字段提供 `workid/enc/workScoreExportEnc/moocImportExportUrl`；由导出接口取得 BIFF8 `.xls`，按表头定位学号、分数、状态列，逐人与本地记录比对。旧实现 `work/local_snapshot/scripts/client.py:96-118`、`scripts/template.py:1-28`、`scripts/cx.py:596-646`。旧接口记录说明成绩列为第 9 列，并曾观察到半分被平台取整为整数；因此新项目宜只写整数并要求**精确一致**。[旧项目接口记录](https://github.com/wozhendeshifwa/zuoyepigai/blob/a7f7fb0d472de0a4129d60be5723f1674f8a6a61/docs/agents/xuexitong-api.md#L51-L54)
- 旧监听器额外检查：写前重读 `answerId`、提交时间和附件，若提交版本变化则停；写请求只在 HTTP 200 且 JSON `status is true` 时确认；之后重新导出成绩表比对，未通过保留待重试。本机快照 `work/local_snapshot/scripts/watch_ch3.py:92-133,145-172`。这是旧项目的**设计及实现证据**，不能代替新项目的原生验收。
- 全量成绩导入曾把未交学生写成 0 分并置为完成；单人改分应只走单人接口。[旧项目接口记录](https://github.com/wozhendeshifwa/zuoyepigai/blob/a7f7fb0d472de0a4129d60be5723f1674f8a6a61/docs/agents/xuexitong-api.md#L35-L44)

## 建议的判定与待验收

1. 写前绑定课程、班级、作业、学号、`answerId`、提交版本及目标整数分数；重新只读确认当前附件和版本，防止重交或跨作业串分。
2. 写分采用单人串行、一次仅一个在途请求；初始间隔可从数秒级保守开始。这是**AI 根据用户预先授权作出的设计建议**，不是已测得的平台安全限速。没有真实限速、并发或风控阈值证据，不能宣称某一速率安全。
3. 同时检查传输状态、可解析的 JSON 和 `status === true`。任一条件不满足均不能标记成功；随后导出最新成绩表，以同一学号、作业的分数及完成状态精确回读。缺行、状态未完成或数值不一致均报错并非零退出。
4. 超时或连接中断可能发生在平台已写入之后，**先回读再决定是否重试**。若已一致则记录成功；不一致且当前提交版本未变，方可有限次数重试；认证失败、身份不唯一、版本变化、业务拒绝及连续对账失败进入异常清单，不盲重发。具体次数与间隔应在真实平台单人试点后收紧。
5. 当前缺口：本课程的接口返回体、错误码、成绩表可用性、写后可见延迟、数值格式与安全频率均未在真实平台验证。议题原验收中的一次真实“写入→回读→一致”和失败非零退出测试，必须等完整需求确认及明确修改成绩授权；本记录不能关闭该验收。

## 来源边界

旧项目快照位于 `C:\Users\27263\Documents\Codex\2026-11-25\wayfinder-wayfinder-https-github-com-wozhendeshifwa\work\local_snapshot`。其学生数据未读取或复制到本文件。以上接口事实随平台版本可能变化，当前仅适合作为新项目的候选路线。
