# 异常清单的呈现与人工介入流程

对应议题：[确定异常清单的呈现与人工介入流程](https://github.com/wozhendeshifwa/xinzuoyepigai/issues/14)。**AI 根据用户预先授权作出的决定**。

## 已定边界（来自地图与 #3）

不生成 Excel 复核表；清单只出定位与原因；人自己去学习通页面看。报告不含姓名、学号、作答内容。

## 决定

### 落在哪

`work_dir/exceptions/<workId>/<yyyy-mm-dd-HHMM>.md` 加同名 `.json`。每次运行一份，**不覆盖历史**：同一作业多轮失败可以对照看，哪一轮开始好转一目了然。

`work_dir/` 已在 `.gitignore` 里，清单含平台 `answerId`，不入库。

### 长什么样

Markdown 给人看，JSON 给下一轮程序读，字段一致。

每条至少含：

| 字段 | 含义 |
| --- | --- |
| `answer_id` | 平台定位，人要凭它回平台查 |
| `student_no` | **只进本地清单**，用于在平台上找人（不进 git、不进议题） |
| `stage` | ingest / render / grade / write / readback |
| `reason` | 机器可读的原因码，复用 `report.REASON_GUIDE` 的键 |
| `guide` | 一句「去平台做什么」 |
| `detail` | 补充，不含作答内容 |
| `version` | 提交版本，用于判断是不是同一份作答 |
| `attempts` | 本轮试了几次 |

清单顶部给一句汇总：「本轮 N 份，可写 M 份，异常 K 份」，并列出**整批是否被中止**及原因。

### 人怎么标记「已处理」

**不引入平台外的状态数据库**。就地改 JSON：把该条的 `"handled": false` 改成 `true`，可加 `"note"`。下一轮读清单时：

- `handled: true` 的条目**跳过并在新清单里隐身**（不再重复提醒），但保留在历史文件里；
- 平台侧证据优先：若该 `answerId` 的提交版本变了，**无论 handled 与否都重新处理**——学生重交后旧结论一律作废。

### 与写分状态的关系

清单只是**呈现层**。真正的去重与断点靠 `work_dir/state/<workId>.json`（见 ADR-0002）。清单被删不会导致重复写分；状态文件丢了才会停机报错。

## 不做

- 不做 Web 面板、不做数据库、不做 Excel。
- 不自动「重试到成功」：写分的失败重试受 ADR-0002 约束，清单里的条目要人看过再决定。

## 实现影响

- `src/xzp/report.py`：`ExceptionEntry` 增加 `student_no` / `version` / `attempts` / `handled`；`write_report` 落盘路径与文件命名。
- 新增 `src/xzp/state.py`：状态读写（ADR-0002 的键与语义）。
- `scripts/` 增加一个 `resume_batch.py` 之类的入口（后续实现票）。
