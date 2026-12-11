# 浏览器取数路线：教师端原生验收（2026-12-11）

对应议题：[确定取数路线：浏览器能否读到作业、批阅列表与作答附件](https://github.com/wozhendeshifwa/xinzuoyepigai/issues/3)。本文件不含学生姓名、学号、作答内容或成绩明细。

## 结论

浏览器路线的四段全部走通：作业列表 → 批阅名单 → 单人作答页 → 附件下载。一次真实教师会话中，已把一位学生的作答 PDF 下载到本地并核对文件头。取数不需要 cookie/HTTP 客户端，走浏览器扩展会话即可。

## 已在本机验证的链路

| 阶段 | 实际地址 / 做法 | 结果 |
| --- | --- | --- |
| 登录 | `https://i.chaoxing.com/` → `passport2.chaoxing.com/login` | 教师账号登录成功，落到个人空间 |
| 课程 | 个人空间「Teaching」视图 → 课程卡片 | 进入 `mooc2-ans.chaoxing.com/mooc2-ans/mycourse/tch`，URL 带 `courseid/clazzid/cpi/enc` |
| 作业列表 | 课程页「作业」 | 列表含每次作业的 `Review` 直链 |
| 批阅名单 | 作业的 `Review` | `mooc2-ans/work/library/review-work?courseid=…&clazzid=…&workId=…&workAnswerId=…`；表格列：姓名、学号、提交时间、IP、状态、分数输入框、`Review` |
| 单人作答 | 名单行 `Review` | 同上，换成该生 `workAnswerId`；`dd.stuAnswerWords` 内嵌 iframe 带 `objectid` |
| 状态接口 | `https://mooc1.chaoxing.com/ananas/status/{objectid}` | JSON：`download`（cldisk 签名 URL）、`filename`、`length`、`pagenum`、`status:"success"` |
| 下载 | 用本地进程带浏览器 UA + `Referer: https://mooc1.chaoxing.com/` 拉 `download` | HTTP 200，字节数与 `length` 一致，头为 `%PDF-` |

## 关键判定

- **真交判定与旧项目一致**：只在 `dd.stuAnswerWords` 到其 `</dl>` 之间找 `objectid=`。本页 `.stuAnswerWords` 里恰好一个 iframe，其 `objectid` 就是作答附件；页面下方「Correct answer」另有独立 iframe，不能混用。旧项目边界仍成立。
- **不能靠拼 `star3/origin`**：`download` 是带 `at_/ak_/ad_` 的临时签名地址，且有时效；必须先查 `ananas/status`。
- **不能在页面内 `fetch` 下载**：从 `mooc2-ans` 页面 `fetch` cldisk 被跨域/混合内容拦截（`TypeError: Failed to fetch`）；`mooc1.chaoxing.com` 直开 `ananas/status` 在无 UA/Referer 时返回 403 页。下载必须由本地进程带 UA 与 Referer 发起。签名 URL 本身不带 cookie，故本机下载不需要 cookie。
- **`bsk` 会话**：扩展连接、`bsk session start` 正常；本机 daemon 只能以 `bsk daemon start --foreground` 常驻（Job Object 不允许脱离）。

## 换算与边界

- 附件 `objectid` 与 `workAnswerId` 不是一回事，需分别取；作业题目 PDF 与参考答案 PDF 也是独立 `objectid`。
- 名单分页默认 20 行，`size` 可调；本次名单显示「已交 18 / 未交 80 / 共 98」。
- 导出成绩走页面「Export grades」，得到 xlsx（不是旧项目记录的 BIFF8 .xls），表头含学号、状态、总分与逐题分。此点与旧项目记录不一致，回读应以当前 xlsx 为准。

## 余下

- 批量取数（98 人）的节奏与错误处理尚未实测；单人链路已足够支撑「取数路线成立」的结论。
- 任何学生身份、作答与下载 URL 都不得进入公开仓库或议题。
